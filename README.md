# EPRJ3-ECO-Pilot v2.0

> **#嘉立创EDA AI生态热身赛**（AI Agent 赛道）  
> **嘉立创 `.eprj3` 投产前「排雷 + SMT 省钱 + 受控改版」全自动自愈 Agent 平台**

---

## 一、核心痛点：为什么画完通过 DRC，打板还是容易“翻车 + 冤枉花钱”？

传统 EDA 自带 ERC/DRC 只检查“有没有飞线、线距够不够”，对下面两类让无数硬件工程师损失打板时间和贴片费的问题**默认全部 0 报错绿灯放行**：
1. **通电翻车级“隐蔽逻辑雷”**：Type-C CC 脚误接 `10kΩ` 或忘接 `5.1kΩ`（插 C-to-C 线没 5V 输出）、TP4056 `PROG` 电阻过小导致 `>3A` 过充发热、`BAT_N` 与 `GND` 短路使锂电保护失效、LED 限流电阻过小烧灯、I2C 缺上拉、晶振负载电容不对称、芯片少 `100nF` 去耦等。
2. **嘉立创 SMT 贴片“隐性扩展库溢价”**：原理图随手放置 `RC0603` / `CL10B` 等扩展库阻容，每多 `1` 种料号就白交 **¥20 SMT 扩展换料费**，整板多花上百元，而立创其实就有同封装、同精度 `Basic Part` 可无损平替。
3. **改版怕“改一处毁整板”**：一旦动用通用 AI 重生成工程，原有已对齐外壳的机械板框（`BOARD_OUTLINE`）、Type-C 开窗和既有走线极易被破坏。

**EPRJ3-ECO-Pilot v2.0** 依托嘉立创 `.eprj3` 纯文本文件夹架构与 `lceda-pro`（实测 `v4.1.123`）客户端 CLI，打造了 **「10 项投产排雷体检 + 立创基础库自动省钱 + 全板约束锁保护 + 4-Agent 原地自愈 + 实机客户端 DRC 闭环 + 字节级自动回滚 + Web Studio 2.0 监控台」**：

```mermaid
flowchart LR
    U["Web Studio v2.0 / CLI<br/>导入 .eprj3 或自然语言改版"] --> A1["1. TopologyImpactAgent<br/>10 项排雷体检 + 电源轨隔离 + 全锁锁定"]
    A1 --> A2["2. EcoPlannerAgent<br/>逻辑自愈 + SMT 基础库平替 + lceda 实时查库"]
    A2 --> A3["3. ExecutionBridgeAgent<br/>事务快照 + 增量写回 + format validate"]
    A3 -->|"--live 联动桌面"| EDA["桌面嘉立创EDA专业版<br/>SCH_Drc -> 同步PCB -> 铺铜 -> PCB_Drc"]
    EDA --> A4["4. HardwareAuditorAgent<br/>健康分复验 + 三端 Diff + BAT_N 隔离审计"]
    A3 -->|"仅 CLI 校验"| A4
    A4 -->|"全项通过"| PASS["健康分升至 100/100<br/>省 ¥XX · 0.00 mil 零漂移"]
    A4 -->|"锁违例 / 格式异常"| RB["SnapshotManager 自动回滚<br/>SHA-256 100% 字节级复原"]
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
| `SIGNOFF-10` | **SMT 扩展库平替** | 扫描阻容扩展库料号（`RC0603` / `CL10B` 等） | 同封装同规格自动替换为实测 `Basic Part`，**每组直省 ¥20** |

---

## 三、四大工业级基准用例与最新实测结果

以下结果全部来自本仓库真实跑通记录（最新日志见 `runs/live_v2_verification/cases_summary.json`）：

| 用例 ID | 真实工程 | 核心演示场景 | 实测结论 & 量化战绩 |
| --- | --- | --- | --- |
| **`case0-tapeout-rescue-autoheal`（旗舰）** | `BREATH-555` 带雷版（40 器件 / 29 网络 / 299 走线） | 传统 DRC 全绿但暗藏 3 个致命逻辑雷 + 4 组阻容扩展库陷阱 | **`PASSED`（实机 `--live`）**：健康分 **`27 → 100`**、致命雷 **`3 → 0`**、SMT 换料费 **`¥240 → ¥160（立省 ¥80）`**、`40/40` 器件 `0.00 mil` 锁死、`lceda_live` 查库通过、**`SCH_Drc=0 / PCB_Drc=0`** |
| **`case1-breath555-charge-eco`** | `BREATH-555` 标准版（40 器件） | 将 `TP4056 PROG` 电阻 `R3` 从 `3kΩ (C4211)` 定向换为 `4.7kΩ (C23162)` | **`PASSED`**：健康分 `100 → 100`，`40` 颗器件零漂移、`BAT_N(5脚)` 与 `GND(32脚)` 严格隔离 |
| **`case2-breath555-unsafe-rollback`** | `BREATH-555` 越界改版注入 | 强行移动连接器 `J1` `+45 mil` 并缩窄板框 `-120 mil` | **`ROLLED_BACK`**：写入前阻断并自动回滚全部 `3` 份工程文件，**`SHA-256` 100% 逐字节一致** |
| **`case3-4layer-294part-audit`** | `prompt-badge-4layer`（**294 原理图器件 / 301 PCB 封装 / 74 网络 / 2475 走线 / 2900 过孔**） | 零报错解析 CRLF 编码 4 层板，以 `R1` 为锚点切割 `1-hop` 子图与供应链审计 | **`PASSED`**：健康分 `95/100`（`0 CRITICAL`），收敛至 `['J1', 'R1']` 并冻结 `300` 项 PCB 位置，精准揪出 `256` 颗重复扩展库 `LED (C130719)` |

---

## 四、Web Studio 2.0 交互体验与快速开始

### 启动命令

```powershell
# 1. 进入独立工程目录并同步依赖（Python >= 3.11, 已实测 3.13）
cd g:\pythoncharm\gemini\jlc-ai-eda-project\eprj3-eco-pilot
uv sync --extra dev

# 2. 对任意 .eprj3 工程一键运行 10 项排雷 + SMT 降本扫雷体检
uv run eco-pilot signoff examples/case0-tapeout-rescue-autoheal/buggy_board

# 3. 串联运行全部 4 个工业级用例（加 --live 可在桌面可见嘉立创EDA跑通真机 DRC）
uv run eco-pilot run-cases --out-dir runs/cases
uv run eco-pilot run-cases --live --out-dir runs/live_v2_verification

# 4. 启动 Web Studio 2.0 可视化监控台（自动打开 http://127.0.0.1:8765）
uv run eco-pilot studio --port 8765

# 5. 运行全部 19 项自动化单元测试与 Web API / SSE 测试
uv run pytest -v

# 6. 运行 12 厂商多模型同一版本同样例横向评测脚本（绝不伪造未配置密钥分数）
uv run python eval/run_benchmark.py --providers auto
```

---

## 五、12 家大模型统一抽象与真实评测状态

- **统一 OpenAI-compatible 接入**（`src/eprj3_eco_pilot/llm_client.py`）：内置 OpenAI、Anthropic-compat、Google Gemini、DeepSeek、阿里云百炼 Qwen、智谱 GLM、Kimi、Doubao、MiniMax、讯飞星火、硅基流动与本地 Ollama。
- **当前评测汇总**（`eval/benchmark_report.md`）：
  - `deterministic` 确定性硬件引擎在 **全部 4 个工业级用例实测 `4/4 PASSED`**（平均耗时 `9,155 ms`）；
  - 其余 12 家外部模型引擎因当前机未注入对应 API Key 且本地 Ollama 未启动，严格按不虚报原则标注为 `SKIPPED`；配置对应环境变量后运行同一 `eval/run_benchmark.py --providers auto` 命令即可生成完整 10+ 厂商实测横向对比矩阵。

---

## 六、目录结构

```text
eprj3-eco-pilot/
├── README.md                                        # 项目说明（#嘉立创EDA AI生态热身赛）
├── pyproject.toml                                   # v2.0.0 配置与 FastAPI / Uvicorn / NetworkX 依赖
├── docs/
│   ├── PROPOSAL_FORM.md                             # 官网【报名立项】表单直接复制申报版
│   └── ACCEPTANCE_CHECKLIST.md                      # 量化目标验收表
├── examples/
│   ├── case0-tapeout-rescue-autoheal/               # 旗舰 Case 0: 带 3 致命雷 + 4 组扩展陷阱一键急救至 100 分
│   ├── case1-breath555-charge-eco/                  # Case 1: BREATH-555 充电电流受控调优 (40 器件 0 违例)
│   ├── case2-breath555-unsafe-rollback/             # Case 2: 越界改版自动回滚 (SHA-256 100%)
│   ├── case3-4layer-294part-audit/                  # Case 3: 294 器件 4 层矩阵胸牌体检与审计
│   └── case1-blink-baseline/                        # 单元测试基准工程
├── eval/                                            # 12 厂商 + 确定性基线评测脚本与报告
├── src/eprj3_eco_pilot/
│   ├── signoff.py                                   # 10 项投产电路排雷 + SMT 基础库降本自愈引擎
│   ├── agents/                                      # 4-Agent 协作引擎 (Topology/Planner/Executor/Auditor)
│   ├── web/                                         # Web Studio v2.0 (KPI仪表条 + 2D PCB 故障/省钱标 + SSE)
│   ├── cases.py / cli.py / cli_bridge.py / parser.py / graph.py / diff.py / snapshot.py / llm_client.py / models.py
└── tests/                                           # 19 项完整自动化单测与 SSE 集成测试
```
