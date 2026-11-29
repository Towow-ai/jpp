# Historical derivation replay / 历史出题重放

These four synthetic ledgers, their programs, projections and original source libraries are copied unchanged from public commit `469581d9`, before the 2026-11-29 derivation changes. They are retained for compatibility testing; they are not live model results.

这四份合成账本、对应程序、语义投影与录制时的原始库，原样取自 2026-11-29 改动之前的公开提交 `469581d9`，用于验证历史重放，不是真机模型结果。

```sh
jpp run tests/replay/derive-pre-20261129/src/examples/purpose-run.jpp --purpose "在这些供应商里找出最可能按期交付我们这份订单的，排好先后，并说出每家最大的风险。" --replay tests/replay/derive-pre-20261129/ledger.jsonl
```

`cargo test -p jpp --test derive_historical_replay` checks all four ledgers using their original libraries, with no new calls and matching recorded values. / 该测试使用原库重放四份账本，检查零新增调用且返回值与原值一致。
