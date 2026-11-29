# Does requesting issue text improve triage? / 自动补正文能否提高工单分类正确率

## Preregistration / 预注册

Use all 800 public issues in the frozen hush sample, SHA-256 `d0298ba6ea7b18029f8b470ee71d73da3aff0c6ef0e501cf8fcbf1abebb7ed8c`. Each of four maintainer labels occurs 200 times. Only the scorer reads those labels. Use the same previously generated five-option triage question for all arms, preserve item order, work in batches of 50 and use one judgment backend. A fifth possible answer, unlabelled, counts as a disagreement with the maintainer in this sample.

冻结原来的 800 条公开工单和同一道历史生成的五选一分类题。四个维护者类别各 200 条，标签只交给评分程序。所有组按相同顺序，每批 50 条。判断器给出 unlabelled 时，计入已决定但与维护者不一致。

Run A (title), C (title with body supplied as context), B (title with the default unsure handler allowed to fetch the same body), then D (an explicit additional question decides whether to fetch the body). C is a reference for what happens when the judge has the body. D is an author-declared policy. Reuse identical observations and record the number of fresh requests, actual retrievals, unresolved results, technical failures and estimated cost. The planned total is at most USD 2.85, under the experiment limit of USD 5.

依次运行仅标题、直接给正文、默认未决处理可取正文、作者显式提问是否需要正文四组。各组的正文内容和补入的位置相同。区分读数复用与新发请求，记录实际取料、未决、技术失败及估算费用。计划费用上限 2.85 美元，实验总限额 5 美元。

The sole primary test compares correctness of B against A on paired issues. Report correct out of 800, both discordant counts and the two-sided exact McNemar test. Evidence of improvement requires a positive difference and p < 0.05 with at least 760 valid pairs. Failures remain in the overall denominator and are excluded from the paired test. Report C and D separately. Archive private per-item outputs for audit. The experiment tests this frozen program and issue sample.

唯一主检验是默认自动组相对标题组的配对正确率变化。列出全体 800 条的结果、两方向翻转数和精确 McNemar 双侧检验。有效配对至少 760 条，且差值为正、p < 0.05，才记有统计支持。技术失败留在整体分母中，另从配对检验中剔除。直接给正文与作者策略分别报告。

**Before the live runs / 真机前补记**  
The issue body is both original material and context for its title. B may fetch the same body once for either request. A request for an external reference has no source in this experiment. Count each kind separately.  
工单正文同时是原始材料和标题的语境，默认组请求这两类信息均可读取同一正文一次。要求外部参照时无对应来源。三种请求分别计数。

The input file is `bench/dataset.json` from hush commit `f0c9b96395d01dcc261ae7a866e0346aaeb844ad`. 下载后可用上面的 SHA-256 核对数据版本。[Frozen dataset / 固定版本工单](https://github.com/emreozyoruk/hush/blob/f0c9b96395d01dcc261ae7a866e0346aaeb844ad/bench/dataset.json)

From the repository root, use a J++ executable built with the `live` feature and configured JEV access. Run with `--prepare-only` to pin inputs without sending judgments. 从仓库根目录执行，使用启用了 `live` 的 J++ 和可用的 JEV 凭据。加 `--prepare-only` 可先生成输入并核对数据指纹。结果和账本写入指定的本地目录。

```sh
python3 examples/issue-evidence/evidence_run.py \
  --dataset /path/to/bench/dataset.json \
  --jpp /path/to/jpp \
  --profile rust/profiles/jev-1.13.0.json \
  --out /path/to/private-run
```
