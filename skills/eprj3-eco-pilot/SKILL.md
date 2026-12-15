---
name: eprj3-eco-pilot
description: 在嘉立创 EDA 的 .eprj3 工程中核对器件、网表、BOM、PCB、开关电源反馈、检流热功耗与约束，试算分压或 ADC 采样条件，使用工作副本执行改版、复核回滚证据、导出交付文件。支持 CLI 和 16 个 stdio MCP 工具。
---

# EPRJ3-ECO-Pilot Agent Skill (v3.0)

> **公开主线调用说明。** 主线版本 `v3.0`（包内兼容 API 版本号沿用 `2.7.0`），提供 **16 个 stdio MCP 工具**；使用时以当前宿主的 `tools/list` 及每项 `inputSchema` 为准。

## 方式一：标准 MCP Server

在仓库根目录运行以下命令。需安装 uv 和 Python 3.11 或更高版本。

```powershell
$env:ECO_NO_DOTENV='1'
uv sync --locked --extra dev
uv run --no-sync eco-pilot mcp-config
```

把输出的 `mcpServers` 配置加入宿主。若宿主独立启动进程，请在服务配置 `env` 里保留 UTF-8 设置，并添加 `"ECO_NO_DOTENV": "1"`。重载后确认发现下列 **16 个 MCP 工具**：

| 工具 | 何时使用 |
| --- | --- |
| `list_benchmark_cases` | 列出内置 8 项任务（覆盖 7 种独立设计，含 2 块自研 4 层 0-DRC 工业板） |
| `doctor_lceda` | 检查本机嘉立创专业版 CLI (`lceda-pro`) 与桌面桥接状态 |
| `signoff_eprj3` | 运行 13 大投产排雷规则（含高压耐压、Buck 反馈、CAN/RS-485 终端、检流热耗、双电源域倒灌）及 5 项 PCB DFM 体检 |
| `inspect_eprj3_bom_cost` | 核对物料、原理图与 PCB 位号差异、扩展库换料候选与费用假设 |
| `compute_eco_impact` | 用锚点位号与跳数计算 1-hop 受影响子图与 0.001 mil 位置约束锁 |
| `inspect_net_topology` | 查询指定网络或器件的焊盘连接，跟踪疑点 |
| `discover_dividers` | 从已有工程中筛选分压候选，检查未建模支路 |
| `analyze_voltage_divider` | 按标称值分析独立双电阻空载分压 |
| `plan_divider_dc` | 按负载、输入范围和阻值公差核对直流工作点 |
| `plan_adc_sampling` | 核对 ADC 采集时间及半 LSB 采样残差 |
| `plan_adc_clock` | 检查离散时钟档位、偏差与最低速率约束 |
| **`plan_buck_feedback`** | 核算 DC-DC 开关电源反馈分压最坏公差输出并穷举单阻 E24 基础库修正方案 |
| **`plan_current_shunt`** | 核算低阻检流电阻 `I²R` 热功耗降额、后端放大器 ADC 饱和边界与 IPC-2152 载流最小线宽 |
| `ask_eprj3_question` | 结合工程只读回答硬件问题（显式选择外部服务前确认工程可外发） |
| `run_safe_eco` | 在独立工作副本上执行 4-Agent 受控改版与幻觉拦截反思，返回工作目录与审计结果 |
| `export_jlcpcb_pack` | 从选定的工程版本导出嘉立创 BOM CSV、CPL CSV 与离线签核 HTML 报告 |

## 推荐调用顺序

1. 从 `list_benchmark_cases` 获取样例或解析用户工程路径，先调 `signoff_eprj3` 与 `inspect_eprj3_bom_cost` 建立基线。
2. 遇到开关电源反馈、高电流检流或 ADC 分压问题时，优先调用对应的只读物理求解工具（`plan_buck_feedback` / `plan_current_shunt` / `plan_adc_sampling` / `plan_divider_dc`）获取定量边界，严禁拍脑袋编造阻值或料号。
3. 执行改版时调用 `run_safe_eco`，确保 `work_dir` 独立于源工程；涉及封装物理变更（如 `0603 → 2512`）时遵守 `0.001 mil` 物理锁拒绝静默改焊盘，改以工单建议交由工程师复核。
