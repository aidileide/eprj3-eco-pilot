---
name: eprj3-eco-pilot
description: 在嘉立创 EDA 的 .eprj3 工程中核对器件、网表、BOM、PCB 和约束，试算分压或 ADC 采样条件，使用工作副本执行改版、复核回滚证据、导出交付文件。支持 CLI 和 14 个 stdio MCP 工具。
---

# EPRJ3-ECO-Pilot Agent Skill (v2.7)

> **公开主线调用说明。** 包内兼容版本号沿用 `2.7.0`，提供 14 个 stdio MCP 工具；使用时以当前宿主的 `tools/list` 及每项 `inputSchema` 为准。

## 方式一：标准 MCP Server

在仓库根目录运行以下命令。需安装 uv 和 Python 3.11 或更高版本。初次同步可能需要下载依赖。

```powershell
$env:ECO_NO_DOTENV='1'
uv sync --locked --extra dev
uv run --no-sync eco-pilot mcp-config
```

把输出的 `mcpServers` 配置加入宿主。若宿主独立启动进程，请在它的服务配置 `env` 里保留 UTF-8 设置，并添加 `"ECO_NO_DOTENV": "1"`，以跳过自动读取本地配置文件。重载后确认能发现下列 **14 个 MCP 工具**。生成配置只说明取得启动参数，连接情况以实际握手和工具列表为准。

| 工具 | 何时使用 |
|---|---|
| `list_benchmark_cases` | 列出内置任务、工程位置和目标。六项任务覆盖五种设计 |
| `doctor_lceda` | 检查本机客户端 CLI 与桌面桥接状态 |
| `signoff_eprj3` | 查看电路规则及 PCB DFM 结果。把 `REVIEW` 单列为待确认 |
| `inspect_eprj3_bom_cost` | 核对物料、原理图与 PCB 位号差异、换料候选和费用假设 |
| `compute_eco_impact` | 用锚点位号与跳数估算影响范围和位置约束 |
| `inspect_net_topology` | 查询指定网络或器件的焊盘连接，跟踪疑点 |
| `discover_dividers` | 从已有工程中筛选分压候选，检查未建模支路 |
| `analyze_voltage_divider` | 按标称值分析独立双电阻空载分压 |
| `plan_divider_dc` | 按负载、输入范围和阻值公差核对直流工作点 |
| `plan_adc_sampling` | 核对 ADC 采集时间及采样残差 |
| `plan_adc_clock` | 检查离散时钟档位、偏差与最低速率约束 |
| `ask_eprj3_question` | 结合工程回答问题。显式选择外部服务前确认工程可外发 |
| `run_safe_eco` | 在副本上执行改版，返回实际工作目录与审计结果 |
| `export_jlcpcb_pack` | 从选定的工程版本导出 BOM、CPL 与 HTML 报告 |

### 推荐调用顺序

1. 从 `list_benchmark_cases` 获取样例，或将用户给出的工程目录解析为绝对路径。先用 `signoff_eprj3` 与 `inspect_eprj3_bom_cost` 建立基线。
2. 用 `inspect_net_topology` 和 `compute_eco_impact` 核实待改网络、器件和影响范围。分压与 ADC 试算只在给定模型和参数下成立。遇到证据不足、待确认引脚或 `no_solution` 时，清楚说明缺失条件。
3. 需要改版时调用 `run_safe_eco`。显式传入 `project_dir`、`instruction`、`work_dir`，并选用 `provider="deterministic"`、`live_eda=false` 做本地规则演示。工作目录应新建在源工程之外，两者不得相同或互相包含。宿主的订阅或推理能力不会自动为单独选择的外部模型服务提供凭据。
4. 读取返回的 `work_project_dir`，核实修改清单、约束和回滚结果。副本目录已占用时实际路径可能变化。回滚后以恢复的版本为准。需要导出时将复核过的实际目录传给 `export_jlcpcb_pack` 的 `project_dir`，输出目录另设。

## 方式二：直接调用 CLI 工作流

以下命令接续上面的依赖同步，在同一个 PowerShell 窗口、仓库根目录执行。示例把源工程、副本、报告分开存放。

```powershell
$env:ECO_NO_DOTENV='1'
$source = 'examples/case0-tapeout-rescue-autoheal/buggy_board'
uv run --no-sync eco-pilot signoff "$source"
uv run --no-sync eco-pilot dfm "$source"
uv run --no-sync eco-pilot eco "$source" --provider deterministic --instruction "投产前排雷与基础库省钱自愈" --work-dir runs/skill/case0-work --out-dir runs/skill/case0-report
```

单独演示导出时，下面的命令明确选择 Case 1 原始基线。若要导出刚才的 Case 0 副本，先将工程参数换为上一步实际返回的目录。

```powershell
$env:ECO_NO_DOTENV='1'
uv run --no-sync eco-pilot export-pack examples/case1-ra6e2-mcu-devboard/board --out-dir runs/skill/case1-baseline
```

## 安全工作原则

- 保留原工程备份。CLI `eco` 和 MCP `run_safe_eco` 使用独立工作副本。Python API 对显式传入同一路径的行为不同，调用前检查参数。
- 先查 `verification.code`。若出现 `SYNC_REQUIRED`，请先同步并核对原理图和 PCB，再用工作副本复算。未经设计者确认不能放宽约束或更改固定负载。不要把静态 `PASSED` 当作实机验证通过。
- 模型分析和桌面联动分别按需开启。没有运行桌面端时要注明 DRC 未执行，格式检查也需按实际执行情况记录。
- `SIGNOFF-04` 的 `REVIEW` 需要结合外接上拉、模块资料或总线复用情况确认，单独列出，不计通过。
- 费用默认按每组 20 元、免收 0 组试算。记录单价、免收组数及候选料号，核对封装、额定值和库存后再决定是否换料。
- 区分快照恢复和哈希校验。Case 2 对 8 份结构化工程文件比对 SHA-256，范围为 `.eprj3`、`.esch2`、`.epcb2`、`.epan2`，未覆盖 `.ecfg` 和 `.evar`。
- 对照[工作台复核指南](../../docs/STUDIO_REVIEW.md)和[验收表](../../docs/ACCEPTANCE_CHECKLIST.md)报告本次操作、原始执行状态、任务结论、未执行项与仍需人工确认的风险。
