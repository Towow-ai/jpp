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

## Results / 实测

All four arms returned 800 rows, with zero technical failures. “Correct” means agreement with the maintainer label. Coverage is the fraction of issues with a decision.

| Arm / 取料方式 | Bodies used / 读取正文 | Correct / 对 | Wrong / 错 | Unresolved / 未决 | Correct out of 800 | Coverage / 作答率 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A · Title / 仅标题 | 0 | 500 | 272 | 28 | 62.50% | 96.50% |
| B · Default recovery / 默认未决时取料 | 21 | 513 | 279 | 8 | 64.125% | 99.00% |
| C · Always read body / 总是给正文 | 800 | 566 | 205 | 29 | 70.75% | 96.375% |
| D · Authored diagnostic / 作者显式询问 | 566 | 543 | 207 | 50 | 67.875% | 93.75% |

The primary B–A comparison gained 13 correct answers and lost zero, among 800 valid pairs (two-sided exact McNemar p = 0.00024414). Every changed outcome began as an abstention. Of the 21 bodies retrieved, 13 led to a correct decision, seven to an incorrect decision and one remained unresolved. The other seven initial abstentions never fetched evidence. Correctness among answered issues was 500/772 (64.77%) for A and 513/792 (64.77%) for B.

默认取料让全体工单的答对率提高 1.625 个百分点。原来已经答错的 272 条一条也没纠正，改善来自未决工单转为作答。直接给正文和作者策略只作描述。直接给正文相对仅标题让 95 条从不正确变为正确，同时让 29 条从正确变为不正确。作者策略另有 23 条未能决定是否取正文。

Of the 272 issues for which the title produced an incorrect answer, 78 became correct when the body was always supplied. Conversely, of the 500 correct title answers, adding the body made 17 wrong and 12 unresolved. 在标题已经给出错误答案的 272 条中，直接给正文纠正了 78 条；在标题原本答对的 500 条中，给正文后有 17 条答错、12 条转为未决。这组事后逐条计数说明，只在未决时取料，会漏掉一批有机会靠正文纠正的答案。

The CLI recorded 800, 0, 802 and 911 fresh calls for A, B, C and D respectively. B reused observations already paid for in A and C. D included runtime diagnostic calls. Total estimated cost was USD 0.17215 from the profile and recorded tokens. We preserved all issue text, including 194 bodies in C exceeding the profile's tested 1,800-token context range. The sample has equal counts across four maintainer labels drawn from 14 repositories. Costs and accuracy from these cached runs need that context.

正文没有截短。直接给正文组中，194 条超过画像已验证的 1,800 token 语境长度。默认组这次新增付费调用为零，因为标题和正文读数已由另外两组取得。总费用是按画像单价和运行时记录估算的金额。四组各取一批 50 条用账本离线重放，完整返回值一致，新增调用均为零。[匿名逐条结果 / Anonymous per-issue outcomes](issue-evidence-scores.csv)
