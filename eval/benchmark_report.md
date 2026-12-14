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

---

## 2026-12-14 扩展实测：11 款最新国产推理/对话大模型真机闭环评测（脱敏归档）

- **评测时间**：2026-12-14 12:59:59（OpenAI 兼容网关实测，端点与凭据已脱敏）
- **评测范围**：每款模型完整实跑全部 **6 套 `.eprj3` 硬件改版基准用例（Case 0 ~ Case 5）** + **1 道只读交互式电路顾问 5-Tool 定量核查（RA6E2 `+5V` 线宽与 DFM-05 载流裕量）**，共 `11 × 7 = 77` 场真机调用
- **协议兼容加固验证**：
  - 强制 `temperature=1.0` 的思维链推理模型（如 `Kimi-K3.1-Pro`）经 `UnifiedLLMClient` 自动温度协商与多轮 `reasoning_content` 无损透传，完整保住 5-Tool Function Calling；
  - 重度长思维链模型（如 `Qwen3.8-Max`、`DeepSeek-V4-Pro-0813`、`GLM-5.4`）经非流式超时自动切换 **SSE `stream=True` 流式分块聚合**，彻底消除反向代理网关长思考断流。

| # | 厂商通道 | 模型 ID | 6 套基准 ECO | Case 5 跨网表公式推理 | 只读电路顾问 QA | Token (In / Out) | 自主工具调用总次数 | 审计自反思重试 | 累计耗时 |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 1 | `deepseek` | `DeepSeek-V4-Pro-0813` | **6 / 6** | `PASSED` | `PASS` (3 tools) | 96,915 / 61,287 | 44 | 0 | 2864.0 s |
| 2 | `deepseek` | `DeepSeek-V4.1-Flash-1017` | **6 / 6** | `PASSED` | `PASS` (6 tools) | 94,839 / 33,873 | 45 | 0 | 1416.5 s |
| 3 | `glm` | `GLM-5.1` | **6 / 6** | `PASSED` | `PASS` (3 tools) | 71,747 / 42,181 | 39 | 0 | 1295.2 s |
| 4 | `glm` | `GLM-5.2` | **6 / 6** | `PASSED` | `PASS` (3 tools) | 78,505 / 51,265 | 40 | 0 | 967.6 s |
| 5 | `glm` | `GLM-5.3` | **6 / 6** | `PASSED` | `PASS` (4 tools) | 66,908 / 39,272 | 34 | 0 | 2175.8 s |
| 6 | `glm` | `GLM-5.3-Flash` | **6 / 6** | `PASSED` | `PASS` (2 tools) | 71,240 / 129,351 | 37 | 0 | 3582.6 s |
| 7 | `glm` | `GLM-5.4` | **6 / 6** | `PASSED` | `PASS` (5 tools) | 113,736 / 74,900 | 45 | 0 | 2495.3 s |
| 8 | `kimi` | `Kimi-K3` | **6 / 6** | `PASSED` | `PASS` (2 tools) | 68,530 / 25,853 | 34 | 0 | 1979.1 s |
| 9 | `kimi` | `Kimi-K3.1-Pro` | **6 / 6** | `PASSED` | `PASS` (3 tools) | 85,927 / 114,305 | 42 | 0 | 930.6 s |
| 10 | `qwen` | `Qwen3.8-Flash` | **6 / 6** | `PASSED` | `PASS` (5 tools) | 82,846 / 33,547 | 42 | 0 | 1538.8 s |
| 11 | `qwen` | `Qwen3.8-Max` | **6 / 6** | `PASSED` | `PASS` (5 tools) | 130,461 / 108,348 | 40 | 0 | 2928.0 s |
