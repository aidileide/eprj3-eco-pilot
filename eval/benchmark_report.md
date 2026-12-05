# EPRJ3-ECO-Pilot 多模型与基准回归评测报告

- **生成时间**：2026-12-05 15:35:20
- **基准用例数**：5 项工业级工程回归（Case 0 BREATH-555 排雷自愈 / Case 1 官方 RA6E2 降本 / Case 2 官方 eprj3-example 越界回滚 / Case 3 官方 KiCad 迁移审计 / Case 4 294 器件 4 层板审计）
- **评测原则**：严禁伪造未配置凭据厂商分数；仅实测本机可用引擎。

| 引擎 ID | 厂商 / 类型 | 模型 | 状态 | 通过用例 | 平均耗时 | 说明 |
| --- | --- | --- | --- | --- | --- | --- |
| `deterministic` | 确定性硬件规则 + LCSC 实库基线 | `rule-engine-v1` | EVALUATED | 5/5 | 27274 ms | 全用例实测完成 |
| `openai` | OpenAI | `gpt-4o-mini` | SKIPPED | - | - | 未设置环境变量 OPENAI_API_KEY |
| `anthropic-compat` | Anthropic (OpenAI 兼容网关) | `claude-3-5-sonnet-latest` | SKIPPED | - | - | 未设置环境变量 ANTHROPIC_API_KEY |
| `gemini` | Google Gemini | `gemini-2.5-flash` | SKIPPED | - | - | 未设置环境变量 GEMINI_API_KEY |
| `deepseek` | DeepSeek (深度求索) | `deepseek-chat` | SKIPPED | - | - | 未设置环境变量 DEEPSEEK_API_KEY |
| `qwen` | 阿里云百炼 (Qwen) | `qwen-plus` | SKIPPED | - | - | 未设置环境变量 DASHSCOPE_API_KEY |
| `glm` | 智谱 AI (GLM) | `glm-4-plus` | SKIPPED | - | - | 未设置环境变量 ZHIPUAI_API_KEY |
| `kimi` | 月之暗面 (Kimi / Moonshot) | `moonshot-v1-8k` | SKIPPED | - | - | 未设置环境变量 MOONSHOT_API_KEY |
| `doubao` | 字节火山引擎 (Doubao) | `doubao-pro-32k` | SKIPPED | - | - | 未设置环境变量 ARK_API_KEY |
| `minimax` | MiniMax | `MiniMax-Text-01` | SKIPPED | - | - | 未设置环境变量 MINIMAX_API_KEY |
| `spark` | 讯飞星火 (Spark) | `generalv3.5` | SKIPPED | - | - | 未设置环境变量 SPARK_API_KEY |
| `siliconflow` | 硅基流动 (SiliconFlow) | `Qwen/Qwen2.5-72B-Instruct` | SKIPPED | - | - | 未设置环境变量 SILICONFLOW_API_KEY |
| `ollama` | 本地 Ollama | `qwen2.5-coder:14b` | SKIPPED | - | - | 本地端点 http://127.0.0.1:11434/v1 未启动 |

## 已实测引擎分用例明细

### `deterministic` (确定性硬件规则 + LCSC 实库基线)

| 用例 ID | 预期状态 | 实测状态 | 健康分变化 | SMT 净省 | 回滚验证 | 锁定器件数 | 耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `case0-tapeout-rescue-autoheal` | `PASSED` | `PASSED` | 27 -> 100 | ¥80 | - | 40 | 10499 ms |
| `case1-ra6e2-mcu-devboard` | `PASSED` | `PASSED` | 87 -> 100 | ¥80 | - | 35 | 47695 ms |
| `case2-official-eprj3-rollback` | `ROLLED_BACK` | `ROLLED_BACK` | 100 -> 100 | - | SHA-256 一致 | 11 | 32751 ms |
| `case3-kicad-migrated-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 4 | 26923 ms |
| `case4-4layer-294part-audit` | `PASSED` | `PASSED` | 95 -> 95 | - | - | 300 | 18504 ms |
