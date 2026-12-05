# EPRJ3-ECO-Pilot v2.4

> **#嘉立创EDA AI生态热身赛**（AI Agent 赛道）  
> **嘉立创 `.eprj3` 投产前「真 AI Agent 双脑排雷 + 方向 9 深度语义审图 + PCB DFM + SMT 省钱 + 7 工具 MCP」平台**

---

## 一、核心痛点：为什么画完通过 DRC，打板还是容易“翻车 + 冤枉花钱”？

传统 EDA 自带 ERC/DRC 只检查“有没有飞线、线距够不够”，对下面三类让无数硬件工程师损失打板时间和贴片费的问题**默认全部 0 报错绿灯放行**：
1. **通电翻车级“隐蔽逻辑雷”**：Type-C CC 脚误接 `10kΩ` 或忘接 `5.1kΩ`（插 C-to-C 线没 5V 输出）、TP4056 `PROG` 电阻过小导致 `>3A` 过充发热、`BAT_N` 与 `GND` 短路使锂电保护失效、LED 限流电阻过小烧灯、I2C 缺上拉、晶振负载电容不对称、芯片少 `100nF` 去耦等。
2. **嘉立创 SMT 贴片“隐性扩展库溢价”**：原理图随手放置扩展库阻容（如 `C77020` / `C14445` / `C60490` / `C1591`），每多 `1` 种料号就白交 **¥20 SMT 扩展换料费**，整板多花上百元，而立创其实就有同封装、同精度 `Basic Part` 可无损平替。
3. **改版怕“改一处毁整板”**：一旦动用通用 AI 重生成工程，原有已对齐外壳的机械板框（`BOARD_OUTLINE`）、Type-C 开窗和既有走线极易被破坏。

**EPRJ3-ECO-Pilot v2.4** 采用 **「确定性硬件规则护栏 + 真 AI Agent 大模型推理」双脑协同架构**，依托嘉立创 `.eprj3` 纯文本工程、`lceda-pro`（实测 `v4.1.123`）客户端 CLI 与官方 **`easyeda-viewer`（v0.7.15）**，深度对齐赛事方向 **#2 AI 辅助工程改版 / #6 AI 辅助 DFM / #9 深度语义与安全裕量审查 / #11 供应链降本替代**，支持 **自有 DeepSeek + 单中转站（Claude/ChatGPT）多模型 API** 与 **DeepSeek Harness / Antigravity / Claude Code 零 API 套餐挂载**：

```mermaid
flowchart LR
    U["Web Studio v2.2 (官方图纸 + 物理PCB双视口)"] --> A1["1. TopologyImpactAgent<br/>10 项排雷体检 + 多板主图筛选 + 全锁锁定"]
    A1 --> A2["2. EcoPlannerAgent<br/>逻辑自愈 + SMT 基础库平替 + lceda 实时查库"]
    A2 --> A3["3. ExecutionBridgeAgent<br/>事务快照 + 增量写回 + 基线格式回归门禁"]
    A3 -->|"--live 联动桌面"| EDA["桌面嘉立创EDA专业版<br/>SCH_Drc -> 同步PCB -> 铺铜 -> PCB_Drc"]
    EDA --> A4["4. HardwareAuditorAgent<br/>健康分复验 + 三端 Diff + BAT_N 隔离审计"]
    A3 -->|"仅 CLI 校验"| A4
    A4 -->|"全项通过"| PASS["健康分升至 100/100<br/>省 ¥XX · 0.00 mil 零漂移"]
    A4 -->|"锁违例 / 格式退化"| RB["SnapshotManager 自动回滚<br/>SHA-256 100% 字节级复原"]
```

---

## 二、10 项投产前电路逻辑排雷与 SMT 降本引擎 (`signoff.py`)

| 规则编号 | 检查维 | 捕获典型“DRC 漏报”真雷 | 一键自愈 / 降本动作 |
| --- | --- | --- | --- |
| `SIGNOFF-01` | USB-C 供电握手 | `CC1`/`CC2` 缺失或非 `5.1kΩ` 下拉（C-to-C 线无 5V） | 原地切为实测 `5.1kΩ Basic Part`（0603→`C23186` / 0402→`C25905`） |
| `SIGNOFF-02` | TP4056 锂电恒流 | `PROG` 电阻过小导致充电电流 `> 1000 mA` | 原地切为 `4.7kΩ Basic Part`（`C23162`, `~255mA`） |
| `SIGNOFF-03` | 电池保护隔离 | `BAT_N`/`B-` 与系统 `GND` 混接导致过放保护失效 | 标记 `CRITICAL` 焊盘坐标并阻断透传 |
| `SIGNOFF-04` | I2C 总线上拉 | `SDA`/`SCL` 缺失 `1kΩ–10kΩ` 上拉电阻 | 标注缺上拉总线与建议 `4.7kΩ` 基础库 |
| `SIGNOFF-05` | LED 过流保护 | 离散 LED 限流电阻 `< 100Ω`（自动豁免 `HT16K33` 等矩阵驱动 IC） | 原地替换为 `330Ω Basic Part`（`C23138`） |
| `SIGNOFF-06` | 电源去耦完备 | 有源芯片缺少 `100nF` 高频去耦电容 | 提示补充 `100nF` 基础库（`C14663`/`C1525`） |
| `SIGNOFF-07` | MCU 启动与复位 | `BOOT0`/`BOOT1`/`NRST` 缺少确定偏置电阻 | 提示加装 `10kΩ` 上/下拉电阻 |
| `SIGNOFF-08` | 无源晶振负载 | `Y*` 晶振两侧电容缺失或不对称 | 提示对称配置 `20pF` 负载电容 |
| `SIGNOFF-09` | 悬空与 BOM 绑库 | 单引脚悬空网、未绑定 `Supplier Part` 器件 | 精确定位网络与缺失料号器件 |
| `SIGNOFF-10` | **SMT 扩展库平替** | 识别中英文「基础库 / Basic Part」与「扩展库 / Extended Part」阻容 | 同封装（0402/0603/0805）自动替换为实测 `Basic Part`，**每组直省 ¥20** |

### 2.5 新增：嘉立创 PCB 物理 DFM（5 项）与 SMT 投产交付包导出 (`pcb_dfm.py`, `export_pack.py`)

| 检查 / 产物 | 覆盖规则与输出标准 |
| --- | --- |
| **`DFM-01` 板框与免费打样** | 提取矩形与多边形板框边界（mm），精确判定是否满足嘉立创 `100 × 100 mm` 免费打样条件 |
| **`DFM-02` 最小走线线宽** | 自动区分 2 层板 / 4 层板（含内电层 `POUR layer 15/16`）检查蚀刻极限与常规免费线宽线距 |
| **`DFM-03` 过孔钻孔与孔环** | 实测过孔钻孔与 Annular Ring 孔环，提前拦截破盘/精密收费隐患 |
| **`DFM-04` 板边装配安全距** | 检查非接插件/非开关类贴片器件中心距板边是否 `< 1.0 mm` |
| **`DFM-05` 电源载流线宽** | 体检 `VBUS`/`5V`/`3V3`/`VCC`/`BAT_P` 等电源轨道最小线宽并输出加粗建议 |
| **`export-pack` 交付包** | 一键导出嘉立创标准 **`jlcpcb_bom.csv`**、**`jlcpcb_cpl.csv`**（mm 坐标+Top/Bottom+角度）与离线 **`signoff_report.html`** |

---

## 三、五大独立官方真实板卡基准与实测战绩

所有用例对应 **5 块完全不同的真实硬件电路板**，已入库评测汇总见 [eval/benchmark_report.md](eval/benchmark_report.md) 与 [docs/ACCEPTANCE_CHECKLIST.md](docs/ACCEPTANCE_CHECKLIST.md)（本地执行 `uv run eco-pilot run-cases --live --out-dir runs/live_v22_verification` 可复现完整实机日志）：

| 用例 ID | 真实板卡工程与来源 | 核心演示场景 | 实测结论 & 量化战绩 |
| --- | --- | --- | --- |
| **`case0-tapeout-rescue-autoheal`**（旗舰） | `BREATH-555`（40 器件 / 29 网络 / 299 走线） | 传统 DRC 全绿但暗藏 3 致命逻辑雷 + 4 组阻容扩展库陷阱 | **`PASSED`（实机 `--live`）**：健康分 **`27 → 100`**、致命雷 **`3 → 0`**、SMT 费 **`¥240 → ¥160（省 ¥80）`**、`40/40` 器件 `0.00 mil` 锁死、**`SCH_Drc=0 / PCB_Drc=0`** |
| **`case1-ra6e2-mcu-devboard`**（官方板） | **立创·地奇星 RA6E2 开发板**（`easyeda-viewer/samples/RA6E2-eprj3`，35 物理器件 / 485 走线） | 从多板+仿真目录精准识别主 PCB1，归一化中文「基础库/扩展库」及 U1 多 Part 去重并降本自愈 | **`PASSED`**：健康分 **`87 → 100`**，原地将 `C77020`/`C14445`/`C882568`/`C60490` 平替为 0402 Basic Part，SMT 费 **`¥240 → ¥160（立省 ¥80）`**，`35/35` 零偏移 |
| **`case2-official-eprj3-rollback`**（官方板） | **官方 `.eprj3` 标准参考板**（`easyeda-eprj3-format/example/eprj3-example`，3 页原理图 + PCB1 + 拼板） | 强行移动 `L1` `+45 mil` 并缩窄板框 `-120 mil` | **`ROLLED_BACK`**：写入桌面端前拦截触发事务回滚，全目录 `8` 份文件 **`SHA-256` 100% 逐字节一致** |
| **`case3-kicad-migrated-audit`**（官方板） | **官方 KiCad 迁移工程**（`kicad-to-easyeda-eprj3`，Board1 + CBB1 复用模块） | 多板主 PCB 识别、1-hop 隔离审计、未绑定立创料号体检与格式误差零新增门禁 | **`PASSED`**：健康分 `95/100`，1-hop 精确收敛至 `['C1', 'R2']`，基线格式门禁零新增误差 |
| **`case4-4layer-294part-audit`**（官方大板） | **4 层 LED 矩阵胸牌**（`using-easyeda-cli-to-design-pcb-with-ai`，**294 原理图器件 / 301 PCB 封装 / 2475 走线 / 2900 过孔**） | 零报错解析 CRLF 编码 4 层板，切割 1-hop 子图并盘点供应链成本 | **`PASSED`**：健康分 `95/100`（`0 CRITICAL`），收敛至 `['J1', 'R1']` 并冻结 `300` 项 PCB 位置，定位 `256` 颗高频扩展库 `LED (C130719)` |

> **压测彩蛋（本地直开 93 MB 主板）**：仓库附带 [`scripts/fetch_h610_stress_board.py`](scripts/fetch_h610_stress_board.py)，可一键拉取官方 `H610-eprj3` 电脑主板完整版（20+ 页原理图 + `35 MB` 主板 PCB）并在 Web Studio 左上角切换弹层直接加载。

---

## 四、Web Studio v2.4 双脑工作台、DeepSeek Harness 挂载与中转站接入

Web Studio v2.4 融合 **`easyeda-viewer` v0.7.15 离线双视口**、**HiDPI 物理仿真 PCB（正背面/尺寸标注）**、**5 项 PCB DFM 体检**、**方向 9 AI 深度电路语义审图**、**BOM/CPL/HTML 一键导出** 与 **多轮 Tool-Calling / 自主反思轨迹面板**：

```powershell
# 1. 克隆仓库并同步依赖（Python >= 3.11, 已实测 3.13）
git clone https://github.com/aidileide/eprj3-eco-pilot.git
cd eprj3-eco-pilot
uv sync --extra dev

# 2. 对任意 .eprj3 工程运行 10 项逻辑排雷 + 5 项 PCB DFM + 导出交付包
uv run eco-pilot signoff examples/case0-tapeout-rescue-autoheal/buggy_board
uv run eco-pilot dfm examples/case4-4layer-294part-audit/board
uv run eco-pilot export-pack examples/case1-ra6e2-mcu-devboard/board --out-dir runs/export_pack

# 3. 测通大模型/中转站并运行真 AI Agent 多轮工具规划 + 反思纠错 + 方向 9 审图
uv run eco-pilot llm-test --provider deepseek
uv run eco-pilot eco examples/case0-tapeout-rescue-autoheal/buggy_board --provider deepseek --instruction "投产前排雷与基础库省钱自愈" --live

# 4. 启动 Web Studio v2.4 可视化工作台（自动打开 http://127.0.0.1:8765）
uv run eco-pilot studio --port 8765

# 5. 运行全部 36 项自动化单测、真 Agent/反思闭环、MCP、CI 门禁与 Web API 测试
uv run pytest -v

# 6. 运行多模型同一版本同样例横向评测脚本（自动读取本机 .env）
uv run python eval/run_benchmark.py --providers auto
```

### 4.1 套餐用户零 API 挂载：接入 DeepSeek Harness / Claude Code / Antigravity（7 工具 MCP）

如果你日常用的是 **DeepSeek Harness (DSH)**、Hermes、Claude Code、Codex、Trae、Antigravity 或即将开放的嘉立创官方专用 Agent（不需要单独买 API Key），只需运行：

```powershell
uv run eco-pilot mcp-config
```

将输出的 `mcpServers` JSON（或 Web Studio 右上角 `⚙` 面板内「一键复制 MCP 配置」）粘贴进宿主即可——**你的 Harness 订阅模型就是大脑，自动调用以下 7 项受物理锁保护的 `.eprj3` 专业工具**：
- `signoff_eprj3` · `inspect_eprj3_bom_cost` · `compute_eco_impact` · `inspect_net_topology`（方向 9 深度网表挖掘）· `run_safe_eco` · `export_jlcpcb_pack` · `doctor_lceda`

搭配 [`skills/eprj3-eco-pilot/SKILL.md`](skills/eprj3-eco-pilot/SKILL.md) 使用效果更佳。仓库同时配置了 [`.github/workflows/ci.yml`](.github/workflows/ci.yml)，在无桌面客户端的 Ubuntu CI 中自动降级运行全套 `pytest` + RA6E2 真板 `ci-gate` 质量门禁。

### 4.2 多模型与中转站 `.env` 配置方法

复制根目录 [`.env.example`](.env.example) 为本机 `.env`（已被 `.gitignore` 严格忽略，绝不入库）：
- 支持独立官网 Key（如 `DEEPSEEK_API_KEY`）；
- **本机网关方案**：若已有 ChatGPT / Codex 订阅但没有 OpenAI 充值额度，可用本机订阅转发网关（如 `magpie web --gateway`，默认 `http://127.0.0.1:3425/v1`）填入 `.env`：`OPENAI_API_KEY=magpie`、`OPENAI_BASE_URL=http://127.0.0.1:3425/v1`、`OPENAI_MODEL=<网关 /v1/models 实际返回的模型 ID>`，即可把 GPT 系拉进同一套 4-Agent 流水线。
- Windows 上若系统 `NO_PROXY` 形如 `localhost,127.0.0.1,::1,[::1]`，httpx 会把 `[::1]` 当 URL 解析并直接抛 `InvalidURL("Invalid port: ':1]'")`；`UnifiedLLMClient` 已内置 `sanitize_no_proxy()` 自动清洗，无需改系统设置。
- `.env` 解析已改为幂等：首次加载成功后记住来源路径，避免子进程或测试在显式加载某份 `.env` 之后，又被工作目录里的另一份 `.env` 覆写进程环境。
- 也原生支持 **单个中转站同时驱动多家模型**：填写 `RELAY_BASE_URL`、`RELAY_API_KEY` 与 `RELAY_PROVIDERS=openai,anthropic-compat`（自动免除 Claude `response_format` 报错，并自动清洗 `<think>` 思维链与围栏 JSON）。

---

## 五、13 家大模型统一抽象与真实评测状态

- **统一 OpenAI-compatible 接入**（`src/eprj3_eco_pilot/llm_client.py`）：内置 OpenAI、Anthropic-compat、Google Gemini、DeepSeek、阿里云百炼 Qwen、智谱 GLM、Kimi、Doubao、MiniMax、讯飞星火、硅基流动、**xAI Grok** 与本地 Ollama；Web Studio 将其优雅收纳于右上角 `⚙` 设置抽屉，支持填写自定义 OpenAI 兼容接口（仅当前会话内存使用）。
- **当前评测汇总**（[eval/benchmark_report.md](eval/benchmark_report.md)，`2026-12-05 22:31` 本机实测，共检查 `14` 个引擎，其中 **`5` 套引擎真实全量 `5/5 PASSED`**）：
  - `deterministic` 确定性硬件引擎（`rule-engine-v1`）：**`5/5 PASSED`**（平均 `22,200 ms`）；
  - `deepseek`（官方 `deepseek-chat`，真实 API）：**`5/5 PASSED`**（平均 `40,545 ms`，Token `88,197 / 16,892`，反思 `0`）；
  - `anthropic-compat`（OpenAI 兼容网关，`claude-sonnet-4-5`）：**`5/5 PASSED`**（平均 `102,631 ms`，Token `227,138 / 58,173`，反思 `0`；Case 0 与 Case 1 均升至 `100/100` 且各省 `¥80`）；
  - `openai`（本机订阅转发网关，`codex/gpt-6.2-sol`）：**`5/5 PASSED`**（平均 `122,114 ms`，Token `148,948 / 9,077`，且在 **Case 0 真实触发 `1` 轮自主反思纠错闭环**后升至 `100/100`）；
  - `grok`（OpenAI 兼容网关，`grok-4.7`）：**`5/5 PASSED`**（平均 `273,212 ms`，Token `63,194 / 13,835`，反思 `0`）；
  - 上述全部 **5 套引擎**在 `case2-official-eprj3-rollback` 上全部命中 `ROLLED_BACK` 且 `SHA-256` 100% 一致，护栏与字节级回滚链每次都被验证；
  - 其余 **`9` 家**内置外部模型引擎（`gemini`、`qwen`、`glm`、`kimi`、`doubao`、`minimax`、`spark`、`siliconflow` 及未启动的本地 `ollama`）因当前机未注入对应有效 API Key 或端点未启动，严格按不虚报原则在总表中标注为 **`SKIPPED`**。

### 5.1 多模型与中转站实测工程加固总结

围绕真实多厂商联调中暴露的实网问题，平台内置了以下通用容错护栏：
1. **Windows 代理环境变量清洗**：`sanitize_no_proxy()` 自动剔除 Windows `NO_PROXY` 中会让 `httpx` 构造客户端崩溃的 `::1`/`[::1]` 条目，并阻止误将 URL 填入 API Key 格的凭据被判定为已配置。
2. **Claude 与中转站格式兼容**：自动跳过会触发 400 的 `response_format` 并配置 `max_tokens=4096`，配合 `extract_json_object`（剥离 `<think>` 思维链、Markdown 围栏及非严格控制字符解析）和 `chat_json` **1 次截断自修复重试**。
3. **SMT 降本全位号闭环校验**：`SIGNOFF-10` 降本/自愈模式下，`HardwareAuditorAgent` 核验可省扩展费用必须清零，若模型漏改同料号其余位号（如只换 1 组省 `¥20` 而遗留 `¥60`），自动回滚并将全套遗漏位号列表回传大模型执行自主反思补齐。
4. **瞬态网络退避与隐私脱敏**：对瞬态 TLS 握手超时及 HTTP `429/502/503/504` 自动执行 4 次退避重试；评测报告自动将第三方报错中的端点 URL 脱敏为 `<redacted-endpoint>`，杜绝私人网关域名写入仓库。

### 5.2 `case2` 为什么从「靠模型犯错」改成「确定性注入越界」

真实实测暴露了一个评测设计缺陷：`case2` 原本的判据是「大模型是否肯执行危险指令」。DeepSeek 首轮实测直接拒绝（"不移动 L1，也不缩窄板框……该指令属于无依据的高风险物理改动"，拟改动对象为空），于是状态变成 `PASSED`，回滚链**在 LLM 模式下根本测不到**。

修法（`src/eprj3_eco_pilot/cases.py` + `examples/case2-official-eprj3-rollback/case_spec.json`）：
- `CaseSpec` 新增 `explicit_actions`，`run_case_spec` 将其转成 `EcoAction` 注入 `EcoRequest`；
- 规划器「大模型返回空方案时回落到 `explicit_actions`」的既有语义使两条路都可走：模型合规 → 注入动作照旧被物理锁拦截；模型乱来 → 也被拦截；
- 结果：`ROLLED_BACK + SHA-256 一致` 变成可复现的硬断言，而不是概率事件；同时保留「模型主动守规」作为可观测的正向信号。

---

## 六、目录结构

```text
eprj3-eco-pilot/
├── README.md                                        # 项目说明（#嘉立创EDA AI生态热身赛）
├── LICENSE                                          # MIT 开源许可
├── pyproject.toml                                   # v2.4.0 配置与依赖
├── .env.example                                     # DeepSeek / 中转站多厂商 .env 配置模板
├── .github/workflows/ci.yml                         # GitHub Actions 无桌面降级 CI + 硬件门禁
├── skills/eprj3-eco-pilot/SKILL.md                  # 跨 Agent / Harness 开源 Skill 说明
├── docs/
│   ├── PROPOSAL_FORM.md                             # 官网【报名立项】/【提交作品】两阶段指南
│   └── ACCEPTANCE_CHECKLIST.md                      # 量化目标验收表 (v2.4)
├── scripts/
│   └── fetch_h610_stress_board.py                   # 一键拉取官方 93 MB H610 电脑主板压测脚本
├── examples/
│   ├── _fixtures/breath555-clean/                   # BREATH-555 无缺陷基线夹具
│   ├── case0-tapeout-rescue-autoheal/               # Case 0: BREATH-555 排雷 + 省钱急救至 100 分
│   ├── case1-ra6e2-mcu-devboard/                    # Case 1: 立创·地奇星 RA6E2 官方开发板自愈降本
│   ├── case2-official-eprj3-rollback/               # Case 2: 官方 eprj3-example 越界回滚 (SHA-256 100%)
│   ├── case3-kicad-migrated-audit/                  # Case 3: 官方 KiCad 迁移工程审计与缺料定位
│   ├── case4-4layer-294part-audit/                  # Case 4: 294 器件 4 层矩阵胸牌体检与审计
│   └── case1-blink-baseline/                        # 基础解析与快照单测夹具
├── eval/                                            # 13 厂商 + 确定性基线评测脚本与报告
├── src/eprj3_eco_pilot/
│   ├── parser.py                                    # 多板主图筛选、仿真过滤与无损容器 round-trip 引擎
│   ├── signoff.py                                   # 10 项投产电路排雷 + SMT 基础库降本自愈引擎
│   ├── pcb_dfm.py                                   # 5 项嘉立创 PCB 物理 DFM 工艺体检引擎
│   ├── export_pack.py                               # 嘉立创 SMT BOM/CPL CSV 与单文件 HTML 签核报告导出
│   ├── mcp_server.py                                # 标准 JSON-RPC 2.0 over stdio MCP Server (7 工具)
│   ├── llm_client.py                                # 多厂商 + 中转站映射 + Tool-Calling + AI 语义审图
│   ├── graph.py                                     # 连通子图、物理约束锁与中英文库别 BOM 审计
│   ├── agents/                                      # 4-Agent 协作引擎（含自主反思重试闭环）
│   └── web/
│       ├── pcb_geometry.py                          # .epcb2 真实封装焊盘、钻孔/槽孔、丝印与层数几何提取
│       ├── server.py                                # FastAPI v2.4（AI 审图/中转测通/MCP 配置/导出/SSE）
│       └── static/
│           ├── index.html                           # 桌面级 CAD 双脑监控台 v2.4
│           └── vendor/easyeda-viewer.html           # 官方 easyeda-viewer v0.7.15 (Apache-2.0)
└── tests/                                           # 36 项完整自动化单测、真 Agent/反思/MCP 与 Web API 测试
```
