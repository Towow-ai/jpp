//! Run resident programs on the native interpreter, with cooperative progress.
use super::fixture::Fixture;
use jpp::backends::{BackendPorts, BackendSpec, stub::StubPorts};
use jpp::effects::{CacheLookup, CachedReading, CalibStore, FixedPorts, Ports, Profile};
use jpp::interp::{
    ActionRegistry, BudgetCarry, EntryArgs, json_to_value,
    resident::{ResidentAttempt, ResidentGraph, transferable},
};
use jpp::ledger::{
    AttemptRef, Durability, Entry, Header, HeaderCompare, Ledger, LedgerError, LedgerPort,
    PubState, TraceCtx,
};
use jpp::store::CacheIndex;
use jpp::{Program, Session};
use jpp_ir::key::CacheKey;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::fs::File;
use std::io::{BufRead, BufReader, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::sync::mpsc::{self, Receiver, TryRecvError};

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Event {
    #[serde(default)]
    put: BTreeMap<String, Value>,
    #[serde(default)]
    remove: BTreeSet<String>,
    #[serde(default)]
    resume: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    during_progress: Option<Change>,
    calls: u64,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Change {
    #[serde(default)]
    put: BTreeMap<String, Value>,
    #[serde(default)]
    remove: BTreeSet<String>,
}

type InputQueue = Rc<RefCell<Receiver<Result<Event, String>>>>;

struct Resident {
    name: String,
    triggers: Vec<String>,
    program: Program,
    actions: ActionRegistry,
    attempts: Cell<u64>,
    reads: RefCell<Vec<(String, String)>>,
    suspended: RefCell<Option<Ledger>>,
}

struct Options {
    files: Vec<PathBuf>,
    events: PathBuf,
    backend: String,
    model: Option<String>,
    profile: Option<PathBuf>,
    fixtures: Option<PathBuf>,
    ledger: Option<PathBuf>,
}
impl Options {
    fn parse(args: &[String]) -> Result<Self, String> {
        let mut files = Vec::new();
        let mut opts = BTreeMap::new();
        let mut iter = args.iter();
        while let Some(key) = iter.next() {
            if !key.starts_with("--") {
                files.push(PathBuf::from(key));
                continue;
            }
            if ![
                "--events",
                "--backend",
                "--model",
                "--profile",
                "--fixtures",
                "--ledger-out",
            ]
            .contains(&key.as_str())
            {
                return Err(format!("unknown resident option {key}"));
            }
            let value = iter
                .next()
                .filter(|v| !v.starts_with("--"))
                .ok_or_else(|| format!("missing value for {key}"))?;
            if opts.insert(key.as_str(), value.clone()).is_some() {
                return Err(format!("duplicate {key}"));
            }
        }
        if files.is_empty() {
            return Err("resident requires at least one .jpp program".into());
        }
        let events = opts
            .remove("--events")
            .ok_or("resident requires --events <file|->")?
            .into();
        Ok(Self {
            files,
            events,
            backend: opts.remove("--backend").unwrap_or_else(|| "fixed".into()),
            model: opts.remove("--model"),
            profile: opts.remove("--profile").map(Into::into),
            fixtures: opts.remove("--fixtures").map(Into::into),
            ledger: opts.remove("--ledger-out").map(Into::into),
        })
    }
}

enum Judge {
    Fixed(Box<FixedPorts>),
    Backend(Box<dyn BackendPorts>),
}
impl Judge {
    fn ports(&mut self) -> Ports<'_> {
        match self {
            Self::Fixed(f) => f.ports(),
            Self::Backend(b) => b.ports(),
        }
    }
}

enum JudgeFactory {
    Fixed(Option<Value>),
    Stub(String),
    Registered {
        spec: &'static BackendSpec,
        model: String,
        profile: Box<Profile>,
    },
}
impl JudgeFactory {
    fn build(&self) -> Result<Judge, String> {
        match self {
            Self::Fixed(None) => Ok(Judge::Fixed(Box::new(FixedPorts::new()))),
            Self::Fixed(Some(value)) => {
                let fixture: Fixture =
                    serde_json::from_value(value.clone()).map_err(|e| e.to_string())?;
                Ok(Judge::Fixed(Box::new(fixture.build()?.0)))
            }
            Self::Stub(model) => Ok(Judge::Backend(Box::new(StubPorts::new(model)))),
            Self::Registered {
                spec,
                model,
                profile,
            } => Ok(Judge::Backend((spec.build)(model, profile)?)),
        }
    }
}

struct Journal {
    file: BufWriter<File>,
    previous: String,
    seq: u64,
}
impl Journal {
    fn create(path: &Path) -> Result<Self, String> {
        let mut file =
            BufWriter::new(File::create_new(path).map_err(|e| format!("{}: {e}", path.display()))?);
        let head = jpp_ledger::encode_head(&None);
        writeln!(file, "{head}").map_err(|e| e.to_string())?;
        Ok(Self {
            file,
            previous: jpp_ledger::line_hash(&head),
            seq: 0,
        })
    }
    fn add(&mut self, entry: &Entry, trace: &TraceCtx) -> Result<(), String> {
        self.seq += 1;
        let row = jpp_ledger::encode_entry(self.seq, &self.previous, entry, Some(trace));
        writeln!(self.file, "{row}").map_err(|e| e.to_string())?;
        self.previous = jpp_ledger::line_hash(&row);
        Ok(())
    }
}

/// Preserve the native ledger's per-attempt keys while appending all attempts to
/// one trace. Immediate durability is honored before an irreversible action.
struct AttemptLedger<'a> {
    ledger: Ledger,
    journal: &'a RefCell<Option<Journal>>,
    written: usize,
    trace: TraceCtx,
}
impl AttemptLedger<'_> {
    fn flush_new(&mut self, now: bool) -> Result<(), LedgerError> {
        let mut journal = self.journal.borrow_mut();
        if let Some(journal) = journal.as_mut() {
            for i in self.written..self.ledger.entries.len() {
                let trace = self.ledger.trace_at(i).unwrap_or(&self.trace);
                journal
                    .add(&self.ledger.entries[i], trace)
                    .map_err(LedgerError)?;
            }
            if now {
                journal
                    .file
                    .flush()
                    .map_err(|e| LedgerError(e.to_string()))?;
                journal
                    .file
                    .get_ref()
                    .sync_data()
                    .map_err(|e| LedgerError(e.to_string()))?;
            }
        }
        self.written = self.ledger.entries.len();
        Ok(())
    }
}
impl LedgerPort for AttemptLedger<'_> {
    fn view(&self) -> &Ledger {
        &self.ledger
    }
    fn append(&mut self, e: Entry, durability: Durability) -> Result<(), LedgerError> {
        self.ledger.put_answer(e);
        if durability == Durability::Now {
            self.flush_new(true)?;
        }
        Ok(())
    }
    fn open_run(
        &mut self,
        h: Header,
        mode: HeaderCompare,
        view: &dyn Fn(&str) -> Option<Value>,
    ) -> Result<Option<String>, LedgerError> {
        LedgerPort::open_run(&mut self.ledger, h, mode, view)
    }
    fn end_layer(&mut self) -> Result<(), LedgerError> {
        self.flush_new(false)
    }
    fn set_trace(&mut self, trace: Option<TraceCtx>) {
        self.ledger.set_trace(trace);
    }
}

struct SharedCache(Rc<RefCell<CacheIndex>>);
impl CacheLookup for SharedCache {
    fn get(&self, key: &CacheKey) -> Option<CachedReading> {
        self.0.borrow().get(key)
    }
    fn get_effect(&self, key: &str) -> Option<CachedReading> {
        self.0.borrow().get_effect(key)
    }
}

struct EventRun {
    epoch: u64,
    total_calls: u64,
    remaining: Cell<u64>,
    active: RefCell<BTreeSet<String>>,
    seen: RefCell<BTreeSet<String>>,
    attempts: RefCell<Vec<Value>>,
    causes: RefCell<BTreeMap<String, Vec<String>>>,
    interrupt: RefCell<Option<Change>>,
    trace: RefCell<TraceCtx>,
    interrupted: Cell<bool>,
}
impl EventRun {
    fn reconcile(&self, accounted: &Cell<u64>, used: u64) -> Result<(), String> {
        let before = accounted.get();
        let remaining = if used >= before {
            self.remaining
                .get()
                .checked_sub(used - before)
                .ok_or("E-resident-budget: grant exceeded")?
        } else {
            self.remaining
                .get()
                .checked_add(before - used)
                .ok_or("E-resident-budget: grant overflow")?
        };
        self.remaining.set(remaining);
        accounted.set(used);
        Ok(())
    }
}

struct Engine {
    programs: Vec<Rc<Resident>>,
    graph: Rc<RefCell<ResidentGraph>>,
    cache: Rc<RefCell<CacheIndex>>,
    judge: JudgeFactory,
    calib: CalibStore,
    journal: RefCell<Option<Journal>>,
    trace: TraceCtx,
    waiting_budget: RefCell<BTreeSet<String>>,
    epoch: Cell<u64>,
    incoming: Option<InputQueue>,
    pending: RefCell<VecDeque<EventRun>>,
}

impl Engine {
    fn load(opts: &Options, incoming: Option<InputQueue>) -> Result<Self, String> {
        let mut graph = ResidentGraph::default();
        let mut programs = Vec::new();
        for path in &opts.files {
            let (name, triggers, loaded) = jpp_syntax::loader::load_resident(path)?;
            let program = Session::compile(&loaded.program, &Default::default()).map_err(|ds| {
                ds.iter()
                    .map(|d| loaded.render(d))
                    .collect::<Vec<_>>()
                    .join("\n")
            })?;
            graph.register(&name)?;
            let mut actions = ActionRegistry::new();
            let ctx = jpp::actions::Ctx {
                program_dir: path.parent().map(Path::to_owned),
                ..Default::default()
            };
            jpp::actions::register_all(&mut actions, &ctx, false);
            programs.push(Rc::new(Resident {
                name,
                triggers,
                program,
                actions,
                attempts: Cell::new(0),
                reads: RefCell::new(Vec::new()),
                suspended: RefCell::new(None),
            }));
        }
        let (judge, calib) = match opts.backend.as_str() {
            "fixed" => {
                if opts.model.is_some() || opts.profile.is_some() {
                    return Err("fixed uses its recorded model".into());
                }
                let fixture = opts
                    .fixtures
                    .as_ref()
                    .map(|p| -> Result<Value, String> {
                        serde_json::from_reader(File::open(p).map_err(|e| e.to_string())?)
                            .map_err(|e| e.to_string())
                    })
                    .transpose()?;
                let calib = match &fixture {
                    Some(value) => {
                        serde_json::from_value::<Fixture>(value.clone())
                            .map_err(|e| e.to_string())?
                            .build()?
                            .1
                    }
                    None => CalibStore::new(),
                };
                (JudgeFactory::Fixed(fixture), calib)
            }
            "stub" if opts.fixtures.is_none() && opts.profile.is_none() => (
                JudgeFactory::Stub(opts.model.as_deref().unwrap_or("stub-0").into()),
                CalibStore::new(),
            ),
            name if opts.fixtures.is_none() => {
                let spec = jpp::backends::by_name(name)
                    .ok_or_else(|| format!("unknown backend {name}"))?;
                let path = opts
                    .profile
                    .as_ref()
                    .ok_or("registered backend requires --profile")?;
                let profile = super::profile_resolve::load(path)?.profile;
                let model = opts
                    .model
                    .as_deref()
                    .or(profile.model_id.as_deref())
                    .unwrap_or(spec.default_model)
                    .to_owned();
                if profile.model_id.as_deref().is_some_and(|id| id != model) {
                    return Err("model and profile version differ".into());
                }
                let mut calib = CalibStore::new();
                calib.profile = profile.clone();
                (
                    JudgeFactory::Registered {
                        spec,
                        model,
                        profile: Box::new(profile),
                    },
                    calib,
                )
            }
            _ => return Err("--fixtures requires the fixed backend".into()),
        };
        let seed = programs
            .iter()
            .map(|r| format!("{}:{}", r.name, Session::program_id(&r.program)))
            .collect::<Vec<_>>()
            .join("/");
        let ledger_path = if let Some(path) = &opts.ledger {
            Some(path.clone())
        } else if programs
            .iter()
            .any(|r| super::runner::irreversible_action_in(&r.program).is_some())
        {
            let timestamp = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos();
            let mut name = opts.files[0].as_os_str().to_os_string();
            name.push(format!(
                ".resident-{}-{timestamp}.ledger.jsonl",
                std::process::id()
            ));
            let path = PathBuf::from(name);
            eprintln!("账本：{}（程序含不可逆动作，自动落盘）", path.display());
            Some(path)
        } else {
            None
        };
        Ok(Self {
            programs,
            graph: Rc::new(RefCell::new(graph)),
            cache: Rc::new(RefCell::new(CacheIndex::default())),
            judge,
            calib,
            journal: RefCell::new(ledger_path.as_deref().map(Journal::create).transpose()?),
            trace: TraceCtx::start(&seed, "resident"),
            waiting_budget: RefCell::new(BTreeSet::new()),
            epoch: Cell::new(0),
            incoming,
            pending: RefCell::new(VecDeque::new()),
        })
    }

    fn prepare_event(&self, event: Event) -> Result<EventRun, String> {
        if event.put.keys().any(|k| event.remove.contains(k)) {
            return Err("one source cannot be set and removed in the same event".into());
        }
        let epoch = self.epoch.get() + 1;
        self.epoch.set(epoch);
        let trace = self.trace.enter(&format!("event/{epoch}"));
        if let Some(journal) = self.journal.borrow_mut().as_mut() {
            journal.add(
                &Entry::HostEvent {
                    epoch,
                    event: json!(event),
                },
                &trace,
            )?;
        }
        let mut graph = self.graph.borrow_mut();
        let changed = graph.event(
            event
                .put
                .into_iter()
                .map(|(k, v)| {
                    (
                        k,
                        Some(json_to_value(&v).tainted(jpp::value::Taint::Untrusted)),
                    )
                })
                .chain(event.remove.into_iter().map(|k| (k, None)))
                .collect(),
        );
        let mut causes = BTreeMap::new();
        for r in &self.programs {
            let triggers: Vec<_> = r
                .triggers
                .iter()
                .filter(|t| changed.contains(*t))
                .cloned()
                .collect();
            if !triggers.is_empty() {
                graph.wake(&r.name);
            }
            let why = causes.entry(r.name.clone()).or_insert_with(Vec::new);
            if r.attempts.get() == 0 {
                why.push("start".into());
            }
            why.extend(triggers);
            why.extend(
                r.reads
                    .borrow()
                    .iter()
                    .filter(|(mode, k)| mode == "Source" && changed.contains(k))
                    .map(|(_, k)| k.clone()),
            );
        }
        graph.retract_dirty();
        if event.resume {
            for name in std::mem::take(&mut *self.waiting_budget.borrow_mut()) {
                graph.wake(&name);
                causes
                    .entry(name)
                    .or_insert_with(Vec::new)
                    .push("resume".into());
            }
        }
        drop(graph);
        Ok(EventRun {
            epoch,
            total_calls: event.calls,
            remaining: Cell::new(event.calls),
            active: RefCell::new(BTreeSet::new()),
            seen: RefCell::new(BTreeSet::new()),
            attempts: RefCell::new(Vec::new()),
            causes: RefCell::new(causes),
            interrupt: RefCell::new(event.during_progress),
            trace: RefCell::new(trace),
            interrupted: Cell::new(false),
        })
    }

    fn drive_event(&self, run: EventRun) -> Result<Value, String> {
        let trace = run.trace.borrow().clone();
        self.run_ready(&run, &trace)?;
        if run.interrupt.borrow().is_some() && !run.interrupted.get() {
            return Err(
                "E-resident-event: during_progress was requested but no progress point occurred"
                    .into(),
            );
        }
        if let Some(journal) = self.journal.borrow_mut().as_mut() {
            journal.file.flush().map_err(|e| e.to_string())?;
        }
        let graph = self.graph.borrow();
        let programs: BTreeMap<_, _> = self
            .programs
            .iter()
            .filter_map(|r| {
                graph.latest(&r.name).map(|(v, s, value)| {
                    (&r.name, json!({"version": v, "state": s, "value": value}))
                })
            })
            .collect();
        Ok(
            json!({"epoch": run.epoch, "calls": run.total_calls - run.remaining.get(), "attempts": run.attempts.into_inner(),
            "programs": programs, "suspended": *self.waiting_budget.borrow(), "interrupted": run.interrupted.get()}),
        )
    }

    /// Inject a host change only at an explicit progress boundary. It shares the
    /// enclosing event's remaining grant and is recorded as its own host epoch.
    fn during_progress(&self, change: Change, run: &EventRun) -> Result<(), String> {
        if change.put.keys().any(|k| change.remove.contains(k)) {
            return Err("one source cannot be set and removed in the same event".into());
        }
        let epoch = self.epoch.get() + 1;
        self.epoch.set(epoch);
        let trace = self.trace.enter(&format!("event/{epoch}"));
        if let Some(journal) = self.journal.borrow_mut().as_mut() {
            journal.add(
                &Entry::HostEvent {
                    epoch,
                    event: json!({"during_progress":change}),
                },
                &trace,
            )?;
        }
        let mut graph = self.graph.borrow_mut();
        let changed = graph.event(
            change
                .put
                .into_iter()
                .map(|(k, v)| {
                    (
                        k,
                        Some(json_to_value(&v).tainted(jpp::value::Taint::Untrusted)),
                    )
                })
                .chain(change.remove.into_iter().map(|k| (k, None)))
                .collect(),
        );
        for r in &self.programs {
            let triggers: Vec<_> = r
                .triggers
                .iter()
                .filter(|t| changed.contains(*t))
                .cloned()
                .collect();
            if !triggers.is_empty() {
                graph.wake(&r.name);
            }
            let mut causes = run.causes.borrow_mut();
            let why = causes.entry(r.name.clone()).or_default();
            why.extend(triggers);
            why.extend(
                r.reads
                    .borrow()
                    .iter()
                    .filter(|(mode, k)| mode == "Source" && changed.contains(k))
                    .map(|(_, k)| k.clone()),
            );
        }
        graph.retract_dirty();
        drop(graph);
        run.seen.borrow_mut().clear();
        *run.trace.borrow_mut() = trace;
        Ok(())
    }

    fn run_ready(&self, run: &EventRun, parent_trace: &TraceCtx) -> Result<(), String> {
        loop {
            if run.interrupted.get() {
                return Ok(());
            }
            let ready: Vec<_> = {
                let graph = self.graph.borrow();
                let active = run.active.borrow();
                self.programs
                    .iter()
                    .enumerate()
                    .filter(|(_, r)| graph.dirty(&r.name) && !active.contains(&r.name))
                    .map(|(i, _)| i)
                    .collect()
            };
            let Some(&next) = ready.first() else {
                return Ok(());
            };
            let signature = {
                let graph = self.graph.borrow();
                json!([
                    ready,
                    run.remaining.get(),
                    *run.active.borrow(),
                    self.programs
                        .iter()
                        .map(|r| graph.fingerprint(&r.name))
                        .collect::<Vec<_>>()
                ])
                .to_string()
            };
            if !run.seen.borrow_mut().insert(signature) {
                return Err("E-resident-cycle: repeated active state".into());
            }
            let trace = if run.active.borrow().is_empty() {
                run.trace.borrow().clone()
            } else {
                parent_trace.clone()
            };
            self.attempt(next, run, &trace)?;
        }
    }

    fn attempt(&self, index: usize, run: &EventRun, parent_trace: &TraceCtx) -> Result<(), String> {
        let r = self.programs[index].clone();
        run.active.borrow_mut().insert(r.name.clone());
        let result = self.attempt_inner(&r, run, parent_trace);
        run.active.borrow_mut().remove(&r.name);
        result
    }

    fn attempt_inner(
        &self,
        r: &Resident,
        run: &EventRun,
        parent_trace: &TraceCtx,
    ) -> Result<(), String> {
        let previous = self.graph.borrow().latest(&r.name).map(|(v, _, _)| v);
        let number = r.attempts.get() + 1;
        r.attempts.set(number);
        let id = format!("{}#{number}", r.name);
        let attempt_trace = parent_trace.enter(&id);
        let accounted = Cell::new(0);
        let journalled = Cell::new(previous);
        let transforms = jpp_lib::standard_transforms(None);
        let hook = |attempt: &_, value, used, ledger: &Ledger| -> Result<Option<u64>, String> {
            run.reconcile(&accounted, used)?;
            self.cache
                .borrow_mut()
                .extend_ledger(&id, ledger, &transforms);
            let before = self.graph.borrow().latest(&r.name).map(|(v, _, _)| v);
            if !self.graph.borrow_mut().publish(attempt, value) {
                return Ok(None);
            }
            let latest = self.graph.borrow().latest(&r.name);
            if latest.as_ref().map(|(v, _, _)| *v) != before {
                run.attempts.borrow_mut().push(json!({"program":r.name,"n":number,"phase":"progress","calls":0,"accepted":true,"publication":latest}));
                journalled.set(latest.as_ref().map(|(v, _, _)| *v));
                if let Some(journal) = self.journal.borrow_mut().as_mut() {
                    let (version, _, _) = latest.as_ref().unwrap();
                    let hash = self
                        .graph
                        .borrow()
                        .fingerprint(&r.name)
                        .unwrap()
                        .0
                        .to_owned();
                    journal.add(
                        &Entry::Publish {
                            attempt: AttemptRef {
                                program: r.name.clone(),
                                n: number,
                            },
                            version: (*version).into(),
                            state: PubState::InProgress,
                            cause: None,
                            hash,
                        },
                        &attempt_trace,
                    )?;
                }
            }
            self.run_ready(run, &attempt_trace)?;
            if run.interrupted.get() {
                return Ok(None);
            }
            let interrupt = run.interrupt.borrow_mut().take();
            if let Some(change) = interrupt {
                self.during_progress(change, run)?;
            }
            let arriving = if let Some(input) = &self.incoming {
                match input.borrow_mut().try_recv() {
                    Ok(event) => Some(event?),
                    Err(TryRecvError::Empty | TryRecvError::Disconnected) => None,
                }
            } else {
                None
            };
            if let Some(event) = arriving {
                let next = self.prepare_event(event)?;
                self.pending.borrow_mut().push_back(next);
                run.interrupted.set(true);
                return Ok(None);
            }
            if !self.graph.borrow().current(attempt) {
                return Ok(None);
            }
            Ok(Some(used.saturating_add(run.remaining.get())))
        };
        let port = ResidentAttempt::open(self.graph.clone(), &r.name, &hook);
        let prior = r.suspended.borrow_mut().take();
        let resumed = prior.is_some();
        let ledger = prior.unwrap_or_default();
        let written = ledger.entries.len();
        let mut ledger = AttemptLedger {
            ledger,
            journal: &self.journal,
            written,
            trace: attempt_trace.clone(),
        };
        let mut judge = self.judge.build()?;
        let cache = SharedCache(self.cache.clone());
        let mut limit = r.program.budget.clone();
        limit.calls = limit.calls.min(run.remaining.get());
        let session = Session::new(judge.ports(), &self.calib, &r.actions)
            .with_trace(attempt_trace.clone())
            .with_carry(Some(BudgetCarry::session(&limit)))
            .reauthorize_carry(resumed)
            .with_cache(&cache)
            .with_resident(&port);
        let result = session.run(&r.program, &EntryArgs::default(), &mut ledger);
        ledger.flush_new(true).map_err(|e| e.to_string())?;
        let outcome = result.map_err(|e| e.render())?;
        run.reconcile(&accounted, outcome.cost.calls)?;
        self.cache
            .borrow_mut()
            .extend_ledger(&id, &ledger.ledger, &transforms);
        let stopped = outcome
            .budget
            .as_ref()
            .is_some_and(|b| b.exhausted && b.cause.is_none());
        let stale = outcome.pending.iter().any(|p| p.cause == "resident_stale");
        if stopped {
            self.waiting_budget.borrow_mut().insert(r.name.clone());
        } else {
            self.waiting_budget.borrow_mut().remove(&r.name);
        }
        let value = if stopped { None } else { outcome.value };
        if let Some(value) = &value {
            transferable(value)?;
        }
        let pending = value.is_none();
        let commit = port.finish(value);
        *r.reads.borrow_mut() = commit.reads.clone();
        let (accepted, rec) = self.graph.borrow_mut().commit(commit, stale);
        if pending || !accepted {
            *r.suspended.borrow_mut() = Some(ledger.ledger);
        }
        let latest = self.graph.borrow().latest(&r.name);
        let why = run.causes.borrow_mut().remove(&r.name).unwrap_or_default();
        run.attempts.borrow_mut().push(
            json!({"program":r.name,"n":number,"phase":"finished","calls":outcome.cost.calls,
            "reason":why,"reads":*r.reads.borrow(),"accepted":accepted,"publication":latest}),
        );
        if let Some(journal) = self.journal.borrow_mut().as_mut() {
            let graph = self.graph.borrow();
            let snapshot = jpp_ledger::Snapshot {
                settled_reads: rec
                    .settled_reads
                    .iter()
                    .filter_map(|(name, v)| {
                        v.map(|v| jpp_ledger::VersionAt {
                            unit: name.clone(),
                            version: v.into(),
                        })
                    })
                    .collect(),
                shared: rec
                    .shared_snap
                    .iter()
                    .map(|(unit, v)| jpp_ledger::VersionAt {
                        unit: unit.clone(),
                        version: (*v).into(),
                    })
                    .collect(),
            };
            let peeks = rec
                .peeks
                .iter()
                .map(|(prog, v, s, h)| jpp_ledger::Peek {
                    prog: prog.clone(),
                    version: (*v).into(),
                    state: match s.name() {
                        "进行中" => PubState::InProgress,
                        "已修正" => PubState::Revised,
                        "未决" => PubState::Unsure,
                        _ => PubState::Settled,
                    },
                    hash: h.clone(),
                })
                .collect();
            journal.add(
                &Entry::Attempt {
                    program: r.name.clone(),
                    n: number,
                    host_epoch: rec.host_epoch.into(),
                    flush_epoch: rec.flush_epoch.into(),
                    snapshot,
                    peeks,
                    stale: if accepted {
                        Vec::new()
                    } else {
                        vec!["superseded".into()]
                    },
                },
                &attempt_trace,
            )?;
            if accepted
                && let Some((version, state, _)) = &latest
                && Some(*version) != journalled.get()
            {
                let state = match *state {
                    "running" => PubState::InProgress,
                    "revised" => PubState::Revised,
                    "unsure" => PubState::Unsure,
                    _ => PubState::Settled,
                };
                journal.add(
                    &Entry::Publish {
                        attempt: AttemptRef {
                            program: r.name.clone(),
                            n: number,
                        },
                        version: (*version).into(),
                        state,
                        cause: None,
                        hash: graph.fingerprint(&r.name).unwrap().0.to_owned(),
                    },
                    &attempt_trace,
                )?;
            }
        }
        if latest.as_ref().map(|(v, _, _)| *v) != previous {
            for other in &self.programs {
                if other
                    .reads
                    .borrow()
                    .iter()
                    .any(|(mode, key)| mode != "Source" && *key == r.name)
                {
                    run.causes
                        .borrow_mut()
                        .entry(other.name.clone())
                        .or_default()
                        .push(r.name.clone());
                }
            }
        }
        Ok(())
    }
}

pub fn run(args: &[String]) -> Result<(), String> {
    let opts = Options::parse(args)?;
    let mut out = std::io::stdout().lock();
    if opts.events == Path::new("-") {
        let (sender, receiver) = mpsc::channel();
        std::thread::spawn(move || {
            for (i, line) in std::io::stdin().lock().lines().enumerate() {
                let parsed = match line {
                    Ok(line) if line.trim().is_empty() => continue,
                    Ok(line) => serde_json::from_str::<Event>(&line)
                        .map_err(|e| format!("event line {}: {e}", i + 1)),
                    Err(e) => Err(e.to_string()),
                };
                if sender.send(parsed).is_err() {
                    break;
                }
            }
        });
        let receiver = Rc::new(RefCell::new(receiver));
        let engine = Engine::load(&opts, Some(receiver.clone()))?;
        loop {
            let next = { receiver.borrow().recv() };
            let event = match next {
                Ok(event) => event?,
                Err(_) => break,
            };
            engine
                .pending
                .borrow_mut()
                .push_back(engine.prepare_event(event)?);
            loop {
                let run = { engine.pending.borrow_mut().pop_front() };
                let Some(run) = run else { break };
                writeln!(out, "{}", engine.drive_event(run)?).map_err(|e| e.to_string())?;
                out.flush().map_err(|e| e.to_string())?;
            }
        }
    } else {
        let input = BufReader::new(
            File::open(&opts.events).map_err(|e| format!("{}: {e}", opts.events.display()))?,
        );
        let engine = Engine::load(&opts, None)?;
        for (i, line) in input.lines().enumerate() {
            let line = line.map_err(|e| e.to_string())?;
            if line.trim().is_empty() {
                continue;
            }
            let event =
                serde_json::from_str(&line).map_err(|e| format!("event line {}: {e}", i + 1))?;
            let run = engine.prepare_event(event)?;
            writeln!(out, "{}", engine.drive_event(run)?).map_err(|e| e.to_string())?;
            out.flush().map_err(|e| e.to_string())?;
        }
    }
    Ok(())
}
