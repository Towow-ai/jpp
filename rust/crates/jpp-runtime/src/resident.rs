use super::*;
use jpp_cell::{Attempt, CellGraph, CellValue, Ctx, DebtTok, PState, UnsureCause};
use std::cell::RefCell;

#[derive(Clone)]
pub struct Publication(Option<Value>);

impl CellValue for Publication {
    fn content_hash(&self) -> String {
        match &self.0 {
            None => "removed".into(),
            // Include native types, per-leaf provenance and guard evidence. The
            // human-readable JSON representation intentionally omits these.
            Some(v) => hash_of(&["resident-value", &format!("{v:?}")]),
        }
    }
    fn unsure_exits(&self, out: &mut Vec<(Option<DebtTok>, UnsureCause)>) {
        if let Some(v) = &self.0 {
            visit_exits(v, &mut |e| {
                if let Some(why) = e.why() {
                    let key = e.ledger_key.borrow();
                    let token = (!key.is_empty()).then(|| DebtTok(key.as_str().into()));
                    out.push((token, why.cause));
                }
            });
        }
    }
}

/// Reject handles whose data or responsibility belongs to one interpreter.
/// Values are otherwise transferred as native values, including provenance.
pub fn transferable(value: &Value) -> Result<(), String> {
    match value {
        Value::List(items) => items.iter().try_for_each(transferable),
        Value::Record(fields) => fields.iter().try_for_each(|(_, value)| transferable(value)),
        Value::Unit
        | Value::Int(..)
        | Value::Float(..)
        | Value::Bool(..)
        | Value::Text(..)
        | Value::Mat(..)
        | Value::State(..)
        | Value::Question(..)
        | Value::Form(..)
        | Value::Fail(..) => Ok(()),
        other => Err(format!(
            "E-resident-value: {} 属于原运行时，不能跨程序传递",
            other.type_name()
        )),
    }
}

pub struct ResidentGraph(CellGraph<Publication>);

impl Default for ResidentGraph {
    fn default() -> Self {
        Self(CellGraph::new())
    }
}

impl ResidentGraph {
    pub fn register(&mut self, name: &str) -> Result<(), String> {
        if self.0.programs().iter().any(|p| p == name) {
            return Err(format!("E-program-dup: {name}"));
        }
        self.0.add_external_program(name);
        self.0.wake(name);
        Ok(())
    }
    pub fn event(&mut self, changes: Vec<(String, Option<Value>)>) -> BTreeSet<String> {
        let mut changed = BTreeSet::new();
        let mut writes = Vec::new();
        for (key, value) in changes {
            let new = Publication(value);
            let old = self.0.source_now(&key).unwrap_or(Publication(None));
            if old.content_hash() != new.content_hash() {
                changed.insert(key.clone());
                writes.push((key, new));
            }
        }
        self.0.host_event(writes);
        changed
    }
    pub fn retract_dirty(&mut self) {
        self.0.retract_dirty(Publication(None));
    }
    pub fn wake(&mut self, name: &str) {
        self.0.wake(name);
    }
    pub fn dirty(&self, name: &str) -> bool {
        self.0.is_dirty(name)
    }
    pub fn last_attempt(&self, name: &str) -> Option<&jpp_cell::AttemptRec> {
        self.0.attempts(name).last()
    }
    pub fn fingerprint(&self, name: &str) -> Option<(&str, &'static str)> {
        self.0
            .latest(name)
            .map(|p| (p.hash.as_str(), p.state.name()))
    }
    pub fn latest(&self, name: &str) -> Option<(u32, &'static str, Json)> {
        let p = self.0.latest(name)?;
        let state = if p.value.0.is_none() {
            "withdrawn"
        } else {
            match p.state {
                PState::Settled => "settled",
                PState::InProgress => "running",
                PState::Revised => "revised",
                PState::Unsure => "unsure",
            }
        };
        Some((
            p.version,
            state,
            p.value.0.as_ref().map_or(Json::Null, Value::to_json),
        ))
    }
    pub fn publish(&mut self, a: &Attempt<Publication>, value: Value) -> bool {
        self.0.publish_current(a, Publication(Some(value)))
    }
    pub fn current(&self, a: &Attempt<Publication>) -> bool {
        self.0.current_attempt(a)
    }
    pub fn commit(
        &mut self,
        attempt: ResidentCommit,
        cancelled: bool,
    ) -> (bool, jpp_cell::AttemptRec) {
        let id = attempt.attempt.program().to_owned();
        if cancelled || !self.0.current_attempt(&attempt.attempt) {
            return (false, self.0.abandon(attempt.attempt));
        }
        let accepted = self.0.close_current(attempt.attempt, attempt.output);
        (
            accepted,
            self.0
                .attempts(&id)
                .last()
                .expect("committed attempt")
                .clone(),
        )
    }
}

pub type ProgressHook<'a> = dyn Fn(&Attempt<Publication>, Value, u64, &jpp_ledger::Ledger) -> Result<Option<u64>, String>
    + 'a;

pub struct ResidentAttempt<'a> {
    graph: Rc<RefCell<ResidentGraph>>,
    attempt: RefCell<Option<Attempt<Publication>>>,
    partial: RefCell<Value>,
    reads: RefCell<Vec<(String, String)>>,
    progress_hook: &'a ProgressHook<'a>,
}

pub struct ResidentCommit {
    attempt: Attempt<Publication>,
    output: Result<Publication, Publication>,
    pub reads: Vec<(String, String)>,
}

impl<'a> ResidentAttempt<'a> {
    pub fn open(
        graph: Rc<RefCell<ResidentGraph>>,
        name: &str,
        progress_hook: &'a ProgressHook<'a>,
    ) -> Self {
        let attempt = graph.borrow_mut().0.open(name);
        Self {
            graph,
            attempt: RefCell::new(Some(attempt)),
            partial: RefCell::new(Value::Unit),
            reads: RefCell::new(Vec::new()),
            progress_hook,
        }
    }
    pub fn finish(self, value: Option<Value>) -> ResidentCommit {
        let partial = self.partial.into_inner();
        let output = value
            .map(|v| Publication(Some(v)))
            .ok_or(Publication(Some(partial)));
        ResidentCommit {
            attempt: self.attempt.into_inner().expect("resident attempt"),
            output,
            reads: self.reads.into_inner(),
        }
    }
}

impl ResidentPort for ResidentAttempt<'_> {
    fn read(&self, mode: ResidentRead, key: &str) -> Result<Option<Value>, String> {
        let attempt = self.attempt.borrow_mut().take().expect("resident attempt");
        let mut graph = self.graph.borrow_mut();
        let mut ctx = Ctx::resume(&mut graph.0, attempt);
        let result = if !matches!(mode, ResidentRead::Source) && !ctx.knows_peer(key) {
            Err(format!("unknown resident peer {key}"))
        } else {
            self.reads
                .borrow_mut()
                .push((format!("{mode:?}"), key.into()));
            let v = match mode {
                ResidentRead::Source => ctx.source(key),
                ResidentRead::Peek => ctx.peek(key).map(|p| p.value),
                ResidentRead::Settled => ctx.settled(key),
            };
            Ok(v.and_then(|v| v.0))
        };
        *self.attempt.borrow_mut() = Some(ctx.suspend());
        result
    }
    fn progress(
        &self,
        value: Value,
        used: u64,
        ledger: &jpp_ledger::Ledger,
    ) -> Result<Option<u64>, String> {
        transferable(&value)?;
        *self.partial.borrow_mut() = value.clone();
        let attempt = self.attempt.borrow();
        (self.progress_hook)(
            attempt.as_ref().expect("resident attempt"),
            value,
            used,
            ledger,
        )
    }
}

#[derive(Clone, Copy, Debug)]
pub enum ResidentRead {
    Source,
    Peek,
    Settled,
}

/// `progress` returns the remaining local call ceiling, or None if the active
/// attempt became stale while another resident or host event was processed.
pub trait ResidentPort {
    fn read(&self, mode: ResidentRead, key: &str) -> Result<Option<Value>, String>;
    fn progress(
        &self,
        value: Value,
        used: u64,
        ledger: &jpp_ledger::Ledger,
    ) -> Result<Option<u64>, String>;
}

impl<'a> Interp<'a> {
    pub fn set_resident(&mut self, port: &'a dyn ResidentPort) {
        self.resident = Some(port);
    }

    pub(crate) fn resident_builtin(&mut self, name: &str, args: Vec<Value>, sp: Span) -> R<Value> {
        let port = self.resident.ok_or_else(|| {
            RtError::new(
                Some("E-resident"),
                format!("{name} requires a resident entry"),
                sp,
            )
        })?;
        let [arg] = args.as_slice() else {
            return err(Some("E-rt-arity"), format!("{name} takes one argument"), sp);
        };
        if name == "progress" {
            // The shared trace must record everything already performed before
            // the publication and any downstream attempt it wakes.
            self.层末落盘()?;
            let used = self.cost.calls + self.audit.calls + self.生成预留() + self.推迟预留().0;
            let cap = port
                .progress(arg.clone(), used, self.ledger.view())
                .map_err(|s| RtError::new(Some("E-resident"), s, sp))?;
            return match cap {
                Some(cap) => {
                    if cap < self.budget.calls {
                        self.budget.calls = cap;
                        // The carry ledger also needs the reduced ceiling: merely
                        // changing the in-memory budget would overstate the balance.
                        self.账本追加(Entry::CarryCap {
                            calls: cap,
                            usd: self.budget.cost,
                            secs: self.budget.latency_p95,
                            asks: self.budget.escalate.unwrap_or(0),
                            depth_cap: self.budget.depth.unwrap_or(DEFAULT_DEPTH),
                        });
                    }
                    Ok(arg.clone())
                }
                None => Err(Fault::Halt(Pending {
                    cause: "resident_stale".into(),
                    key: String::new(),
                    site: sp,
                    detail: name.into(),
                })),
            };
        }
        let Value::Text(key, _) = arg else {
            return err(Some("E-rt-arg"), format!("{name} expects a text key"), sp);
        };
        let mode = match name {
            "peek" => ResidentRead::Peek,
            "settled" => ResidentRead::Settled,
            _ => ResidentRead::Source,
        };
        match port
            .read(mode, key)
            .map_err(|s| RtError::new(Some("E-resident"), s, sp))?
        {
            Some(v) => Ok(v),
            None if matches!(name, "await_source" | "settled") => Err(Fault::Halt(Pending {
                cause: "resident_wait".into(),
                key: key.to_string(),
                site: sp,
                detail: name.into(),
            })),
            None => Ok(Value::Unit),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn publication_hash_includes_guard_evidence_inside_containers() {
        let plain = Value::record(vec![("answer".into(), Value::bool(true))]);
        let witnessed = Value::record(vec![(
            "answer".into(),
            Value::Bool(
                true,
                Provenance::trusted(),
                GuardEv {
                    from_releasing_judgement: true,
                    via_ask: false,
                },
            ),
        )]);
        assert_eq!(plain.to_json(), witnessed.to_json());
        assert_eq!(plain.taint(), witnessed.taint());
        assert_ne!(
            Publication(Some(plain)).content_hash(),
            Publication(Some(witnessed)).content_hash()
        );
    }

    #[test]
    fn rejects_runtime_handles_even_when_nested() {
        let value = Value::record(vec![(
            "nested".into(),
            Value::list(vec![Value::Builtin("len")]),
        )]);
        assert!(
            transferable(&value)
                .unwrap_err()
                .contains("E-resident-value")
        );
        assert!(transferable(&Value::record(vec![("plain".into(), Value::int(1))])).is_ok());
    }
}
