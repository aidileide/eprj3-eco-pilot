# EPRJ3-ECO-Pilot

> **#嘉立创EDA AI生态热身赛**（AI Agent 赛道）  
> 面向嘉立创EDA专业版 `.eprj3` 工程与 `lceda-pro` CLI 的 **AI 硬件增量改版（ECO）与回归测试 Agent**

---

## 一、为什么做 EPRJ3-ECO-Pilot？（解决什么工程痛点）

在真实硬件研发中，超过 **80% 的工作量发生在工程改版（ECO，Engineering Change Order）**，而不是从零新建一块空白板：例如“把限流电阻调为 1k”、“将 Micro-USB 升级为 Type-C 供电”、“在现有最小系统板上扩展一路 I2C 传感器”，或“更换兼容主控”。

现有通用“AI 一句话画板”工具存在三个明显短板：
1. **一改就全盘重生成**：容易破坏工程师已经对齐的机械板框（`BOARD_OUTLINE`）、定位孔、连接器位置和既有走线；
2. **缺乏拓扑影响边界**：电源/地网络（如 `GND`、`VCC`）全板连通，AI 常误把无关器件拉入修改范围；
3. **缺少变更审计与回滚机制**：改版后一旦破坏原有电气连通性或触发格式/DRC 异常，很难原子回退，也缺少清晰的硬件 Diff 报告。

**EPRJ3-ECO-Pilot** 充分利用嘉立创 `.eprj3` 文件夹格式**纯文本、原生 Git 友好、与桌面客户端双向实时同步**的特性，结合 `lceda-pro` CLI，构建了一套“**影响子图分析 → 约束锁定 → 事务快照 → 增量补丁 → 严格格式/DRC 回归 → 三端 ECO Diff 报告 / 异常自动回滚**”的闭环工作流。

---

## 二、系统架构

```mermaid
flowchart LR
    A["自然语言 ECO 需求<br/>与约束锁定清单"] --> B["Python .eprj3 解析器<br/>(sch / pcb / netlist)"]
    B --> C["NetworkX 拓扑图谱<br/>剔除全局电源/地扩散"]
    C --> D["最小影响子图 &<br/>可冻结器件清单"]
    D --> E["事务快照创建<br/>(SnapshotManager)"]
    E --> F["AI Agent 规划与<br/>.eprj3 / lceda-pro 增量变更"]
    F --> G{"严格校验 & 回归<br/>format validate / DRC / 约束锁"}
    G -- "通过" --> H["输出三端 ECO Diff 报告<br/>与回归验收结论"]
    G -- "异常 / 越界 / 违例" --> I["原子回滚至快照原状<br/>输出冲突定位日志"]
```

---

## 三、核心能力（当前版本 `v0.1.0`）

- **纯文本 `.eprj3` 精准解析与无损写回**：严格按行级 `||` 外壳/载荷协议与 `DOCHEAD` 多文档边界解析 `.esch2` / `.epcb2`，支持原地局部属性更新而不破坏嵌入符号/封装库和文档时钟。
- **拓扑影响子图切割（`NetworkX`）**：以焊盘级 `PAD_NET` 和原理图网络构建双向图，自动屏蔽 `GND` / `VCC` / `3V3` / `5V` 等全局供电网造成的全板连通假象，精确划分受影响信号网与可冻结安全区。
- **物理边界与位姿约束锁**：自动比对改版前后的 `BOARD_OUTLINE` 多边形及锁定器件在 PCB 上的 `(x, y, angle, layerId)` 坐标，默认严格容差 `<= 0.001 mil`（`0.00 mil` 零偏移回归）。
- **事务快照与异常自愈回滚**：任何增量修改都在事务快照保护下执行；一旦检测到格式报错或锁定器件被意外移动，立即自动恢复工程目录原状。
- **原生接入 `lceda-pro` CLI 引擎**：自动定位本机嘉立创EDA专业版可执行文件，调用 `doctor`、`mode query`、`format validate`、`open`、`invoke` 完成真实验证与网表/DRC/BOM 联动。
- **统一多模型适配层（12 家主流厂商预设）**：通过标准 OpenAI-compatible 协议内置 OpenAI、Anthropic-compat、Google Gemini、DeepSeek、阿里云百炼 Qwen、智谱 GLM、Moonshot Kimi、火山引擎 Doubao、MiniMax、讯飞星火、硅基流动 SiliconFlow 与本地 Ollama，便于使用同一版本同一组用例开展多模型实测对比。

---

## 四、快速安装与运行指南

### 前置依赖
- **操作系统**：Windows 10 / 11（已实测嘉立创EDA专业版 `v4.1.123` 半离线模式）
- **嘉立创EDA专业版客户端**：建议 `v4.1.118+`，确保已启动客户端窗口
- **Python 环境管理**：`uv`（Python `>= 3.11`）

### 安装步骤

```powershell
# 1. 进入项目根目录并创建独立虚拟环境、安装依赖
cd g:\pythoncharm\gemini\eprj3-eco-pilot
uv sync --python 3.12 --extra dev

# 2. 检查本机嘉立创EDA专业版 Bridge 与运行模式
uv run eco-pilot doctor

# 3. 解析并检查基准工程结构
uv run eco-pilot inspect examples/case1-blink-baseline

# 4. 分析指定器件（如 R1）的拓扑影响子图
uv run eco-pilot impact examples/case1-blink-baseline --targets R1

# 5. 调用官方 lceda-pro format validate 严格校验工程
uv run eco-pilot validate examples/case1-blink-baseline

# 6. 查看内置 12 家大模型厂商配置状态
uv run eco-pilot providers

# 7. 运行全部单元测试与真实 CLI 集成测试
uv run pytest -v
```

---

## 五、目标验收表与 3 个梯度测试案例规划

完整细则见 [目标验收表](docs/ACCEPTANCE_CHECKLIST.md) 与 [官网立项申报表](docs/PROPOSAL_FORM.md)。

| 案例编号 | 工程名称 / 场景 | 测试输入与期望行为 | 预期结果 | 状态 |
| --- | --- | --- | --- | --- |
| **Case 1（基础）** | `case1-blink-baseline`<br>LED 限流电阻增量改版 | 修改 `R1` 阻值/参数，锁定板框与 `J1`/`D1` 坐标 | `format validate` 零错误；`J1`/`D1` 位移 `0.00 mil`；输出准确 ECO Diff | 已内置基准并跑通 |
| **Case 2（主流）** | 555 呼吸灯 / MCU 最小系统局部升级 | 在保留原有板框与核心布局的前提下，增加 Type-C 充电或扩展 I2C 外设模块 | 未变更子电路与机械孔位 100% 保持；三端网表与 DRC 回归通过 | 开发中（M2） |
| **Case 3（压力/异常）** | 越界移动与锁约束冲突注入测试 | 故意触发移动已锁定接插件 `J1` 或改写板框边界 | 事务拦截器报错并 100% 自动回滚工程字节，生成失败根因报告 | 已有单元测试验证 |

---

## 六、目录结构

```text
eprj3-eco-pilot/
├── README.md                        # 本文件（含 #嘉立创EDA AI生态热身赛 话题）
├── pyproject.toml                   # 项目依赖与 eco-pilot CLI 入口
├── docs/
│   ├── PROPOSAL_FORM.md             # 官网【报名立项】表单直接填报版
│   └── ACCEPTANCE_CHECKLIST.md      # 量化目标验收表
├── examples/
│   └── case1-blink-baseline/        # 经 4.1.123 严格校验零错误的真实 .eprj3 基准工程
├── src/eprj3_eco_pilot/
│   ├── models.py                    # Pydantic 数据模型（容器记录、器件、图谱、约束、Diff）
│   ├── parser.py                    # .eprj3 / .esch2 / .epcb2 解析与增量修改写回
│   ├── graph.py                     # 连通图构建、影响子图切割与约束锁检验
│   ├── diff.py                      # 三端硬件 ECO Diff 计算与 Markdown 报告渲染
│   ├── snapshot.py                  # 事务快照与异常自动回滚管理器
│   ├── cli_bridge.py                # 嘉立创EDA CLI (lceda-pro) 桥接封装
│   ├── llm_client.py                # 12 家大模型统一适配接口与评测记录
│   └── cli.py                       # eco-pilot 命令行入口
├── tests/                           # pytest 自动化测试与真实 CLI 集成验证
└── eval/                            # 多模型同一版本同用例 Benchmark 评测目录
```
