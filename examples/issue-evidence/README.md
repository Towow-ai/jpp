# Issue classification / 工单分类

This command classifies GitHub issues using J++ and a live JEV backend. The input is UTF-8 JSON: an `issues` list with a unique string `id`, a nonempty `title`, and an optional `body` string. A missing, null, empty or whitespace-only body has no available body source. Other fields are not sent to the judge.

命令用 J++ 和真实 JEV 判断器给 GitHub 工单分类。输入为 UTF-8 JSON：`issues` 数组中的每条工单需要唯一的字符串 `id` 和非空 `title`，`body` 为可选字符串。正文缺失、为 null、空串或只有空白时，视为没有可取正文；其他字段不会发送给判断器。

```json
{
  "issues": [
    {"id": "123", "title": "Installation fails", "body": "The command exits with an error."},
    {"id": "124", "title": "How do I configure the client?"}
  ]
}
```

Build a native `jpp` with `--features live` and configure its `~/.typesafe-key` as described in the [J++ guide](../../rust/GUIDE.md). From the repository root, run:

构建启用 `--features live` 的原生 `jpp`，并按 [J++ 指南](../../rust/GUIDE.md)配置 `~/.typesafe-key`。在仓库根目录运行：

```sh
python3 examples/issue-evidence/classify.py --input issues.json --out /path/to/new-run --jpp /path/to/live-jpp
python3 examples/issue-evidence/classify.py --input issues.json --out /path/to/bug-run --jpp /path/to/live-jpp --queue bug-priority
```

Each `--out` must name a new directory. `--jpp` may be omitted if the live-enabled native command is already on `PATH`. The command defaults to the repository's JEV 1.13.0 profile; `--profile` accepts another profile file. It runs batches of up to 50; each stage's J++ program declares a USD 0.04 budget, and actual provider charges can differ from the profile-based estimate.

每次的 `--out` 都要指定尚不存在的目录。启用 live 的原生 `jpp` 已在 `PATH` 中时可以省略 `--jpp`。默认使用仓库内的 JEV 1.13.0 画像，也可用 `--profile` 指定其他画像文件。每批最多 50 条，每个阶段的 J++ 程序声明 0.04 美元预算；供应商实收金额可能与按画像计算的估算不同。

The default `general` queue first runs the existing classification and its default handling of unresolved answers. If the result is decided and the body has not already been retrieved, a separate question decides whether to review it. A `yes` with an available body triggers reclassification using that same issue's body; `no` or an unresolved review leaves the original answer. If a body is unavailable, the title result remains. The `bug-priority` queue runs the original classification and its existing unresolved-answer handling without the additional review. It can still fetch a body through that original handling.

默认 `general` 队列先运行原有分类和未决处理。分类已决、原流程未取过正文时，再判断是否需要回看。回答 `yes` 且正文可用时，用该工单的正文重新分类；回答 `no` 或回看判断未决时沿用原结果。正文不可用时保留标题分类。`bug-priority` 队列只运行原分类及其未决处理，不增加回看；原未决处理仍可能取正文。

`result.json` lists the final and baseline categories, the review decision, `body_available`, `body_used`, `rejudged`, unresolved causes and aggregate usage. `unlabelled` is a classification result, not an action on GitHub. A result may remain unresolved (`category: null`). The review can say `yes` when no body is available; in that case `rejudged` and `body_used` remain false. The output also records `unverified_attempts` and `usd_is_complete`: a completed classification can have an attempt without a judgment receipt, making the reported usage-based estimate incomplete.

`result.json` 逐条列出最终分类、原分类、回看决定、`body_available`（正文是否可用）、`body_used`（本次判断是否用过正文）、`rejudged`（是否执行回看重判）、未决原因及汇总用量。`unlabelled` 是分类结果，不是对 GitHub 的操作。未决时 `category` 为 null。没有正文时回看判断仍可能为 `yes`，此时 `rejudged` 和 `body_used` 仍为 false。用量中的 `unverified_attempts` 和 `usd_is_complete` 标明有没有缺少判断回执的调用尝试；即使分类完整，这种情况下按已记录用量计算的费用估算也可能不完整。

The output directory contains a manifest of the input, executable, profile and source hashes, plus the input, report, ledger and log for each stage. These files may contain issue text. A technical failure stops the command and leaves the partial records in place; inspect the records and possible charges before starting a new run. The existing [experiment reproduction command](../../docs/experiments/issue-evidence.md) remains separate.

输出目录包含输入、执行程序、画像与源码的摘要，以及各阶段输入、报告、账本和日志，这些文件可能包含工单文本。技术失败会停止运行并保留已产生的记录；重新运行前先核对记录和可能产生的费用。原有[实验复现命令](../../docs/experiments/issue-evidence.md)继续保留。

## GitHub listener / GitHub 工单监听

`listen.py` polls the public `Towow-ai/jpp` Issues API anonymously, saves the first issue snapshot and invokes the classification command. It includes open and closed issues, excludes pull requests and only considers issues created on or after the configured UTC enablement time. The first observed `bug` label selects `bug-priority`; all others select `general`. Later edits, label changes, closing and reopening do not change the saved snapshot or trigger another classification.

`listen.py` 匿名轮询公开的 `Towow-ai/jpp` Issues API，保存首次取得的工单快照，再调用分类命令。它读取打开和关闭的工单，排除 pull request，只处理创建时间不早于配置的 UTC 启用时间的工单。首次取得时带 `bug` 标签的进入 `bug-priority`，其余进入 `general`。此后编辑、增删标签、关闭或重新打开均不改变快照，也不重复分类。

The scanner persists page progress and resumes after a network failure or restart. It scans updates since the start of the last completed scan, with a one-second overlap, and repeats a full scan from enablement every 24 hours. Each scan follows GitHub pagination; a failed scan is retried by the next timer invocation. An issue deleted or transferred before it is observed may no longer be available through this API. The first snapshot is the first one observed by the listener; it may differ from the issue at creation if a change occurred before the poll.

监听器保存分页进度，网络故障或重启后从中断页继续。日常按上次完整扫描的开始时间查询更新，并向前重叠一秒；每 24 小时从启用时间重新扫描。每次按 GitHub 分页读取；扫描失败后由下一次定时运行继续。工单在监听器看到之前被删除或转移，可能无法再通过此 API 找回。首次快照是监听器第一次读到的内容，如果创建后、轮询前发生了修改，它可能与创建时不同。

Each attempt is recorded before starting the classifier. Completed, failed and interrupted attempts are retained; failed or interrupted model calls are not automatically repeated because they may have incurred charges. The command defaults to processing at most one queued issue per invocation; `--max-per-cycle N` changes that limit and `0` only retrieves snapshots. The supplied service explicitly sets the limit to 10. GitHub rate-limit responses pause further requests until the indicated retry time, while already saved issues can still be processed. A file lock prevents two listener processes from using the same state at once. The state directory must be accessible only to its owner and its files may include issue text, reports and ledgers. Records are retained until explicitly removed by the operator; monitor the directory against a 1 GiB operational budget and investigate before it is exceeded.

监听器在启动分类前登记每次尝试，保留已完成、失败和中断的记录。失败或中断的模型调用可能已经产生费用，因此不会自动重发。命令每次运行默认最多处理一条排队工单；`--max-per-cycle N` 可调整上限，`0` 只抓取快照。随附的服务明确设为每次最多处理 10 条。GitHub 返回限速响应时，监听器按指定的重试时间暂缓请求，期间仍可处理已保存的工单。文件锁阻止两个监听进程同时使用同一状态目录。状态目录必须仅允许其属主访问，内部文件可能包含工单文本、报告和账本。记录保留到操作人明确处理为止；请按 1 GiB 的运行预算监控目录，超出前检查原因。

For Linux, the supplied [service](systemd/jpp-issue-listener.service) and [timer](systemd/jpp-issue-listener.timer) use `/opt/jpp-issue-listener/current` for the code, `/opt/jpp-issue-listener/bin/jpp` for the live binary and `/var/lib/jpp-issue-listener` for state. Set `JPP_LISTEN_SINCE=YYYY-MM-DDTHH:MM:SSZ` in `/etc/jpp-issue-listener/listener.env` **before starting the timer**. The value is inclusive at one-second resolution, is persisted at first startup, and must not be changed on later starts. The service loads the JEV credential from `/etc/jpp-issue-listener/jev-key`; override the `LoadCredential` source if the host uses a different path.

Linux 的 [service](systemd/jpp-issue-listener.service) 和 [timer](systemd/jpp-issue-listener.timer) 使用 `/opt/jpp-issue-listener/current` 存放代码、`/opt/jpp-issue-listener/bin/jpp` 存放 live 版本二进制、`/var/lib/jpp-issue-listener` 存放状态。**启动 timer 前**，在 `/etc/jpp-issue-listener/listener.env` 设置 `JPP_LISTEN_SINCE=YYYY-MM-DDTHH:MM:SSZ`。该时间按秒包含边界，首次启动时写入状态，此后不能更改。服务默认从 `/etc/jpp-issue-listener/jev-key` 读取 JEV 凭据；宿主使用其他位置时，覆盖 `LoadCredential` 的来源路径。

Inspect the state and a first snapshot on the host; replace `123` with the issue number:

在宿主上查看状态和首次快照；将 `123` 替换为工单号：

```sh
sudo /usr/bin/python3 /opt/jpp-issue-listener/current/examples/issue-evidence/listen.py --state /var/lib/jpp-issue-listener --status
sudo /usr/bin/python3 /opt/jpp-issue-listener/current/examples/issue-evidence/listen.py --state /var/lib/jpp-issue-listener --show 123
sudo journalctl -u jpp-issue-listener.service
```

`--status` includes each attempt's result directory and listener log. For an interrupted attempt, first check that no earlier classifier process is still running; inspect its saved logs, ledger and possible provider charges. Only then can the operator queue a fresh attempt with `--retry 123`. The next timer invocation processes it, preserving the earlier attempt. Use `--once --since <UTC time> --jpp <live binary>` for a standalone first run; subsequent runs can omit `--since` or repeat the same value.

`--status` 列出每次尝试的结果目录和监听日志。对于中断的尝试，先确认先前的分类进程已停止，检查保存的日志、账本和可能产生的供应商费用；确认后可用 `--retry 123` 将其重新排队。下一次定时运行会处理新尝试，旧记录继续保留。独立运行时首次使用 `--once --since <UTC 时间> --jpp <live 二进制路径>`；后续可省略 `--since`，也可重复传入相同值。

```sh
sudo /usr/bin/python3 /opt/jpp-issue-listener/current/examples/issue-evidence/listen.py --state /var/lib/jpp-issue-listener --retry 123
```
