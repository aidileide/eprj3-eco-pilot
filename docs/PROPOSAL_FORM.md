# 嘉立创EDA「AI驱动硬件开发工具生态热身赛」报名立项参考表（v2.0 直填版）

> 本文件专为直接复制到嘉立创开源硬件平台活动页（<https://oshwhub.com/activities/ai-hardware-tool-ecosystem>）**【报名立项】** 表单而撰写。

---

## 1. 报名表单基本信息

| 表单字段 | 直接复制填入内容 |
| --- | --- |
| **参赛赛道** | **AI Agent 赛道**（独立 Agent + 多角色协同 Workflow） |
| **项目名称** | `EPRJ3-ECO-Pilot：嘉立创 .eprj3 投产前「排雷 + SMT 省钱 + 受控改版」AI 自愈平台` |
| **一句话简介** | 专为 `.eprj3` 与 `lceda-pro` CLI 打造：一键揪出传统 DRC 报 0 错的 10 类通电致命电路隐患，自动将扩展库阻容平替为立创 Basic 基础库省贴片费，并在全板物理锁与 SHA-256 回滚保护下完成 AI 原地自愈与真机 DRC 闭环。 |
| **必填参赛话题** | `#嘉立创EDA AI生态热身赛` |
| **开源仓库地址** | `https://github.com/aidileide/eprj3-eco-pilot`（在 GitHub 公开新建后推送本仓库全部连续开发记录） |

---

## 2. 项目解决的真实痛点（清晰说明谁会用、解决什么问题）

面向**使用嘉立创EDA打板/SMT 贴片的个人开发者、电赛团队、嵌入式硬件工程师**：
1. **痛点一：传统 EDA 的 ERC/DRC 全绿通过，打板回来通电照样翻车。** 例如 Type-C CC1/CC2 误接或缺失 `5.1kΩ` 导致插 C-to-C 线无 5V 供电、TP4056 编程电阻过小导致 `>3A` 过充过热、锂电保护地 `BAT_N` 误连 `GND` 使保护失效、LED 限流电阻过小烧灯、I2C 忘加上拉、晶振电容缺失等，常规 DRC 默认放行。
2. **痛点二：随手选到扩展库，每单多交上百元嘉立创 SMT 换料费。** 新手或 AI 生成 BOM 时常误选 `RC0603` / `CL10B` 等扩展库阻容（每增加 1 种收 ¥20），却不知完全可用同封装、同规格的立创基础库无损替换。
3. **痛点三：AI 一改板就毁布局，缺安全回滚与变更 Diff 审查。** 工程中 80% 为已有工程局部微调，不能破坏机械板框（`BOARD_OUTLINE`）、安装孔和既有布线。

---

## 3. 核心架构与技术差异化（严格对齐参赛规则与嘉立创生态）

1. **10 项「DRC 漏报」电路逻辑排雷引擎 + 立创基础库降本自愈**：
   - 基于 `.eprj3` 纯文本 `.esch2`/`.epcb2` 器件属性与焊盘级网络 `PAD_NET` 拓扑，检出 USB-C CC、TP4056 PROG、BAT_N 隔离、I2C 上拉、离散 LED 过流（智能豁免矩阵驱动 IC）、去耦电容、MCU BOOT/NRST 偏置、晶振对称电容及悬空网共 10 类逻辑与工艺隐患。
   - 自动匹配经本机 `lceda-pro` 客户端 `eda.lib_Device.getByLcscIds` 实时核验过的 28 种高频阻容 `Basic Part`，生成原地 `Supplier Part` 平替方案，**不改走线、直接消减 SMT 换料费**。
2. **4-Agent 分工协作 + 物理约束锁 + SHA-256 原子回滚**：
   - 由 `TopologyImpactAgent`（排雷体检+屏蔽全局电源轨+生成全板约束锁）、`EcoPlannerAgent`（12 厂商推理+实时查库）、`ExecutionBridgeAgent`（事务快照+`format validate`+实机桌面客户端 `SCH_Drc`/`PCB_Drc`）与 `HardwareAuditorAgent`（健康分复验+三端 Diff+越界瞬间 `SHA-256` 100% 字节级自动回滚）组成闭环流水线。
3. **交互式 Web Studio v2.0 与桌面嘉立创EDA双界面联动**：
   - `FastAPI` + 零构建原生 SVG 实时呈现 2D PCB 故障 `!` 脉冲、可省 `¥` 徽章、全板冻结锁颜色、1-hop 拓扑隔离图与 4-Agent SSE 直播流，支持点击器件重算子图与一键置顶桌面嘉立创EDA。

---

## 4. 可复现的 4 个梯度工业级测试案例（已实测通过）

1. **Case 0（旗舰，`case0-tapeout-rescue-autoheal`）**：在 40 器件 `BREATH-555` 注入 3 个 DRC 漏报致命雷 + 4 组阻容扩展库陷阱；4-Agent 一键自愈后并联动真机客户端完成测试：**投产健康分 `27 → 100/100`、致命雷 `3 → 0`、SMT 换料费 `¥240 → ¥160（立省 ¥80/单）`、全板 `40/40` 器件 `0.00 mil` 零漂移、真实 `SCH_Drc=0 / PCB_Drc=0`**。
2. **Case 1（局部受控 ECO，`case1-breath555-charge-eco`）**：将 `TP4056 PROG` 电阻 `R3` 从 `3kΩ (C4211)` 定向调优至 `4.7kΩ (C23162)`，验证局部影响子图切割与 `BAT_N/GND` 严格隔离。
3. **Case 2（违规拦截与 SHA-256 自动回滚，`case2-breath555-unsafe-rollback`）**：输入越界移位 `J1 +45 mil` 且缩窄板框 `-120 mil` 指令，验证写入前拦截与全部工程文件 **SHA-256 100% 字节级回滚**。
4. **Case 3（大型 4 层工业板审计，`case3-4layer-294part-audit`）**：零报错解析 CRLF 编码的 `294` 原理图器件 / `301` PCB 封装 / `74` 网络 / `2475` 走线 / `2900` 过孔大型 4 层矩阵板，锁定 `300` 项 PCB 位置并精准揪出 `256` 颗高用量扩展库 `LED (C130719)`。

---

## 5. 10+ 模型兼容性计划

已内置 OpenAI、Anthropic-compat、Google Gemini、DeepSeek、阿里云百炼 Qwen、智谱 GLM、Kimi、Doubao、MiniMax、讯飞星火、硅基流动与本地 Ollama 共 12 家模型统一抽象与 `eval/run_benchmark.py` 自动对比脚本，后续将在同一作品版本和上述 4 个真实工程案例下逐家完成实测对比表并公开评测日志。
