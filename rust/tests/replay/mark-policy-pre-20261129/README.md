# 料库标记修复前的账本重放

`modules-fill` 与 `purpose-run` 是本步之前金样中的原始账本和语义投影，来自提交 `d6153cae0`。历史源码以已有 `../derive-pre-20261129/src` 为底，并在临时目录覆盖 `overrides/` 下的五个文件；覆盖后的选料库及 derive 文件与该提交一致。文件按原始来源保存，不改写历史记录。

`derive_historical_replay::mark_policy_previous_goldens_replay_with_original_source` 使用新二进制、旧源码、旧账本，检查两个案例均不新增模型调用且值与旧投影一致；不用网络或真实模型。新金样与本快照分别验证新实现和历史可重放性。
