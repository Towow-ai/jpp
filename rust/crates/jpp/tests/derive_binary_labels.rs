//! 2026-11-29: generated binary descriptions reach JEV and preserve identity.
mod derive_support;
use derive_support::*;
use jpp::backends::jev::JevClient;
use jpp::value::Answer;
use serde_json::{Value, json};
use std::cell::RefCell;

const Q: &str = "这条记录提出了可执行的处理措施吗？";
const YES: &str = "提出了明确的处理措施";
const NO: &str = "没有提出明确的处理措施";

type CapturedJudgment = (String, Option<(String, String)>, Value);

fn purpose_case(spec: Value) -> (Vec<CapturedJudgment>, Value) {
    let captured = RefCell::new(Vec::new());
    let src = r#"import "../../lib/derive/purpose.jpp";
budget {calls: 100, cost: 0, depth: 8192};
let r = purpose_run("判断处理措施是否明确", [{on: mat({description: "备用产线已经启用"})}], {sample: 1, judge_diag: false});
{value: r.value, detail: r.detail}"#;
    let r = 跑_按提示(src, |t, q, s| {
        if t.contains("已认证的题问的是同一件事") {
            let mut xs = vec![0.0; s.over.len()];
            *xs.last_mut().unwrap() = 1.0;
            Answer::Choice(xs)
        } else {
            if t == Q {
                let labels = q.labels.as_ref().map(|l| (l.yes.clone(), l.no.clone()));
                captured.borrow_mut().push((q.hash.clone(), labels, JevClient::request_body("jev-1.13.0", s, &[q])));
            }
            Answer::Noul(0.9)
        }
    }, |p| {
        if p.contains("字面前提题") { vec![] }
        else if p.starts_with("下面是一段目的") {
            vec![json!({"predicates": [{"text": "处理措施明确", "cut": "binary", "field": "action"}], "done": ["action"]})]
        } else { vec![spec.clone()] }
    }).unwrap();
    (captured.into_inner(), r.out.value_json())
}

#[test]
fn purpose_entry_preserves_generated_descriptions_in_the_wire_request_and_identity() {
    let (got, result) =
        purpose_case(json!({"op": "test", "text": Q, "labels": {"yes": YES, "no": NO}}));
    let (fallback, _) = purpose_case(json!({"op": "test", "text": Q}));
    assert_eq!(result["value"][0]["fields"]["action"], true);
    let (hash, labels, body) = got.last().expect("final judgment was not made");
    assert_eq!(labels, &Some((YES.into(), NO.into())));
    assert_eq!(
        body["questions"]["q0"]["criteria"],
        json!({"true": YES, "false": NO})
    );
    assert_ne!(
        hash,
        &fallback.last().unwrap().0,
        "descriptions change question identity"
    );
    let fallback_labels = fallback.last().unwrap().1.as_ref().unwrap();
    assert!(!fallback_labels.0.is_empty() && !fallback_labels.1.is_empty());
    assert_ne!(fallback_labels.0, fallback_labels.1);
}

#[test]
fn parameterized_derived_questions_share_form_and_send_no_unfilled_placeholders() {
    let seen = RefCell::new(Vec::new());
    let src = r#"import "../../lib/derive/node.jpp";
budget {calls: 10, cost: 0, depth: 8192};
let f = derive_form("test", "答案是否至少达到{bin}？", {}, {});
let a = fill(f, {bin: "中"});
let b = fill(f, {bin: "高"});
let rs = judge(state(mat("一项方案")), [a, b]);
{a: exit_kind(cut(rs[0])), b: exit_kind(cut(rs[1]))}"#;
    跑(
        src,
        |_, q, s| {
            seen.borrow_mut().push((
                q.hash.clone(),
                q.form_hash.clone(),
                q.labels.clone(),
                JevClient::request_body("jev-1.13.0", s, &[q]),
            ));
            Answer::Noul(0.9)
        },
        vec![],
    )
    .unwrap();
    let got = seen.into_inner();
    assert_eq!(got.len(), 2);
    assert_eq!(got[0].1, got[1].1);
    assert_ne!(got[0].0, got[1].0);
    for (_, _, labels, body) in got {
        let l = labels.expect("derived test must carry descriptions");
        assert!(!l.yes.contains('{') && !l.no.contains('{'));
        assert!(!l.yes.is_empty() && !l.no.is_empty() && l.yes != l.no);
        assert_eq!(
            body["questions"]["q0"]["criteria"],
            json!({"true": l.yes, "false": l.no})
        );
    }
}

#[test]
fn explicit_author_labels_win_and_invalid_generated_labels_are_rejected() {
    let captured = RefCell::new(None);
    let src = r#"import "../../lib/derive/elicit.jpp";
budget {calls: 3, cost: 0, depth: 8192};
let f = derive_form("test", "是否完成？", {labels: {yes: "作者定义的完成", no: "作者定义的未完成"}}, {});
let e = cut(judge(state(mat("已完成")), fill(f, {})));
{exit: exit_kind(e), bad: derive_spec_bad({op: "test", text: "完成吗？", labels: {yes: "只有一边"}}),
 bad_type: derive_spec_bad({op: "test", text: "完成吗？", labels: "错误"}),
 bad_op: derive_spec_bad({op: "select", text: "哪项？", over: ["甲", "乙"], labels: {yes: "是", no: "否"}})}"#;
    let r = 跑(
        src,
        |_, q, s| {
            *captured.borrow_mut() = Some(JevClient::request_body("jev-1.13.0", s, &[q]));
            Answer::Noul(0.9)
        },
        vec![],
    )
    .unwrap();
    assert_eq!(r.out.value_json()["bad"], "parse");
    assert_eq!(r.out.value_json()["bad_type"], "parse");
    assert_eq!(r.out.value_json()["bad_op"], "parse");
    assert_eq!(
        captured.into_inner().unwrap()["questions"]["q0"]["criteria"],
        json!({"true": "作者定义的完成", "false": "作者定义的未完成"})
    );
}

#[test]
fn generated_premise_passes_its_own_descriptions_to_the_judge() {
    let seen = RefCell::new(false);
    let premise = "材料里写明了这家供应商做过汽车零件吗？";
    let src = r#"import "../../lib/derive/premise.jpp";
budget {calls: 100, cost: 0, depth: 8192};
let items = [{on: mat({kind: "汽车"})}, {on: mat({kind: "玩具"})}];
let p = purpose_premises("挑选供应商", ["是否适合"], items, {}, []);
{premises: map(p.premises, fn(x) { x.q }), pending: p.carry}"#;
    let r = 跑_按提示(src, |t, q, s| {
        if t == premise {
            let l = q.labels.as_ref().unwrap();
            assert_eq!((&l.yes, &l.no), (&"做过汽车零件".to_string(), &"没有做过汽车零件".to_string()));
            *seen.borrow_mut() = true;
            Answer::Noul(if s.on[0].content["kind"] == "汽车" { 0.9 } else { 0.1 })
        } else { Answer::Noul(0.9) }
    }, |_| vec![json!({"op": "test", "text": premise, "labels": {"yes": "做过汽车零件", "no": "没有做过汽车零件"}, "if_false": {"falls_to": "unanswerable"}})]).unwrap();
    assert!(*seen.borrow());
    assert_eq!(r.out.value_json()["premises"], json!([premise]));
}

#[test]
fn question_bank_entry_keeps_its_existing_no_labels() {
    let seen = RefCell::new(false);
    let src = r#"import "../../lib/derive/modules.jpp";
budget {calls: 20, cost: 0, depth: 8192};
let r = modules_run({material: [{on: mat("删掉最后一份备份")}], predicates: [{text: "这项操作难以撤销", cut: "binary"}]}, {});
{value: r.value, detail: r.detail}"#;
    let r = 跑(
        src,
        |t, q, s| {
            if t.contains("已认证的题问的是同一件事") {
                let i = s
                    .over
                    .iter()
                    .position(|x| {
                        x.content
                            .as_str()
                            .is_some_and(|x| x.contains("很难或无法完全撤销"))
                    })
                    .unwrap();
                let mut xs = vec![0.0; s.over.len()];
                xs[i] = 1.0;
                Answer::Choice(xs)
            } else {
                if t.contains("很难或无法完全撤销") {
                    *seen.borrow_mut() = true;
                    assert!(q.labels.is_none());
                }
                Answer::Noul(0.9)
            }
        },
        vec![],
    )
    .unwrap();
    assert_eq!(
        r.out.value_json()["detail"]["bank"][0]["hit"],
        "hard_to_undo"
    );
    assert!(*seen.borrow());
}

#[test]
fn calibration_form_spec_keeps_old_identity_and_accounts_for_binary_labels() {
    let old: jpp::truth::FormSpec =
        serde_json::from_value(json!({"op": "test", "template": "完成了吗？"})).unwrap();
    let labelled: jpp::truth::FormSpec = serde_json::from_value(
        json!({"op": "test", "template": "完成了吗？", "labels": {"yes": YES, "no": NO}}),
    )
    .unwrap();
    let form = jpp::value::Form::new(
        jpp::value::Op::Test,
        "完成了吗？",
        "",
        vec![],
        vec![],
        None,
        None,
    )
    .unwrap();
    let old_key = jpp::effects::CalibStore::form_key(&form.hash);
    let labelled_key = jpp::effects::CalibStore::form_key(
        &form
            .with_labels(Some(jpp::value::TestLabels {
                yes: YES.into(),
                no: NO.into(),
            }))
            .hash,
    );
    assert_eq!(old.key().unwrap(), old_key);
    assert_eq!(labelled.key().unwrap(), labelled_key);
    assert_ne!(old_key, labelled_key);
    let invalid: jpp::truth::FormSpec = serde_json::from_value(
        json!({"op": "select", "template": "哪项？", "labels": {"yes": YES, "no": NO}}),
    )
    .unwrap();
    assert!(invalid.key().is_err());
}
