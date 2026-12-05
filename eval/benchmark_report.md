# EPRJ3-ECO-Pilot 多模型与基准回归评测报告

- **生成时间**：2026-12-05 21:06:34
- **基准用例数**：5 项工业级工程回归（Case 0 BREATH-555 排雷自愈 / Case 1 官方 RA6E2 降本 / Case 2 官方 eprj3-example 越界回滚 / Case 3 官方 KiCad 迁移审计 / Case 4 294 器件 4 层板审计）
- **评测原则**：严禁伪造未配置凭据厂商分数；仅实测本机可用引擎。

| 引擎 ID | 厂商 / 类型 | 模型 | 状态 | 通过用例 | 平均耗时 | Token (In/Out) | 反思次数 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `deterministic` | 确定性硬件规则 + LCSC 实库基线 | `rule-engine-v1` | EVALUATED | 5/5 | 22200 ms | - | 0 | 全用例实测完成 |
| `deepseek` | DeepSeek (深度求索) | `deepseek-chat` | EVALUATED | 5/5 | 40545 ms | 88197/16892 | 0 | 全用例实测完成 |
| `openai` | OpenAI | `codex/gpt-6.2-sol` | EVALUATED | 5/5 | 122114 ms | 148948/9077 | 1 | 全用例实测完成 |

## 已实测引擎分用例明细

### `deterministic` (确定性硬件规则 + LCSC 实库基线)

| 用例 ID | 预期状态 | 实测状态 | 健康分变化 | SMT 净省 | 回滚验证 | 锁定器件数 | 耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `case0-tapeout-rescue-autoheal` | `PASSED` | `PASSED` | 27 -> 100 | ¥80 | - | 40 | 8680 ms |
| `case1-ra6e2-mcu-devboard` | `PASSED` | `PASSED` | 87 -> 100 | ¥80 | - | 35 | 39948 ms |
| `case2-official-eprj3-rollback` | `ROLLED_BACK` | `ROLLED_BACK` | 100 -> 100 | - | SHA-256 一致 | 11 | 24869 ms |
| `case3-kicad-migrated-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 4 | 22078 ms |
| `case4-4layer-294part-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 300 | 15428 ms |

### `deepseek` (DeepSeek (深度求索))

| 用例 ID | 预期状态 | 实测状态 | 健康分变化 | SMT 净省 | 回滚验证 | 锁定器件数 | 耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `case0-tapeout-rescue-autoheal` | `PASSED` | `PASSED` | 27 -> 100 | ¥80 | - | 40 | 33799 ms |
| `case1-ra6e2-mcu-devboard` | `PASSED` | `PASSED` | 87 -> 100 | ¥80 | - | 35 | 60560 ms |
| `case2-official-eprj3-rollback` | `ROLLED_BACK` | `ROLLED_BACK` | 100 -> 100 | - | SHA-256 一致 | 11 | 39703 ms |
| `case3-kicad-migrated-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 4 | 36361 ms |
| `case4-4layer-294part-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 300 | 32304 ms |

### `openai` (OpenAI)

| 用例 ID | 预期状态 | 实测状态 | 健康分变化 | SMT 净省 | 回滚验证 | 锁定器件数 | 耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `case0-tapeout-rescue-autoheal` | `PASSED` | `PASSED` | 27 -> 100 | ¥80 | - | 40 | 162508 ms |
| `case1-ra6e2-mcu-devboard` | `PASSED` | `PASSED` | 87 -> 100 | ¥80 | - | 35 | 163743 ms |
| `case2-official-eprj3-rollback` | `ROLLED_BACK` | `ROLLED_BACK` | 100 -> 100 | - | SHA-256 一致 | 11 | 74078 ms |
| `case3-kicad-migrated-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 4 | 90695 ms |
| `case4-4layer-294part-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 300 | 119550 ms |
