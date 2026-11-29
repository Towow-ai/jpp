//! Paid, opt-in system comparison. The judge is live only for the final question;
//! a fixed generator and fixed internal routing isolate the outgoing binary labels.
#![cfg(feature = "live")]
use jpp::backends::jev::JevClient;
use jpp::effects::{CalibStore, EffectError, FnPort, GenResult, JudgeResult, Ports, ReplayPorts};
use jpp::ledger::Ledger;
use jpp::value::Answer;
use jpp::{ActionRegistry, EntryArgs, Session};
use serde_json::{Value, json};
use std::{cell::RefCell, fs, path::PathBuf, time::Duration};

#[test]
#[ignore = "paid JEV request; use the preregistered comparison runner"]
fn real_judge_fixed_generation() {
    let root = PathBuf::from(std::env::var("JPP_DERIVE_ROOT").unwrap());
    let output = PathBuf::from(std::env::var("JPP_DERIVE_RESULTS").unwrap());
    let arm = std::env::var("JPP_DERIVE_ARM").unwrap();
    let data: Value =
        serde_json::from_str(include_str!("data/derive-20261129-truth.json")).unwrap();
    let mut items = data["items"].as_array().unwrap().clone();
    for item in &mut items {
        item.as_object_mut().unwrap().remove("truth");
    }
    let literal = serde_json::to_string(&serde_json::to_string(&items).unwrap()).unwrap();
    let question = data["question"].as_str().unwrap();
    let question_spec = json!({"op": "test", "text": question, "labels": data["labels"]});
    let purpose_text = serde_json::to_string(data["purpose"].as_str().unwrap()).unwrap();
    let src = format!(
        r#"import "../../lib/derive/purpose.jpp";
budget {{calls: 100, cost: 0.1, depth: 8192}};
let rows = parse_json({literal});
let items = map(rows, fn(row) {{ {{on: mat(row)}} }});
let r = purpose_run({purpose_text}, items, {{sample: 1, judge_diag: false}});
{{value: r.value, pending: r.pending, detail: r.detail}}"#
    );
    let work = root.join("target/factorial-live");
    fs::create_dir_all(&work).unwrap();
    let path = work.join("program.jpp");
    fs::write(&path, src).unwrap();
    let loaded = jpp::syntax::loader::load(&path).unwrap();
    let program = jpp::lower(&loaded.program).unwrap();
    let profile: Value =
        serde_json::from_str(&fs::read_to_string(root.join("profile.json")).unwrap()).unwrap();
    let price = profile["cost"]["price_usd_per_input_token"]
        .as_f64()
        .unwrap();
    let client = RefCell::new(
        JevClient::live("jev-1.13.0", Some(price), Some(Duration::from_secs(15))).unwrap(),
    );
    let observations = RefCell::new(Vec::<Value>::new());
    let prompts = RefCell::new(Vec::<String>::new());
    let ports = Ports::new()
        .with(FnPort::judge("jev-1.13.0", |s, qs| {
            let mut answers = Vec::new();
            let mut tokens = 0;
            let mut cost = 0.0;
            for q in qs {
                if q.text == question {
                    let r = client.borrow_mut().judge(s, &[q])?;
                    let id = s.on[0].content["id"].clone();
                    let row = json!({"id": id, "hash": q.hash, "form": q.form_hash, "labels": q.labels,
                                     "request": JevClient::request_body("jev-1.13.0", s, &[q]),
                                     "answer": r.answers[0], "tokens": r.tokens, "cost": r.cost});
                    observations.borrow_mut().push(row.clone());
                    use std::io::Write;
                    let mut f = fs::OpenOptions::new().create(true).append(true).open(output.join(format!("{arm}.partial.jsonl"))).unwrap();
                    writeln!(f, "{}", row).unwrap();
                    answers.extend(r.answers);
                    tokens += r.tokens;
                    cost += r.cost;
                } else if q.text.contains("已认证的题问的是同一件事") {
                    let mut scores = vec![0.0; s.over.len()];
                    *scores.last_mut().unwrap() = 1.0;
                    answers.push(Answer::Choice(scores));
                } else {
                    answers.push(Answer::Noul(0.9));
                }
            }
            Ok::<_, EffectError>(JudgeResult {answers, tokens, cost, mode_share: vec![], perms: vec![], confidence: vec![]})
        }))
        .with(FnPort::generate("fixed-generation", |p, _, _, _| {
            prompts.borrow_mut().push(p.to_string());
            let outputs = if p.contains("字面前提题") { vec![] }
            else if p.starts_with("下面是一段目的") {
                vec![json!({"predicates": [{"text": "记录明确提出可执行的处理措施", "cut": "binary", "field": "action"}], "done": ["action"]})]
            } else { vec![question_spec.clone()] };
            Ok(GenResult {outputs, ..Default::default()})
        }));
    let calib = CalibStore::new();
    let acts = ActionRegistry::new();
    let mut ledger = Ledger::new();
    let out = Session::new(ports, &calib, &acts)
        .with_companions(jpp::interp::CompanionMode::Off)
        .run(&program, &EntryArgs::default(), &mut ledger)
        .unwrap();
    let replay = Session::new(ReplayPorts::ports("jev-1.13.0"), &calib, &acts)
        .with_companions(jpp::interp::CompanionMode::Off)
        .replay(&program, &EntryArgs::default(), &mut ledger)
        .unwrap();
    assert_eq!(
        out.value_json(),
        replay.value_json(),
        "same-library replay differs"
    );
    assert_eq!(
        observations.borrow().len(),
        12,
        "every sample must have a live observation"
    );
    fs::write(output.join(format!("{arm}.ledger.jsonl")), ledger.encode()).unwrap();
    fs::write(
        output.join(format!("{arm}.json")),
        serde_json::to_vec_pretty(&json!({
            "arm": arm, "question": question, "calls": client.borrow().calls(),
            "observations": observations.into_inner(), "prompts": prompts.into_inner(),
            "out": out.value_json(), "same_library_replay_equal": true
        }))
        .unwrap(),
    )
    .unwrap();
}
