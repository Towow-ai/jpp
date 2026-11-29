//! 料库标记的宿主侧（步 29，B20 第 1 种；主控:B0460）：`.jpp` 经两个宿主变换读、写材料上的标记。
//!
//! **标记**是「某份材料在某种判断及切分条件下的答案」，与目的无关。作用域包含完整题、材料来源、
//! 模型、画像、校准库、渲染版本及切法；旧格式缺身份，不能被新选料路径复用。内容有出口（`act`、`ignore`、`unsure:<原因>`）、
//! 来源出口键（产生这个答案的判断的账本键）、前提题字面、第一次写它的目的。
//!
//! **临时口子**：料库的最终形态等骨架裁定；这里只定义 [`MarkStore`] 这一个窄接口，具体存储由宿主给
//! （`jpp::store::FileMatStore` 是最简单的文件实现）。B65 限制的是按哈希取回材料内容，读写标记是 B20 第 1 种
//! 「每层答案留在材料上、别的目的读得到」必须有的出口（主控裁定 2026-09-29）。
//!
//! 两个变换（`s_library_with` 在装了料库时注册；每层批量调一次）：
//! - `transform("mat_marks", mat({premise, mats: [哈希…]}))` → `[{hash, found, exit?, p?, source_key?, purpose?}]`，
//!   与 `mats` 等长同序；`found` 为假表示该材料在这道前提题上没有标记。**只读**，不区分已决与未决，复用与否由
//!   `select.jpp` 定（未决不复用，意图汇编 7c）。
//! - `transform("mat_mark", mat({purpose, premise, marks: [{mat, exit, p?, source_key}…]}))` → `{written: n}`。
//!   同键重写幂等（后写覆盖先写，`first_purpose` 保留最先写的目的）。
//!
//! 宿主没装料库时两个变换仍在（读一律 `found: false`，写不写、返回 `stored: false`），所以 `select.jpp` 不用探测
//! 有没有料库，没料库时自然退化为每层照发；报告的 `detail.stored` 说明这次有没有存。
//!
//! 变换版本固定：审计重放按账本键（含版本）取账本记录，版本随料库内容变会让旧账本重放失败。
//! 缓存边界（Z0206 已处理，Z0222 改按位）：两个变换注册时带 `reads_external_state`，`jpp::store::CacheIndex` 建索引时
//! 按这一位跳过它们的条目，标记读写不跨运行缓存；本运行内的复用与账本重放不经索引，照旧（`crates/jpp/tests/mat_marks_cache_boundary.rs`）。

use std::{
    collections::{HashMap, hash_map::Entry},
    rc::Rc,
};

use jpp_effects::{HostTaint, HostTransform};
use jpp_ir::key::hash_of;
use serde_json::{Value as Json, json};

/// 旧格式前提题的哈希，仅供旧接口与历史记录使用；不足以证明出口可复用。
pub fn premise_hash(premise: &str) -> String {
    hash_of(&["premise", premise])
}

/// 一条标记。
#[derive(Clone, Debug, PartialEq)]
pub struct Mark {
    /// 材料哈希（`Mat.hash`，也是 `MatStorePort` 的地址）
    pub mat: String,
    /// 前提题字面
    pub premise: String,
    /// 旧版前提哈希或带作用域的新版哈希。
    pub q: String,
    /// `act` | `ignore` | `unsure:<原因>`
    pub exit: String,
    /// 读数（记账用，不参与复用判断）
    pub p: Option<f64>,
    /// 产生这个答案的判断的账本键（来源出口键）
    pub source_key: String,
    /// 第一次写这条标记的目的
    pub first_purpose: String,
    /// 最近一次写它的目的
    pub purpose: String,
    /// 命中数（为 B0463 按最近被命中的运行数淘汰预留；本批只写 0）
    pub hits: u64,
    /// 新格式的可核对作用域；旧标记没有，不能用作新格式的已决结果。
    pub scope: Option<Json>,
}

impl Mark {
    /// 已决的答案（`act`、`ignore`）才可复用；未决重问（意图汇编 7c）。
    pub fn decided(&self) -> bool {
        self.exit == "act" || self.exit == "ignore"
    }
    pub fn to_json(&self) -> Json {
        let mut j = json!({
            "v": if self.scope.is_some() { 2 } else { 1 }, "mat": self.mat, "premise": self.premise, "q": self.q, "exit": self.exit,
            "p": self.p, "source_key": self.source_key,
            "first_purpose": self.first_purpose, "purpose": self.purpose, "hits": self.hits,
        });
        if let Some(scope) = &self.scope {
            j["scope"] = scope.clone();
        }
        j
    }
    pub fn from_json(j: &Json) -> Result<Mark, String> {
        let s = |k: &str| -> Result<String, String> {
            j.get(k)
                .and_then(Json::as_str)
                .map(String::from)
                .ok_or_else(|| format!("标记缺字段 {k}"))
        };
        Ok(Mark {
            mat: s("mat")?,
            premise: s("premise")?,
            q: s("q")?,
            exit: s("exit")?,
            p: j.get("p").and_then(Json::as_f64),
            source_key: s("source_key")?,
            first_purpose: s("first_purpose")?,
            purpose: s("purpose")?,
            hits: j.get("hits").and_then(Json::as_u64).unwrap_or(0),
            scope: j.get("scope").filter(|s| s.is_object()).cloned(),
        })
    }
}

/// 标记存储：宿主给的窄接口（`&self`，实现自己管内部可变）。
pub trait MarkStore {
    /// 材料 `mat` 在前提题及判断作用域 `q` 上的标记。
    fn read(&self, mat: &str, q: &str) -> Option<Mark>;
    /// 写一条标记（同键覆盖，`first_purpose` 沿用旧的）
    fn write(&self, mark: Mark) -> Result<(), String>;
}

fn text_field<'a>(j: &'a Json, k: &str) -> Result<&'a str, String> {
    j.get(k)
        .and_then(Json::as_str)
        .ok_or_else(|| format!("缺文字字段 {k}"))
}

/// 缺上下文或完整身份时拒绝匹配；旧调用（没有 identity）保留原接口但与新键隔离。
fn mark_key(
    premise: &str,
    r: &Json,
    material_identity: Option<&str>,
    context: Option<&Json>,
) -> Option<(String, Option<Json>)> {
    let Some(identity) = r.get("identity") else {
        return Some((premise_hash(premise), None));
    };
    let q = identity.as_object()?;
    q.get("question")?.as_str()?;
    q.get("question_hash")?.as_str()?;
    q.get("calib")?.as_str()?;
    q.get("form")?;
    q.get("line")?;
    let scope = json!({"version": 2, "context": context?, "identity": identity,
                       "material_identity": material_identity?});
    let h = hash_of(&["scoped-premise-v2", premise, &jpp_ir::key::canon(&scope)]);
    Some((h, Some(scope)))
}

/// 一次索引整批；同内容哈希出现多次时来源可能不同，不把任何一条视为可复用。
fn index_mats(mats: &[Json]) -> Result<HashMap<&str, Option<&str>>, String> {
    let mut index = HashMap::with_capacity(mats.len());
    for m in mats {
        let (hash, identity) = if let Some(hash) = m.as_str() {
            (hash, None)
        } else {
            (
                text_field(m, "hash")?,
                m.get("identity").and_then(Json::as_str),
            )
        };
        match index.entry(hash) {
            Entry::Vacant(e) => {
                e.insert(identity);
            }
            Entry::Occupied(mut e) => {
                e.insert(None);
            }
        }
    }
    Ok(index)
}

/// 宿主变换 `mat_marks`（读）。
pub fn mat_marks_transform(store: Option<Rc<dyn MarkStore>>) -> HostTransform {
    mat_marks_transform_with_context(store, None)
}

pub(crate) fn mat_marks_transform_with_context(
    store: Option<Rc<dyn MarkStore>>,
    context: Option<Json>,
) -> HostTransform {
    HostTransform {
        name: "mat_marks".into(),
        version: "1".into(),
        taint_out: HostTaint::Trusted,
        reads_external_state: true,
        doc: "transform(\"mat_marks\", mat({premise, mats: [材料哈希…]}))：返回与 mats 等长的 [{hash, found, exit?, p?, source_key?, purpose?}]".into(),
        run: Box::new(move |ins: &[Json]| {
            let [r] = ins else {
                return Err(format!("要一份记录，收到 {} 份", ins.len()));
            };
            let premise = text_field(r, "premise")?;
            let mats = r
                .get("mats")
                .and_then(Json::as_array)
                .ok_or("缺 mats（材料哈希列表）")?;
            let index = if r.get("identity").is_some() { Some(index_mats(mats)?) } else { None };
            let mut out = vec![];
            for m in mats {
                let h = if let Some(h) = m.as_str() {
                    h
                } else {
                    text_field(m, "hash")?
                };
                let material_identity = index.as_ref().and_then(|i| i.get(h).copied().flatten());
                let key = mark_key(premise, r, material_identity, context.as_ref());
                let found = key.and_then(|(q, scope)| {
                    store.as_ref().and_then(|s| s.read(h, &q)).filter(|k| {
                        k.mat == h && k.premise == premise && k.q == q
                            && k.scope == scope && !k.source_key.is_empty()
                    })
                });
                out.push(match found {
                    Some(k) => json!({"hash": h, "found": true, "exit": k.exit, "p": k.p,
                                       "source_key": k.source_key, "purpose": k.first_purpose}),
                    None => json!({"hash": h, "found": false}),
                });
            }
            Ok(Json::Array(out))
        }),
    }
}

/// 宿主变换 `mat_mark`（写）。
pub fn mat_mark_transform(store: Option<Rc<dyn MarkStore>>) -> HostTransform {
    mat_mark_transform_with_context(store, None)
}

pub(crate) fn mat_mark_transform_with_context(
    store: Option<Rc<dyn MarkStore>>,
    context: Option<Json>,
) -> HostTransform {
    HostTransform {
        name: "mat_mark".into(),
        version: "1".into(),
        taint_out: HostTaint::Trusted,
        reads_external_state: true,
        doc: "transform(\"mat_mark\", mat({purpose, premise, marks: [{mat, exit, p?, source_key}…]}))：写标记，返回 {written: n, stored: 装了料库与否}".into(),
        run: Box::new(move |ins: &[Json]| {
            let [r] = ins else {
                return Err(format!("要一份记录，收到 {} 份", ins.len()));
            };
            let purpose = text_field(r, "purpose")?;
            let premise = text_field(r, "premise")?;
            let marks = r
                .get("marks")
                .and_then(Json::as_array)
                .ok_or("缺 marks（标记列表）")?;
            let Some(store) = store.as_ref() else {
                // 宿主没装料库：不写，照实说明（`select.jpp` 据此退化为每层照发）
                return Ok(json!({"written": 0, "stored": false}));
            };
            let index = if r.get("identity").is_some() {
                Some(index_mats(r.get("mats").and_then(Json::as_array).ok_or("缺 mats（材料身份列表）")?)?)
            } else { None };
            let mut n = 0;
            for m in marks {
                let mat = text_field(m, "mat")?;
                let material_identity = index.as_ref().and_then(|i| i.get(mat).copied().flatten());
                let Some((q, scope)) = mark_key(premise, r,
                    material_identity, context.as_ref()) else {
                    continue;
                };
                store.write(Mark {
                    mat: mat.into(),
                    premise: premise.into(),
                    q,
                    exit: text_field(m, "exit")?.into(),
                    p: m.get("p").and_then(Json::as_f64),
                    source_key: text_field(m, "source_key")?.into(),
                    first_purpose: purpose.into(),
                    purpose: purpose.into(),
                    hits: 0,
                    scope,
                })?;
                n += 1;
            }
            Ok(json!({"written": n, "stored": n > 0}))
        }),
    }
}
