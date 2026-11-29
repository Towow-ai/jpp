# Reusing material marks after a policy change / 料库复用与门槛变化

## Preregistration / 预注册

The earlier CLI reproduction is known. With a fixed reading of 0.75 the first run accepted an item at a high threshold of 0.60. A fresh store returned unsure at 0.90. Reusing the first store incorrectly accepted the same item at 0.90. The test will return pending exits to the caller and compare both runs using the same material, question and fixed observation.

先前已观察到旧版结果。固定读数 0.75，在通过门槛 0.60 下被接受。门槛改为 0.90 时，空料库给出未决，旧料库仍给出通过。回归验收使用同一材料、同一道题和同一固定读数，把未决随返回值交给调用方。

We predict that a mark from the earlier policy will no longer bypass the current cut. Identical judgment and cut semantics should still permit reuse across purposes. A change in model, question meaning, calibration identity or decision policy must not silently reuse the earlier decision. Legacy marks with insufficient identity should be treated as a miss. When a trustworthy original reading is unavailable, a fresh judgment is acceptable. Historical ledger replay should continue to reproduce the original decision.

修复应让修改策略后的料库结果与空库重算一致。判断与切分语义相同，应保留跨目的复用。判断器、题义、校准身份或策略变化时，都要按新条件决定出口。旧标记缺少必要身份时可以重新判断。历史账本重放仍按当时的条件还原原结果。
