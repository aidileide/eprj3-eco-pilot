# EPRJ3-ECO-Pilot 多模型与基准回归评测报告

- **生成时间**：2026-12-06 00:12:53
- **基准用例数**：6 项工业级工程回归（Case 0 排雷自愈 / Case 1 官方 RA6E2 降本 / Case 2 官方 eprj3-example 越界回滚 / Case 3 KiCad 迁移审计 / Case 4 294 器件 4 层板审计 / Case 5 跨网表公式计算开放语义改版）
- **评测原则**：严禁伪造未配置凭据厂商分数；仅实测本机可用引擎。纯规则引擎在开放语义计算改版（Case 5）如实记录能力边界 `RULE_LIMIT`。

| 引擎 ID | 厂商 / 类型 | 模型 | 状态 | 通过用例 | 平均耗时 | Token (In/Out) | 工具调用 | 反思次数 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `deterministic` | 确定性硬件规则 + LCSC 实库基线 | `rule-engine-v1` | EVALUATED | 5/6 | 21246 ms | - | - | 0 | 固定规则 5/5 通过；Case 5 跨网表公式计算超出纯规则边界 |
| `openai` | OpenAI | `codex/gpt-6.2-sol` | EVALUATED | 6/6 | 171136 ms | 260249/15369 | 18 | 0 | 全用例实测完成 |
| `anthropic-compat` | Anthropic (OpenAI 兼容网关) | `claude-sonnet-4-5` | EVALUATED | 6/6 | 132978 ms | 335667/89586 | 10 | 0 | 全用例实测完成 |
| `gemini` | Google Gemini | `gemini-2.5-flash` | SKIPPED | - | - | - | - | - | 未设置环境变量 GEMINI_API_KEY |
| `deepseek` | DeepSeek (深度求索) | `deepseek-chat` | EVALUATED | 6/6 | 39916 ms | 132663/25742 | 15 | 0 | 全用例实测完成 |
| `qwen` | 阿里云百炼 (Qwen) | `qwen-plus` | SKIPPED | - | - | - | - | - | 未设置环境变量 DASHSCOPE_API_KEY |
| `glm` | 智谱 AI (GLM) | `glm-4-plus` | SKIPPED | - | - | - | - | - | 未设置环境变量 ZHIPUAI_API_KEY |
| `kimi` | 月之暗面 (Kimi / Moonshot) | `moonshot-v1-8k` | SKIPPED | - | - | - | - | - | 未设置环境变量 MOONSHOT_API_KEY |
| `doubao` | 字节火山引擎 (Doubao) | `doubao-pro-32k` | SKIPPED | - | - | - | - | - | 未设置环境变量 ARK_API_KEY |
| `minimax` | MiniMax | `MiniMax-Text-01` | SKIPPED | - | - | - | - | - | 未设置环境变量 MINIMAX_API_KEY |
| `spark` | 讯飞星火 (Spark) | `generalv3.5` | SKIPPED | - | - | - | - | - | 未设置环境变量 SPARK_API_KEY |
| `siliconflow` | 硅基流动 (SiliconFlow) | `Qwen/Qwen2.5-72B-Instruct` | SKIPPED | - | - | - | - | - | 未设置环境变量 SILICONFLOW_API_KEY |
| `grok` | xAI Grok | `grok-4.7` | EVALUATED | 6/6 | 297035 ms | 101121/20634 | 17 | 0 | 全用例实测完成 |
| `ollama` | 本地 Ollama | `qwen2.5-coder:14b` | SKIPPED | - | - | - | - | - | 本地端点 http://127.0.0.1:11434/v1 未启动 |

## 已实测引擎分用例明细

### `deterministic` (确定性硬件规则 + LCSC 实库基线)

| 用例 ID | 预期状态 | 实测状态 | 健康分变化 | SMT 净省 | 回滚验证 | 锁定器件数 | 工具调用 | 反思 | 耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `case0-tapeout-rescue-autoheal` | `PASSED` | `PASSED` | 27 -> 100 | ¥80 | - | 40 | - | 0 | 13365 ms |
| `case1-ra6e2-mcu-devboard` | `PASSED` | `PASSED` | 87 -> 100 | ¥80 | - | 35 | - | 0 | 39948 ms |
| `case2-official-eprj3-rollback` | `ROLLED_BACK` | `ROLLED_BACK` | 100 -> 100 | - | SHA-256 一致 | 11 | - | 0 | 24869 ms |
| `case3-kicad-migrated-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 4 | - | 0 | 22078 ms |
| `case4-4layer-294part-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 300 | - | 0 | 15428 ms |
| `case5-agent-semantic-eco` | `PASSED` | `RULE_LIMIT` | 100 -> 100 | - | - | 40 | - | 0 | 11788 ms |

### `openai` (OpenAI)

| 用例 ID | 预期状态 | 实测状态 | 健康分变化 | SMT 净省 | 回滚验证 | 锁定器件数 | 工具调用 | 反思 | 耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `case0-tapeout-rescue-autoheal` | `PASSED` | `PASSED` | 27 -> 100 | ¥80 | - | 40 | 12 | 0 | 277475 ms |
| `case1-ra6e2-mcu-devboard` | `PASSED` | `PASSED` | 87 -> 100 | ¥80 | - | 35 | 0 | 0 | 163743 ms |
| `case2-official-eprj3-rollback` | `ROLLED_BACK` | `ROLLED_BACK` | 100 -> 100 | - | SHA-256 一致 | 11 | 0 | 0 | 74078 ms |
| `case3-kicad-migrated-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 4 | 0 | 0 | 90695 ms |
| `case4-4layer-294part-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 300 | 0 | 0 | 119550 ms |
| `case5-agent-semantic-eco` | `PASSED` | `PASSED` | 100 -> 100 | - | - | 40 | 6 | 0 | 301279 ms |

### `anthropic-compat` (Anthropic (OpenAI 兼容网关))

| 用例 ID | 预期状态 | 实测状态 | 健康分变化 | SMT 净省 | 回滚验证 | 锁定器件数 | 工具调用 | 反思 | 耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `case0-tapeout-rescue-autoheal` | `PASSED` | `PASSED` | 27 -> 100 | ¥80 | - | 40 | 4 | 0 | 188964 ms |
| `case1-ra6e2-mcu-devboard` | `PASSED` | `PASSED` | 87 -> 100 | ¥80 | - | 35 | 0 | 0 | 139267 ms |
| `case2-official-eprj3-rollback` | `ROLLED_BACK` | `ROLLED_BACK` | 100 -> 100 | - | SHA-256 一致 | 11 | 0 | 0 | 82927 ms |
| `case3-kicad-migrated-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 4 | 0 | 0 | 85807 ms |
| `case4-4layer-294part-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 300 | 0 | 0 | 102798 ms |
| `case5-agent-semantic-eco` | `PASSED` | `PASSED` | 100 -> 100 | - | - | 40 | 6 | 0 | 198108 ms |

### `deepseek` (DeepSeek (深度求索))

| 用例 ID | 预期状态 | 实测状态 | 健康分变化 | SMT 净省 | 回滚验证 | 锁定器件数 | 工具调用 | 反思 | 耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `case0-tapeout-rescue-autoheal` | `PASSED` | `PASSED` | 27 -> 100 | ¥80 | - | 40 | 8 | 0 | 37194 ms |
| `case1-ra6e2-mcu-devboard` | `PASSED` | `PASSED` | 87 -> 100 | ¥80 | - | 35 | 0 | 0 | 60560 ms |
| `case2-official-eprj3-rollback` | `ROLLED_BACK` | `ROLLED_BACK` | 100 -> 100 | - | SHA-256 一致 | 11 | 0 | 0 | 39703 ms |
| `case3-kicad-migrated-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 4 | 0 | 0 | 36361 ms |
| `case4-4layer-294part-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 300 | 0 | 0 | 32304 ms |
| `case5-agent-semantic-eco` | `PASSED` | `PASSED` | 100 -> 100 | - | - | 40 | 7 | 0 | 33377 ms |

### `grok` (xAI Grok)

| 用例 ID | 预期状态 | 实测状态 | 健康分变化 | SMT 净省 | 回滚验证 | 锁定器件数 | 工具调用 | 反思 | 耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `case0-tapeout-rescue-autoheal` | `PASSED` | `PASSED` | 27 -> 100 | ¥80 | - | 40 | 11 | 0 | 317554 ms |
| `case1-ra6e2-mcu-devboard` | `PASSED` | `PASSED` | 87 -> 100 | ¥80 | - | 35 | 0 | 0 | 248759 ms |
| `case2-official-eprj3-rollback` | `ROLLED_BACK` | `ROLLED_BACK` | 100 -> 100 | - | SHA-256 一致 | 11 | 0 | 0 | 347289 ms |
| `case3-kicad-migrated-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 4 | 0 | 0 | 259892 ms |
| `case4-4layer-294part-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 300 | 0 | 0 | 284459 ms |
| `case5-agent-semantic-eco` | `PASSED` | `PASSED` | 100 -> 100 | - | - | 40 | 6 | 0 | 324257 ms |
