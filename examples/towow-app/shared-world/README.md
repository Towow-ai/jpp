# 撮合事件与世界常驻程序

这组程序用现有的 `app/net.jpx`、`jx` 引擎及 `host` 的索引和图算法运行一个五人合成场景。引擎的实际单元发布和补料请求进入 Rust J++ 的 `matching.jpp`；该程序先发布进展，`world.jpp` 通过 `peek("matching")` 消费进展，产出世界对象、动作和帧。Python 宿主负责提供输入、端口、记录与转发；没有另写一份用于画面的业务结果。

人物材料、判断和生成均是可复现的固定夹具，**不是五位真人或线上模型实测**。其中 `world.real=true` 只表示由宿主主动提供披露答复，防止示例端侧自动代答；六条补充披露也是本场景明确给出的合成输入。J++x 沿用默认画像计算模拟成本，`engine_stats.cost_usd` 不是实际支出；本场景不连接付费服务，实际支出为零。五人场景关闭 J++x 的级联预算（`no_cascade`），不证明大规模网络的时延、真实效果或线上多人可用。

## 运行

依赖通爻网的 `pyproject.toml`，包括 `numpy`、`networkx` 和 `hnswlib`；测试另需 `pytest`。运行时使用当前 Rust J++ `jpp resident`，判断器是离线固定端口，不需要网络凭据。在 `examples/towow-app` 目录：

```sh
JPP_BIN=/path/to/jpp .venv/bin/python shared-world/run.py --out /path/to/new-run --step-delay 1.5
JPP_BIN=/path/to/jpp .venv/bin/python -m pytest -q shared-world/test_shared_world.py -p no:cacheprovider
```

`--jpp /path/to/jpp` 可覆盖 `JPP_BIN`。`--out` 必须没有本程序此前生成的文件，防止覆盖失败或历史运行；可以与浏览器验收的日志共用一个目录。默认 `--step-delay 0`，调大只为了观察逐帧传输，不改变判断或事件。每帧产生后立即追加 `live-frames.jsonl` 并 flush；结束后 `frames.json` 保存同一组帧。

## 数据与验收

| 文件 | 内容 |
|---|---|
| `inputs.jsonl` | 实际送入宿主的接入、补料、更新、退出；接入及更新含完整材料，补料含类别与片段。 |
| `engine-events.jsonl` | J++x 引擎总线的原始事件，附本次运行内稳定 `jx-N` 与触发的宿主事件 ID。 |
| `resident-inputs.jsonl` / `resident-events.jsonl` | 实际交给 Rust `jpp resident` 的输入，以及每次尝试、进展、发布、版本和是否接受。 |
| `resident-ledger.jsonl` | Rust 常驻程序账本；旧尝试在进展时被新输入替换并拒绝的记录在此保留。 |
| `live-frames.jsonl` / `frames.json` | 同一组世界帧，前者为流，后者是离线完整集合。 |
| `verification.json` | 每个检查点从落盘输入独立折叠仍有效材料与披露，重启网络与两个常驻程序，比较网络结果和活动世界对象；另核动作、方案与物体的事件出处。 |
| `metadata.json` | 二进制和程序内容 SHA-256、运行时统计、重算调用数、墙钟时间及模拟成本说明。 |

每帧包含宿主 `event_id`、递增逻辑 `time`、世界常驻发布 `version`、完整的 `members`、`proposals`、`objects` 与本帧新增的 `actions`。`trace.engine_event_ids` 指向原始引擎事件；方案和动作各有 `source_event_id`。方案 `version` 是对应引擎事件在本次流中的单调序号，`cell_version` 是对应单元自己的原始版本，前者解决同一构型在 `config` 与 `plan` 两个单元之间切换时版本不可比较的问题。坐标 `{place_id,label,x,z}` 是合成场景中的场所位置，不是地理坐标。

状态：`needs_info` 是真实发出的待回复请求；`matching` 是已发布构型但当前没有方案；`draft` 是方案生成了但参与者尚未全部披露；`ready` 是网络生成的非草案方案，**不代表现实中的施工或合作已经执行**；`blocked` 是条件变化导致构型撤回；`withdrawn` 是成员退出导致构型撤回。两类撤回对象保留历史记录，活动对象的独立全量重算不依赖这些历史记录。动作 `plan_drafted` 与 `plan_ready` 分别来自原始 `plan.draft=true/false`；补料动作来自真实的 `reply` 发布。

检查点涵盖请求补料、第三人加入、六条披露后形成三人非草案方案、配送条件变化、成员退出。独立的菜园与餐厅草案须全程存在且记录完全不变。最后一次输入在旧尝试的 `progress` 点送入退出后的真实网络快照，要求旧匹配尝试被拒、拒绝后不再接受旧发布，且最终世界没有重新显示已撤方案。仅在每个检查点稳定后的有效状态上比较；过程动作与撤回历史依靠事件出处另核。

For the recorded five-frame scenario, offline build and live browser instructions, see [Matching and the 3D world](../../../docs/experiments/matching-world.md).
