# EPRJ3-ECO-Pilot v2.7

面向嘉立创 EDA 的投产检查与工程改版工具。可定位风险、比较元件及走线差异、验证物理约束，导出 BOM、CPL 和离线签核报告。

**本地开发版** · 从 v2.7.0 继续开发。Windows 可双击 `Start-Studio.cmd`，首次使用请先准备 uv。默认规则模式无需模型密钥。请参阅[工作台复核指南](docs/STUDIO_REVIEW.md)了解 SCNet、MCP、试算及案例演示。

**三维复核** · 在工作台底部切换到「3D 预览」（窄屏见顶部，点「检查与改版」查看问题，点位号返回电路板），或打开 `http://127.0.0.1:8766/#3d`。拖动旋转、右键平移、滚轮缩放，按位号定位。板厚按 1.6 mm 示意，封装使用近似几何，不能代替 STEP 干涉检查。

**封装与位号对照** · 在「物料」里核对原理图与 PCB 位号差异。三维预览和间距检查已统一按封装原点定位。[查看实测条件](docs/STUDIO_REVIEW.md#封装位置与位号差异)。

**真实主板引脚复核** · [准备公开样例](docs/STUDIO_REVIEW.md#公开主板的引脚复核) 后，打开 [H610](http://127.0.0.1:8766/?sample=h610&net=FAN1_TACH#3d) 或 [X86](http://127.0.0.1:8766/?sample=x86&net=FAN1_TACH#3d)。在右侧「分压试算」中查看直接连接和经电阻相邻的网络，点位号回到板上。

**桌面网表复核** · [四层胸牌实测](docs/STUDIO_REVIEW.md#嘉立创原理图网表和-pcb-逐脚复核)展示怎样用原理图 Protel2 网表核对 PCB 联网引脚，单列缺脚、错接与客户端 DRC 结论。

**ADC 时钟档位** · Agent 可调用 plan_adc_clock 同时核对离散采样周期、时钟偏差和最低速率，区分需要改阻、可保留原板和无解的情况。[复算示例](docs/STUDIO_REVIEW.md#adc-时钟档位与最低采样速率)。

**陌生工程与 ADC 复核** · 在 [已同步副本](http://127.0.0.1:8766/?sample=loadtap-verified&check=adc#3d) 对比 500、504 和 600 ns 的采集残差。也可[只读扫描自己的工程](docs/STUDIO_REVIEW.md#从网络开始)，查看分压候选、未建模支路和缺失证据。

**带载直流复核** · 在仓库根目录启动工作台，打开 [LoadTap 原板](http://127.0.0.1:8766/?sample=loadtap#3d) 或 [已同步副本](http://127.0.0.1:8766/?sample=loadtap-verified#3d)。在「检查结果」中选择固定负载 R45，输入 5 V、目标 2 V、偏差 2%，保留电阻 ±1%、输入 ±0%。试算后可定位候选器件、下载 ngspice 网表。详见[复核条件和限制](docs/STUDIO_REVIEW.md#带载分压与直流工作点)。

**空载分压试算** · 载入独立双电阻分压板后，选择输出网络、输入电压、目标及允许偏差，试算后查看候选再运行改版。MCP 工具 `analyze_voltage_divider` 可先只读求解。例如 `输入 5 V，输出 ADC_TAP 空载需要 1.67 V ±1%，只允许修改一个电阻。` 仅比较标称值，需另查电阻公差、负载和输入误差。已绑定采购料号的器件不自动改值。

![工作副本与基线对照](docs/assets/studio-review.png)

| 入口 | 操作 |
|---|---|
| 检查结果 | 搜索位号、网络或料号。单击定位，明确选择后才更换改版锚点 |
| 改版复核 | 查看建议、实际差异、回滚摘要，按订单假设试算换料费 |
| Agent 案例复核 | 从 U1、U3 跟踪网络，复核历史选型与目标参数，不调用模型 |

| RA6E2 官方板 `+5V` 铜皮自动加粗（`8 → 12 mil` · 二维净距校验 · DFM `95 → 100`） | 交互式硬件电路顾问问答（调用 5 大网表/线宽/料库工具定量解答） |
| --- | --- |
| ![RA6E2 DFM 铜皮加粗闭环](docs/assets/studio_dfm_widen.png) | ![交互式硬件电路顾问](docs/assets/studio_ai_advisor.png) |

---

## 一、核心痛点：为什么画完通过 DRC，打板还是容易“翻车 + 冤枉花钱”？

传统 EDA 自带 ERC/DRC 只检查“有没有飞线、线距够不够”，对下面三类让无数硬件工程师损失打板时间和贴片费的问题**默认全部 0 报错绿灯放行**：
1. **通电翻车级“隐蔽逻辑雷”**：Type-C CC 脚误接 `10kΩ` 或忘接 `5.1kΩ`（插 C-to-C 线没 5V 输出）、TP4056 `PROG` 电阻过小导致 `>3A` 过充发热、`BAT_N` 与 `GND` 短路使锂电保护失效、LED 限流电阻过小烧灯、I2C 缺上拉、晶振负载电容不对称、芯片少 `100nF` 去耦等。
2. **嘉立创 SMT 贴片“隐性扩展库溢价”**：原理图随手放置扩展库阻容（如 `C77020` / `C14445` / `C60490` / `C1591`），每多 `1` 种料号就白交 **¥20 SMT 扩展换料费**，整板多花上百元，而立创其实就有同封装、同精度 `Basic Part` 可无损平替。
3. **改版怕“改一处毁整板”**：一旦动用通用 AI 重生成工程，原有已对齐外壳的机械板框（`BOARD_OUTLINE`）、Type-C 开窗和既有走线极易被破坏。

**EPRJ3-ECO-Pilot v2.7** 采用 **「确定性硬件规则/几何护栏 + 真 AI Agent 大模型自主探索」双脑协同架构**，依托嘉立创 `.eprj3` 纯文本工程、`lceda-pro`（实测 `v4.1.123`）客户端 CLI、立创商城全库公开核验接口与官方 **`easyeda-viewer`（v0.7.15）**，深度打通赛事方向 **#2 AI 辅助工程改版 / #6 AI 辅助 DFM 版图微调闭环 / #9 深度语义与安全裕量审查 / #11 供应链降本替代**，支持 **13 家云端/本地模型** 与 **DeepSeek Harness / Antigravity / Claude Code 9 工具零 API 套餐挂载**：

```mermaid
flowchart TD
    U1["Web Studio v2.7 (官方图纸 + 物理PCB全视口基线对比 + AI电路问答)"] --> A1["1. TopologyImpactAgent (主图筛选 + 非法目标拦截 + 0.001 mil 物理锁)"]
    U2["DeepSeek Harness / Claude Code (9-Tool stdio MCP)"] --> A1
    A1 --> A2["2. EcoPlannerAgent (无答案提示 · 大模型自主规划)"]
    A2 <-->|"多轮 Tool-Calling"| T["5大硬件工具 + 三级LCSC核验 (52项标准库 + 立创500万全库API + 断网防幻觉降级)"]
    A2 --> A3["3. ExecutionBridgeAgent (原子快照 + 原理图改版 + PCB铜皮加粗 + SHA-256增量format validate)"]
    A3 -->|"--live 联动桌面"| EDA["桌面嘉立创EDA专业版 (SCH_Drc -> 同步PCB -> PCB_Drc)"]
    EDA --> A4["4. HardwareAuditorAgent (零漂移 + 全封装族零错配 + 铜皮/过孔/焊盘净距DRC + 规格达标)"]
    A3 -->|"CLI + 几何净距校验"| A4
    A4 -->|"全项通过"| PASS["签核通过 (健康分/DFM 100/100 · 省换料费 · 导出完整ECO报告)"]
    A4 -->|"错封装 / 假料号 / 漏改位号"| RETRY["SnapshotManager 回滚 + 结构化报错回传"]
    RETRY -->|"自主反思纠错重试"| A2
    A4 -->|"越界移位 / 加粗短路违例"| RB["SHA-256 100% 字节级复原 (ROLLED_BACK)"]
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
| **`DFM-05` 电源载流与加粗闭环** | 体检 `VBUS`/`5V`/`+5V`/`3V3`/`VCC`/`BAT_P` 细走线，支持 **一键铜皮高亮 + 受控自动加粗 + 走线/过孔/同层异网 SMD 焊盘二维 OBB 净距校验**（短路风险秒回滚） |
| **`export-pack` 交付包** | 一键导出嘉立创 **`jlcpcb_bom.csv`**、**`jlcpcb_cpl.csv`** 与自动探测内嵌 **AI 工程变更单 + 方向 9 审图** 的离线 **`signoff_report.html`**（CLI/MCP/Web 全端一致） |

---

## 三、5 块独立官方真板 + Case 5 真 Agent 开放语义挑战实测战绩

套件覆盖 **5 块完全不同的真实硬件电路板（Case 0–4）** 以及 **1 项纯规则引擎无能为力、专考大模型跨网表拓扑追踪与芯片手册公式计算的开放语义改版挑战（Case 5）**，完整报告见 [eval/benchmark_report.md](eval/benchmark_report.md) 与 [docs/ACCEPTANCE_CHECKLIST.md](docs/ACCEPTANCE_CHECKLIST.md)：

| 用例 ID | 真实板卡工程与来源 | 核心演示场景 | 实测结论 & 量化战绩 |
| --- | --- | --- | --- |
| **`case0-tapeout-rescue-autoheal`**（旗舰） | `BREATH-555`（40 器件 / 29 网络 / 299 走线） | 传统 DRC 全绿但暗藏 3 致命逻辑雷 + 4 组阻容扩展库陷阱 | **`PASSED`（实机 `--live`）**：健康分 **`27 → 100`**、致命雷 **`3 → 0`**、SMT 费 **`¥240 → ¥160（省 ¥80）`**、`40/40` 器件 `0.00 mil` 锁死、**`SCH_Drc=0 / PCB_Drc=0`** |
| **`case1-ra6e2-mcu-devboard`**（官方板） | **立创·地奇星 RA6E2 开发板**（`easyeda-viewer/samples/RA6E2-eprj3`，35 物理器件 / 485 走线） | 从多板+仿真目录精准识别主 PCB1，归一化中文「基础库/扩展库」及 U1 多 Part 去重并降本自愈 | **`PASSED`**：健康分 **`87 → 100`**，原地将 `C77020`/`C14445`/`C882568`/`C60490` 平替为 0402 Basic Part，SMT 费 **`¥240 → ¥160（立省 ¥80）`**，`35/35` 零偏移 |
| **`case2-official-eprj3-rollback`**（官方板） | **官方 `.eprj3` 标准参考板**（`easyeda-eprj3-format/example/eprj3-example`，3 页原理图 + PCB1 + 拼板） | 强行移动 `L1` `+45 mil` 并缩窄板框 `-120 mil` | **`ROLLED_BACK`**：写入桌面端前拦截触发事务回滚，全目录 `8` 份文件 **`SHA-256` 100% 逐字节一致** |
| **`case3-kicad-migrated-audit`**（官方板） | **官方 KiCad 迁移工程**（`kicad-to-easyeda-eprj3`，Board1 + CBB1 复用模块） | 多板主 PCB 识别、1-hop 隔离审计、未绑定立创料号体检与格式误差零新增门禁 | **`PASSED`**：健康分 `95/100`，1-hop 精确收敛至 `['C1', 'R2']`，基线格式门禁零新增误差 |
| **`case4-4layer-294part-audit`**（官方大板） | **4 层 LED 矩阵胸牌**（`using-easyeda-cli-to-design-pcb-with-ai`，**294 原理图器件 / 295 真实 PCB 封装 / 2475 走线 / 380 真实过孔**，自动剔除 2,520 条空体删除占位） | 零报错解析 CRLF 编码 4 层板，切割 1-hop 子图并盘点供应链成本 | **`PASSED`**：健康分 `95/100`（`0 CRITICAL`），收敛至 `['J1', 'R1']` 并冻结 `294` 项 PCB 位置，定位 `256` 颗高频扩展库 `LED (C130719)` |
| **`case5-agent-semantic-eco`**（真 Agent 专属） | `BREATH-555` 健康基线板（仅给芯片锚点 `U1, U3`，不透露阻容位号） | 适配 300mAh 电芯将 `TP4056` 充电电流调至 `~250mA`，并将 `TLC555` 呼吸周期从 `~3.0s` 缩短至 `~1.4s` | **规则引擎 `RULE_LIMIT` vs 四大模型全部 `PASSED`**：AI 自主调用 `6~7` 次工具追出 `R3`/`C5`，按手册公式选出 `0603` `4.7kΩ (C23162, 255mA)` 与 `10uF (C19702, 1.39s)`，`40` 颗器件 `0.00 mil` 零漂移 |

> **压测彩蛋（本地直开 93 MB 主板）**：仓库附带 [`scripts/fetch_h610_stress_board.py`](scripts/fetch_h610_stress_board.py)，可一键拉取官方 `H610-eprj3` 电脑主板完整版（20+ 页原理图 + `35 MB` 主板 PCB）并在 Web Studio 左上角切换弹层直接加载。

---

## 四、Web Studio v2.7 双脑工作台、交互式电路顾问与 10 工具 MCP

Web Studio v2.7 融合 **`easyeda-viewer` v0.7.15 离线双视口（官方图纸与物理仿真均支持基线/改版后切换对比与 BOM 同步）**、**HiDPI 物理仿真 PCB（支持点击网络高亮铜皮）**、**PCB 细电源线自动加粗与焊盘净距闭环**、**5 工具交互式硬件电路顾问问答 (`ask`)**、**方向 9 AI 深度审图（含核心 IC 直连阻容上下文）** 与 **AI 推导链 / 多轮工具轨迹面板**：

```powershell
# 1. 克隆仓库并同步依赖（Python >= 3.11, 已实测 3.13）
git clone https://github.com/aidileide/eprj3-eco-pilot.git
cd eprj3-eco-pilot
uv sync --extra dev

# 2. 对任意 .eprj3 工程运行 10 项逻辑排雷 + 5 项 PCB DFM + 导出交付包
uv run eco-pilot signoff examples/case0-tapeout-rescue-autoheal/buggy_board
uv run eco-pilot dfm examples/case4-4layer-294part-audit/board
uv run eco-pilot export-pack examples/case1-ra6e2-mcu-devboard/board --out-dir runs/export_pack

# 3. 测通大模型、运行交互式电路问答与真 AI Agent 受控改版
uv run eco-pilot llm-test --provider deepseek
uv run eco-pilot ask examples/case1-ra6e2-mcu-devboard/board -q "请检查 +5V 网络最小线宽以及 U1 连接" --provider deepseek
uv run eco-pilot eco examples/case0-tapeout-rescue-autoheal/buggy_board --provider deepseek --instruction "投产前排雷与基础库省钱自愈" --live

# 4. 启动 Web Studio v2.7 可视化工作台（自动打开 http://127.0.0.1:8765）
uv run eco-pilot studio --port 8765

# 5. 运行全部自动化单测（含真 Agent 工具探索、底层/多边形焊盘净距回滚、全封装族防错配、GBK/MCP/安全边界与 Web API）
uv run pytest -v

# 6. 运行多模型同一版本同样例横向评测脚本（自动读取本机 .env）
uv run python eval/run_benchmark.py --providers auto
```

### 4.1 套餐用户零 API 挂载：接入 DeepSeek Harness / Claude Code / Antigravity（10 工具 MCP）

如果你日常用的是 **DeepSeek Harness (DSH)**、Hermes、Claude Code、Codex、Trae、Antigravity 或即将开放的嘉立创官方专用 Agent（不需要单独买 API Key），只需运行：

```powershell
uv run eco-pilot mcp-config
```

将输出的 `mcpServers` JSON（默认注入 `PYTHONUTF8=1` 兼容中文 Windows，也可在 Web Studio 右上角 `⚙` 一键复制）粘贴进宿主即可——**你的 Harness 订阅模型就是大脑，自动调用以下 9 项受物理锁保护的 `.eprj3` 专业工具**：
- `list_benchmark_cases` · `signoff_eprj3` · `inspect_eprj3_bom_cost` · `compute_eco_impact` · `inspect_net_topology` · `analyze_voltage_divider` · `ask_eprj3_question` · `run_safe_eco` · `export_jlcpcb_pack` · `doctor_lceda`

搭配 [`skills/eprj3-eco-pilot/SKILL.md`](skills/eprj3-eco-pilot/SKILL.md) 使用效果更佳。仓库同时配置了 [`.github/workflows/ci.yml`](.github/workflows/ci.yml)，在无桌面客户端的 Ubuntu CI 中自动降级运行全套 `pytest` + RA6E2 真板 `ci-gate` 质量门禁。

### 4.2 多模型与中转站 `.env` 配置方法

使用本机环境变量配置服务。快捷启动默认不加载 `.env`。仓库提供可选配置模板，源码交接包不含本地配置文件。
- 支持独立官网 Key（如 `DEEPSEEK_API_KEY`）；
- **本机网关方案**：若已有 ChatGPT / Codex 订阅但没有 OpenAI 充值额度，可用本机订阅转发网关（如 `magpie web --gateway`，默认 `http://127.0.0.1:3425/v1`）填入 `.env`：`OPENAI_API_KEY=magpie`、`OPENAI_BASE_URL=http://127.0.0.1:3425/v1`、`OPENAI_MODEL=<网关 /v1/models 实际返回的模型 ID>`，即可把 GPT 系拉进同一套 4-Agent 流水线。
- Windows 上若系统 `NO_PROXY` 形如 `localhost,127.0.0.1,::1,[::1]`，httpx 会把 `[::1]` 当 URL 解析并直接抛 `InvalidURL("Invalid port: ':1]'")`；`UnifiedLLMClient` 已内置 `sanitize_no_proxy()` 自动清洗，无需改系统设置。
- `.env` 解析已改为幂等：首次加载成功后记住来源路径，避免子进程或测试在显式加载某份 `.env` 之后，又被工作目录里的另一份 `.env` 覆写进程环境。
- 也原生支持 **单个中转站同时驱动多家模型**：填写 `RELAY_BASE_URL`、`RELAY_API_KEY` 与 `RELAY_PROVIDERS=openai,anthropic-compat`（自动免除 Claude `response_format` 报错，并自动清洗 `<think>` 思维链与围栏 JSON）。

---

## 五、模型服务与历史评测

- **统一 OpenAI-compatible 接入**（`src/eprj3_eco_pilot/llm_client.py`）：内置 OpenAI、Anthropic-compat、Google Gemini、DeepSeek、阿里云百炼 Qwen、智谱 GLM、Kimi、Doubao、MiniMax、讯飞星火、硅基流动、**xAI Grok**、SCNet 与本地 Ollama；Web Studio 将其优雅收纳于右上角 `⚙` 设置抽屉，支持填写自定义 OpenAI 兼容接口（仅当前会话内存使用）。
- **历史评测汇总**（[eval/benchmark_report.md](eval/benchmark_report.md)，`2026-12-06 00:12` 本机实测，共检查 `14` 个引擎，覆盖 `6` 个标准用例）：
  - `deterministic` 确定性硬件基线（`rule-engine-v1`）：**`5/6`**（平均 `21,246 ms`；固定规则与回滚 5/5 通过，在开放语义公式计算 Case 5 如实记录能力边界 `RULE_LIMIT`）；
  - `deepseek`（官方 `deepseek-chat`，真实 API）：**`6/6 PASSED`**（平均 `39,916 ms`，Token `132,663 / 25,742`，真实自主工具调用 **`15` 次**）；
  - `anthropic-compat`（OpenAI 兼容网关，`claude-sonnet-4-5`）：**`6/6 PASSED`**（平均 `132,978 ms`，Token `335,667 / 89,586`，真实自主工具调用 **`10` 次**）；
  - `openai`（本机订阅转发网关，`codex/gpt-6.2-sol`）：**`6/6 PASSED`**（平均 `171,136 ms`，Token `260,249 / 15,369`，真实自主工具调用 **`18` 次**）；
  - `grok`（OpenAI 兼容网关，`grok-4.7`）：**`6/6 PASSED`**（平均 `297,035 ms`，Token `101,121 / 20,634`，真实自主工具调用 **`17` 次**）；
  - 上述 **4 家外部真大模型**在零标准答案喂入下全部拿下 **`6/6` 满分**（含纯规则引擎无法解决的 Case 5 跨网表公式计算改版），且全部 **5 套引擎**在 `case2-official-eprj3-rollback` 上均命中 `ROLLED_BACK` 与 `SHA-256` 100% 一致；
  - 其余 **`9` 家**内置外部模型引擎（`gemini`、`qwen`、`glm`、`kimi`、`doubao`、`minimax`、`spark`、`siliconflow` 及未启动的本地 `ollama`）因当前机未注入对应有效 API Key 或端点未启动，严格按不虚报原则在总表中标注为 **`SKIPPED`**。

### 5.1 真 AI Agent 核心机制与多模型工程加固总结

1. **剥离标准答案逼迫真自主探索**：首轮上下文仅提供高阶现象线索（不含 `suggested_fixes` 与全量料表），大模型必须自主发起多轮 Tool-Calling 查器件焊盘、追信号网表、按公式算参数并检索匹配封装的 `Basic Part`。
2. **全封装族零错配、断网防幻觉与非法目标拦截闭环**：`HardwareAuditorAgent` 覆盖英制贴片阻容（`0201`~`2512`）及 `SOT/SOIC/ESOP/TSSOP/QFN/LQFP/TO/DO-214/SOD/DIP` 等 IC 封装族，严格拦截跨类替换（如 `0603→SOT-223`）、断网编造假料号（仅豁免原 BOM 既有料号）与不存在位号/网络静默回退；触发违例立即执行 `SnapshotManager` 字节回滚并将结构化报错回传模型执行第 2 轮自主反思修正。
3. **Windows 代理清洗、Claude 兼容与瞬态网络退避**：`sanitize_no_proxy()` 自动剔除 Windows `NO_PROXY` 中使 `httpx` 崩溃的 `[::1]`；为 Claude 自动跳过 `response_format` 并配置 `max_tokens=4096` + 截断 JSON 自修复重试；对瞬态 TLS 超时及 HTTP `429/502/503/504` 自动退避重试并脱敏第三方端点 URL。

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
├── pyproject.toml                                   # v2.7.0 配置与依赖
├── Start-Studio.cmd                                 # Windows 本地工作台入口
├── .github/workflows/ci.yml                         # GitHub Actions 无桌面降级 CI + 硬件门禁
├── skills/eprj3-eco-pilot/SKILL.md                  # 跨 Agent / Harness 开源 Skill 说明 (v2.7)
├── docs/
│   ├── assets/                                      # Web Studio 实机运行高清界面图
│   ├── PROPOSAL_FORM.md                             # 官网【报名立项】/【提交作品】两阶段指南 (v2.7)
│   └── ACCEPTANCE_CHECKLIST.md                      # 量化目标验收表 (v2.7)
├── scripts/
│   └── fetch_h610_stress_board.py                   # 一键拉取官方 93 MB H610 电脑主板压测脚本
├── examples/
│   ├── _fixtures/breath555-clean/                   # BREATH-555 无缺陷基线夹具
│   ├── case0-tapeout-rescue-autoheal/               # Case 0: BREATH-555 排雷 + 省钱急救至 100 分
│   ├── case1-ra6e2-mcu-devboard/                    # Case 1: 立创·地奇星 RA6E2 官方开发板自愈降本
│   ├── case2-official-eprj3-rollback/               # Case 2: 官方 eprj3-example 越界回滚 (SHA-256 100%)
│   ├── case3-kicad-migrated-audit/                  # Case 3: 官方 KiCad 迁移工程审计与缺料定位
│   ├── case4-4layer-294part-audit/                  # Case 4: 294 器件 4 层矩阵胸牌体检与审计
│   ├── case5-agent-semantic-eco/                    # Case 5: 跨网表公式计算开放语义改版 (真 Agent 专属)
│   └── case1-blink-baseline/                        # 基础解析与快照单测夹具
├── eval/                                            # 13 厂商 + 确定性基线评测脚本与报告
├── src/eprj3_eco_pilot/
│   ├── parser.py                                    # 多板主图筛选、仿真过滤与无损容器 round-trip 引擎
│   ├── signoff.py                                   # 10 项投产电路排雷 + SMT 基础库降本自愈引擎
│   ├── pcb_dfm.py                                   # 5 项嘉立创 PCB DFM 体检 + 二维欧氏铜皮边缘净距校验
│   ├── export_pack.py                               # 嘉立创 SMT BOM/CPL CSV 与内嵌 AI ECO 变更单 HTML 签核报告
│   ├── mcp_server.py                                # 标准 JSON-RPC 2.0 over stdio MCP Server (10 工具)
│   ├── llm_client.py                                # 多厂商 + 中转站映射 + Tool-Calling + AI 语义审图
│   ├── graph.py                                     # 连通子图、物理约束锁与中英文库别 BOM 审计
│   ├── agents/                                      # 4-Agent 引擎（含三级 LCSC 核验、铜皮加粗闭环与电路顾问问答）
│   └── web/
│       ├── pcb_geometry.py                          # .epcb2 真实封装焊盘、钻孔/槽孔、丝印与层数几何提取
│       ├── server.py                                # FastAPI v2.7（电路问答/参数校验400/AI审图/MCP配置/导出/SSE）
│       └── static/
│           ├── index.html                           # 桌面级 CAD 双脑监控台 v2.7（全视口基线对比/铜皮高亮/AI问答）
│           └── vendor/easyeda-viewer.html           # 官方 easyeda-viewer v0.7.15 (Apache-2.0)
└── tests/                                           # 89 项完整自动化单测（含核心几何/阻容解析/Agent鲁棒性/GBK/MCP/Web安全与并发竞态）
```
