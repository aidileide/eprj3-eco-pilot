# EPRJ3-ECO-Pilot v1.0

> **#嘉立创EDA AI生态热身赛**（AI Agent 赛道）  
> 面向嘉立创EDA专业版 `.eprj3` 工程与 `lceda-pro` CLI 的 **4-Agent 协作硬件增量改版（ECO）与实时可视化回归测试平台**

---

## 一、核心定位：解决 80% 真实硬件工程痛点

真实硬件研发中，绝大多数AI需求并非从零生成一块玩具板，而是**工程改版（ECO, Engineering Change Order）**：例如调整充电芯片恒流编程电阻、局部替换兼容器件、审校多层板扩展库贴片成本，并在**不破坏既定机械板框、连接器开窗与核心布线**的前提下通过严格 DRC 验收。

**EPRJ3-ECO-Pilot v1.0** 深度结合嘉立创 `.eprj3` 纯文本多层结构与 `lceda-pro`（实测 `v4.1.123`）客户端 CLI 能力，打造了 **4-Agent 协作流水线 + FastAPI Web Studio 交互监控台 + 桌面嘉立创EDA双界面联动**：

```mermaid
flowchart LR
    U["Web Studio / CLI<br/>自然语言改版需求"] --> A1["1. TopologyImpactAgent<br/>解析 .eprj3 / 电源轨隔离 / BOM 审计"]
    A1 --> A2["2. EcoPlannerAgent<br/>12 厂商抽象 / 立创 C 编号实时核验"]
    A2 --> A3["3. ExecutionBridgeAgent<br/>事务快照 / 增量补丁 / format validate"]
    A3 -->|"开启 --live"| EDA["桌面嘉立创EDA专业版<br/>SCH_Drc -> importChanges -> PCB_Drc"]
    EDA --> A4["4. HardwareAuditorAgent<br/>物理锁回归 / BAT_N 隔离 / 三端 Diff"]
    A3 -->|"仅 CLI 门禁"| A4
    A4 -->|"全项通过"| PASS["签发 ECO Diff 报告<br/>0.00 mil 零偏移"]
    A4 -->|"违规 / 越界"| RB["SnapshotManager 自动回滚<br/>SHA-256 100% 字节级复原"]
```

---

## 二、四大核心亮点与能力清单

1. **4-Agent 职责边界与可观测 SSE 事件流**
   - `TopologyImpactAgent`：无损解析 CRLF/LF `.eprj3` / `.esch2` / `.epcb2` / `.epan2` 容器及嵌入式 `DEVICE` 与占位符属性；依托 `NetworkX` 切割 `k-hop` 最小影响子图，自动屏蔽 `GND` / `VCC` / `VBUS` / `3V3` / `5V` 等全局电源轨蔓延，生成安全区约束锁并执行 JLCPCB 基础库/扩展库 BOM 成本审计。
   - `EcoPlannerAgent`：支持确定性硬件规则引擎及 `12` 家主流大模型（OpenAI / Anthropic-compat / Gemini / DeepSeek / Qwen / GLM / Kimi / Doubao / MiniMax / Spark / SiliconFlow / Ollama）；联动 `lceda-pro` 客户端通过 `eda.lib_Device.getByLcscIds` 实时核验立创料号、基础库属性与 3D 模型。
   - `ExecutionBridgeAgent`：全流程前建立事务快照与全文件 `SHA-256` 基线；写入 `.esch2`/`.epcb2` 增量变更后运行官方 `lceda-pro format validate`（严格对比基线与宽容 0 误），并在 `--live` 模式下自动处理同路径锁互斥、唤起可见桌面端完成 `SCH_Drc` -> 同步导入 PCB -> 铺铜重建 -> `PCB_Drc` 闭环并保持窗口前台可见。
   - `HardwareAuditorAgent`：复核物理约束锁（默认容差 `<= 0.001 mil`）、锂电负端 `BAT_N` 与系统 `GND` 电气隔离、单引脚悬空网络扫描与三端硬件 Diff；任何违规立即触发原子回滚并用 `SHA-256` 逐字节校验复原。
2. **交互式 Web Studio（零构建 FastAPI + 原生 SVG）**
   - **2D PCB 约束锁实时视图**：准确映射 EasyEDA Y 轴向上坐标系，单路径分层绘制上千根铜线与过孔；用珊瑚红（锚点）、琥珀黄（1-hop 受波及）、青绿（冻结安全区）染色；支持点击任意器件实时重算影响子图与冻结计数。
   - **1-hop 拓扑隔离图与 4-Agent SSE 直播**：实时点亮四阶段 Agent 卡片与事件时间线，内置「审计与 Diff」「BOM 供应链」「12 厂商评测」三页签及顶栏一键「置顶桌面嘉立创EDA」按钮。

---

## 三、三大工业级基准用例与实测结论

以下指标均来自本仓库目录实测跑通（见 `runs/live_verification/cases_summary.json`）：

| 用例 ID | 真实工程规模 | 改版 / 审计任务 | 实测状态 & 关键指标 |
| --- | --- | --- | --- |
| **`case1-breath555-charge-eco`** | `BREATH-555`（40 器件 / 29 网络 / 299 走线 / 16 过孔） | 将 TP4056 限流编程电阻 `R3` 从 `3kΩ (C4211)` 原地换为 `4.7kΩ` 基础库 `(C23162)` | **`PASSED`** · 锁定 `38` 颗安全区器件 `0.00 mil` 偏移、`lceda_live` 查库通过、`SCH_Drc=0`、`PCB_Drc=0`、`BAT_N(5脚)` 与 `GND(32脚)` 严格隔离 |
| **`case2-breath555-unsafe-rollback`** | `BREATH-555` 结构破坏边界注入 | 强行向右移动 `J1` 连接器 `+45 mil` 并缩窄板框宽度 `-120 mil` | **`ROLLED_BACK`** · 在破坏性下发客户端前拦截违例，自动回滚全部 3 份核心工程文件且 **`SHA-256` 100% 字节一致复原** |
| **`case3-4layer-294part-audit`** | `prompt-badge-4layer`（**294 原理图器件 / 301 PCB 封装 / 74 网络 / 2475 走线 / 2900 过孔**） | 零报错解析大型 4 层矩阵板；以 `R1` 为起点切割 `1-hop` 子图并盘点 BOM 供应链 | **`PASSED`** · `1-hop` 收敛至 `['J1', 'R1']`，锁定 `300` 项 PCB 位姿；精准揪出 `LED1..LED99` 等 `256` 颗重复扩展库器件 `(C130719)` |

---

## 四、快速安装与双界面体验

### 环境要求
- Windows 10 / 11 + 嘉立创EDA专业版客户端（实测 `v4.1.123`）
- Python `>= 3.11` 与 `uv`

### 常用命令

```powershell
# 1. 进入独立工程目录并同步依赖（含 FastAPI / Uvicorn）
cd g:\pythoncharm\gemini\jlc-ai-eda-project\eprj3-eco-pilot
uv sync --python 3.13 --extra dev

# 2. 检查本机嘉立创EDA CLI 连接状态
uv run eco-pilot doctor

# 3. 离线运行三大工业级基准回归用例（可加 --live 联动桌面嘉立创EDA客户端）
uv run eco-pilot run-cases --out-dir runs/cases
uv run eco-pilot run-cases --live --out-dir runs/live_verification

# 4. 启动交互式 Web Studio（自动打开浏览器可视化工作台）
uv run eco-pilot studio --port 8765

# 5. 运行全部 16 项自动化单元测试与 Web API 集成测试
uv run pytest -v

# 6. 运行多模型评测脚本（自动探测已配置 API Key，绝不伪造未配置厂商成绩）
uv run python eval/run_benchmark.py --providers auto
```

---

## 五、12 厂商多模型适配说明

通过 `src/eprj3_eco_pilot/llm_client.py` 与 `eval/run_benchmark.py` 统一接入 **OpenAI-compatible** 结构化 JSON 规划接口，内置 OpenAI、Anthropic-compat、Google Gemini、DeepSeek、阿里云百炼 Qwen、智谱 GLM、Kimi、火山引擎 Doubao、MiniMax、讯飞星火、硅基流动与本地 Ollama。当前仓库中：
- `deterministic` 确定性硬件基线实测通过 **`3/3` 工业级用例**（平均耗时 `9,692 ms`）；
- 12 家外部模型适配器均已接入评测矩阵，待用户导出对应环境变量（如 `DEEPSEEK_API_KEY`、`DASHSCOPE_API_KEY` 等）后即可用完全相同的 `run_benchmark.py --providers auto` 命令一键复测对比，未配置密钥时如实标记 `SKIPPED`。

---

## 六、项目目录结构

```text
eprj3-eco-pilot/
├── README.md                                  # 项目说明（含 #嘉立创EDA AI生态热身赛）
├── pyproject.toml                             # 项目元信息、FastAPI/Typer/NetworkX 依赖
├── docs/
│   ├── PROPOSAL_FORM.md                       # 比赛立项填报材料
│   └── ACCEPTANCE_CHECKLIST.md                # 量化目标验收清单
├── examples/
│   ├── case1-blink-baseline/                  # 快速基线工程（单元测试用）
│   ├── case1-breath555-charge-eco/            # Case 1: 40 器件 555 呼吸灯充电改版工程
│   ├── case2-breath555-unsafe-rollback/       # Case 2: 越界移位与缩板框回滚用例
│   └── case3-4layer-294part-audit/            # Case 3: 294 器件 4 层矩阵胸牌工程
├── eval/
│   ├── run_benchmark.py                       # 多模型与确定性基线评测脚本
│   ├── benchmark_report.md                    # 最新实测 Markdown 评测报告
│   └── benchmark_results.json                 # 结构化评测结果 JSON
├── src/eprj3_eco_pilot/
│   ├── agents/                                # Topology / Planner / Executor / Auditor / Orchestrator
│   ├── web/                                   # FastAPI Studio 服务端与原生 SVG 前端页面
│   ├── cases.py                               # 用例扫描与自动化期望验证引擎
│   ├── cli.py / cli_bridge.py                 # eco-pilot CLI 与 lceda-pro 桥接层
│   ├── parser.py / graph.py / diff.py         # .eprj3 容器读写、影响子图、BOM 审计与 Diff
│   ├── snapshot.py / llm_client.py / models.py
└── tests/                                     # 16 项覆盖解析/图/锁/4-Agent/Web API 集成测试
```
