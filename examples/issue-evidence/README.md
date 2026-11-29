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
