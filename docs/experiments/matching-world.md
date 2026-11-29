# One event for matching and the 3D world / 撮合与三维世界共享事件

## Preregistration / 预注册

Drive an offline collaboration with controlled participants and fixed judgments through the matching application or its normal host event entry. Give the source event a stable ID. A resident matching program publishes an intermediate or final result and a resident world program reads it. The viewer renders the derived world actions, retaining the originating event. Use the same semantics for new input and offline playback.

Cover a third participant joining, missing evidence, evidence arriving, a condition changing and withdrawal. On withdrawal the world action should stop, an older revision must not revive it, and unrelated collaborations should retain their state. At steady checkpoints compare against a fresh calculation from the active inputs. Save inputs, trace and runnable checks. Verify actual WebGL rendering in a browser.

通过本地受控参与者和固定判断检查撮合系统的正常事件入口。撮合常驻程序对外提供当前结果，世界常驻程序读取该结果。通过相同的源事件 ID，可从三维物体及动作追溯到撮合变化。

检验第三人加入、待补材料、补料成案、条件变化和撤回。用检查点当时的有效输入从头计算，对照增量结果。撤回后，过时结果不能恢复画面里的动作，无关合作仍应保持原状。结果需附真实事件轨迹与浏览器渲染验证，并说明实际接入范围。

## Observations / 实际观察

The existing J++x network in `app/net.jpx` processed 13 host inputs. It emitted 794 engine records. At five checkpoints, the Rust resident `matching` published its current result and `world` read the intermediate publication. Each action in the world points to the specific underlying engine record. The browser receives the resulting frame and uses its objects and actions for the scene.

| Source event | Change / 变化 | Result in both views / 撮合与世界中的结果 |
| --- | --- | --- |
| `host-0004` | The organizer and designer need a time agreement / 发起人与设计师待补时间 | Two requests remain open / 双方的补料请求在场 |
| `host-0005` | The delivery coordinator joins / 配送协调人加入 | A design–delivery draft appears / 设计与配送之间形成草案 |
| `host-0011` | The participants supply the requested information / 成员补齐信息 | The three-member collaboration is ready / 三人合作成案 |
| `host-0012` | The coordinator loses delivery capacity / 配送条件改变 | The three-member plan is blocked, the organizer–designer plan stays ready / 三人方案受阻，发起人与设计师的方案仍有效 |
| `host-0013` | The organizer leaves / 发起人退出 | The remaining organizer–designer plan is withdrawn / 剩余的两人方案撤回 |

At all five checkpoints a clean engine rebuilt the active matching state from the recorded inputs. Its members, active proposals, world object positions and statuses agreed with the incremental run. Individual actions and withdrawal markers were checked against their source records. The separate garden–restaurant draft stayed unchanged. At the last checkpoint a newer input interrupted an old resident attempt. Its late final result was rejected. A draft plan and a ready plan produce distinct world actions.

在五个检查点，使用截至当时的输入另起引擎全量重算，核对有效成员、合作方案以及世界物体的位置和状态。撤回和瞬时动作另对来源事件。菜园与餐厅的无关草案全程一致；成员退出后，旧尝试的迟到结果被拒绝。参与者、坐标、判断和生成器是本地受控输入；网络、两个 Rust 常驻程序和浏览器均实际执行。撮合端使用固定端口做了 55 次批量判断、422 道题，外部模型调用为零。

Host checkpoint IDs are repeatable across runs. Individual `jx-N` publication IDs are local to a run. Fresh runs can order independent publications differently, including removals; compare states by member, object and plan, and resolve each source ID against its own trace. 独立重跑时，同一步中的并行发布顺序可能变化。查看某个动作的来源应使用同一次运行的账本。回放保存的轨迹会保留原序。

For the live UI check, Chromium connected to an empty stream before the producer started. The browser displayed all five event IDs and world versions (2, 5, 8, 11, 16) while the process was running. WebGL2 rendered and the page raised zero errors. The producer used a 0.4-second presentation delay between checkpoints for this check. 实时验收使用同一个网页，切入实时模式后等待第一条事件。检查脚本逐帧比对 DOM 中选中事件的 ID、版本与生产端输出，并核对页面错误。

## Run locally / 本地运行

From `examples/towow-app`, install the web dependencies once and build the offline viewer from the recorded frames. 在通爻网示例目录下执行，双击输出 HTML 可回放记录，无需启动服务。

```sh
npm --prefix web ci
node shared-world/viewer/build.mjs shared-world/sample/frames.json /tmp/jpp-world.html
```

To follow a new run, start the loopback server against a fresh output directory, open the printed URL, then start the producer from a second terminal. Use Python with the matching application's dependencies installed. 实时模式先打开浏览器，再在另一终端启动撮合。显示间隔由 `--step-delay` 控制。

```sh
python3 shared-world/serve.py --html /tmp/jpp-world.html --frames /tmp/jpp-world-run/live-frames.jsonl
```

```sh
python3 shared-world/run.py --jpp /path/to/jpp --out /tmp/jpp-world-run --step-delay 1.5
```
