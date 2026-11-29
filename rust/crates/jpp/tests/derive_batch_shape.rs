//! 2026-11-29: all-item field summaries through the ordinary purpose entry.
mod derive_support;
use derive_support::*;
use jpp::value::Answer;
use serde_json::{Value, json};
use std::cell::RefCell;

fn sample(reverse: bool) -> Vec<Value> {
    let data: Value =
        serde_json::from_str(include_str!("data/derive-20261129-truth.json")).unwrap();
    let mut items = data["items"].as_array().unwrap().clone();
    for item in &mut items {
        item.as_object_mut().unwrap().remove("truth");
    }
    if reverse {
        items.reverse();
    }
    items
}

fn program(items: &[Value]) -> String {
    let json_string = serde_json::to_string(&serde_json::to_string(items).unwrap()).unwrap();
    format!(
        r#"import "../../lib/derive/purpose.jpp";
budget {{calls: 500, cost: 0, depth: 8192}};
let rows = parse_json({json_string});
let items = map(rows, fn(row) {{ {{on: mat(row)}} }});
let r = purpose_run("判断每条风险记录是否明确提出可执行的处理措施。", items, {{sample: 1, judge_diag: false}});
{{value: r.value, pending: r.pending, detail: r.detail}}"#
    )
}

fn run(items: &[Value]) -> (Value, Vec<String>) {
    let prompts = RefCell::new(Vec::new());
    let r = 跑_按提示(&program(items), |t, _, s| {
        if t.contains("已认证的题问的是同一件事") {
            let mut xs = vec![0.0; s.over.len()];
            *xs.last_mut().unwrap() = 1.0;
            Answer::Choice(xs)
        } else {
            Answer::Noul(0.9)
        }
    }, |p| {
        prompts.borrow_mut().push(p.to_string());
        if p.contains("字面前提题") {
            vec![json!({"op": "code", "field": "mitigation_detail", "check": "has", "if_false": {"falls_to": "unanswerable"}})]
        } else if p.starts_with("下面是一段目的") {
            vec![json!({"predicates": [{"text": "记录明确提出可执行的处理措施", "cut": "binary", "field": "has_action"}], "done": ["has_action"]})]
        } else {
            vec![json!({"op": "test", "text": "这条记录提出了可执行的处理措施吗？"})]
        }
    }).unwrap();
    (r.out.value_json(), prompts.into_inner())
}

fn field_summary(prompt: &str) -> &str {
    prompt
        .split("字段：")
        .nth(1)
        .unwrap()
        .split('。')
        .next()
        .unwrap()
}

#[test]
fn purpose_and_premise_see_the_same_sorted_counts_for_the_whole_batch() {
    let (v, forward) = run(&sample(false));
    let (_, reverse) = run(&sample(true));
    let purpose = |ps: &[String]| {
        ps.iter()
            .find(|p| p.contains("拆成出题守则"))
            .unwrap()
            .clone()
    };
    let premise = |ps: &[String]| {
        ps.iter()
            .find(|p| p.contains("字面前提题"))
            .unwrap()
            .clone()
    };
    let p1 = purpose(&forward);
    let p2 = purpose(&reverse);
    let pr1 = premise(&forward);
    let pr2 = premise(&reverse);
    let expected =
        "description（12/12 条）、id（12/12 条）、mitigation_detail（4/12 条）、owner（4/12 条）";
    assert!(p1.contains(expected), "{p1}");
    assert_eq!(p1, p2);
    assert_eq!(field_summary(&pr1), expected);
    assert_eq!(field_summary(&pr1), field_summary(&pr2));
    assert!(!p1.contains("truth"));
    assert!(!pr1.contains("truth"));
    assert_eq!(
        v["detail"]["premise"]["code"][0]["spec"]["field"],
        "mitigation_detail"
    );
    assert_eq!(v["detail"]["premise"]["excluded"], 8);
}

#[test]
fn empty_mixed_nested_and_null_count_presence_once() {
    let src = r#"import "../../lib/derive/purpose.jpp";
budget {calls: 1, cost: 0, depth: 8192};
let xs = [{on: mat("text")}, {on: mat({z: unit, a: {nested: 1}})}, {on: mat({z: 1, a: 3})}];
{empty: purpose_shape([]), none: premise_shape([{on: mat("text")}]),
 names: purpose_shape(xs), premise: premise_shape(xs), summary: derive_shape_hint(xs),
 reversed: derive_shape_hint(reverse(xs))}"#;
    let r = 跑(src, |_, _, _| panic!("no judge calls"), vec![]).unwrap();
    let v = r.out.value_json();
    assert_eq!(v["empty"], json!([]));
    assert_eq!(v["none"], json!([]));
    assert_eq!(v["names"], json!(["a", "z"]));
    assert_eq!(v["premise"], v["names"]);
    assert_eq!(v["summary"], json!(["a（2/3 条）", "z（2/3 条）"]));
    assert_eq!(v["reversed"], v["summary"]);
}
