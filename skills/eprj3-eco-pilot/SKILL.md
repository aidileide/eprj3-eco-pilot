---
name: eprj3-eco-pilot
description: 嘉立创 .eprj3 投产前「真 AI Agent 电路排雷 + 跨网表公式计算语义改版 + 方向 9 深度审图 + PCB DFM + SMT 基础库省钱 + 交付包导出」开源硬件 Agent Skill，支持 DeepSeek Harness / Claude Code / Antigravity 9-Tool MCP 与 CLI 接入。
---

# EPRJ3-ECO-Pilot Agent Skill (v2.7)

当你需要在 **DeepSeek Harness (DSH)**、Hermes、Claude Code、Codex、Trae、Google Antigravity 或嘉立创专用 Agent 中分析、排雷、省钱优化、跨网表语义改版或导出嘉立创 `.eprj3` 硬件工程时，调用本技能——**宿主自带订阅模型即可充当大脑，无需用户额外再买 API Key**。

## 方式一：标准 MCP Server（推荐持久化挂载到 Harness）

先在本仓库目录运行 `eco-pilot mcp-config` 一键获取本机精确路径配置（默认自动注入 `PYTHONUTF8=1` 兼容中文 Windows）；典型 `mcpServers` 写法如下：

```json
{
  "mcpServers": {
    "eprj3-eco-pilot": {
      "command": "<repo_path>/.venv/Scripts/python.exe",
      "args": ["-m", "eprj3_eco_pilot.cli", "mcp"],
      "env": {
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8"
      }
    }
  }
}
```
*(Linux / macOS 使用 `<repo_path>/.venv/bin/python` 或 `uv run --project <repo_path> eco-pilot mcp`)*

暴露的 **9 个 MCP 工具**：
1. `list_benchmark_cases()`：列出仓库内置的 6 套真实硬件工程与开放语义改版挑战路径、目标与推荐指令。
2. `signoff_eprj3(project_dir)`：10 项电路逻辑排雷（Type-C CC 5.1kΩ、TP4056 PROG、BAT_N 隔离等）+ 5 项 PCB 物理 DFM 检查。
3. `inspect_eprj3_bom_cost(project_dir)`：BOM 审计（兼容中英文「基础库/扩展库」）并定位无损 0402/0603/0805 Basic Part 平替方案。
4. `compute_eco_impact(project_dir, anchors, hops)`：剥离电源轨计算受控影响子图与 `0.001 mil` 约束锁。
5. `inspect_net_topology(project_dir, designators, nets)`：提取指定器件或网络的引脚级焊盘拓扑，辅助 Harness 内大模型开展跨网表公式计算与方向 9 安全裕量推理。
6. `ask_eprj3_question(project_dir, question, provider?)`：只读交互式电路顾问，定量核算电流/周期、检查线宽载流或过压风险（零文件修改）。
7. `run_safe_eco(project_dir, instruction, anchors?, live_eda?, provider?, work_dir?)`：执行 4-Agent 自愈、跨网表改版或受控 PCB 电源走线加粗（支持三级 LCSC 核验、二维铜皮净距 DRC 与 `SHA-256` 字节级回滚）。
8. `export_jlcpcb_pack(project_dir, out_dir, eco_result_path?)`：导出嘉立创标准 `jlcpcb_bom.csv`、`jlcpcb_cpl.csv` 与离线签核 `signoff_report.html`（可选指定 `eco_result_path`，留空时自动探测同工程的 ECO 变更单与 AI 审图结果并内嵌）。
9. `doctor_lceda()`：检查本机 `lceda-pro` CLI 与桌面客户端实时 Bridge 状态。

## 方式二：直接调用 CLI 工作流

```bash
# 1. 运行电路逻辑 + SMT 省钱扫雷 / PCB DFM / 一键导出交付包
uv run eco-pilot signoff <project_dir>
uv run eco-pilot dfm <project_dir>
uv run eco-pilot export-pack <project_dir> --out-dir runs/export_pack

# 2. 用大模型执行真 Agent 自主工具规划 + 自主反思 + AI 语义审图（支持 DeepSeek / 中转站）
uv run eco-pilot llm-test --provider deepseek
uv run eco-pilot eco <project_dir> --provider deepseek --targets R1,R2 --instruction "投产前排雷与基础库省钱自愈" --live

# 3. 输出当前机器的 MCP 挂载配置 / 执行 CI 门禁
uv run eco-pilot mcp-config
uv run eco-pilot ci-gate <project_dir> --fail-on-critical
```

## 安全工作原则
- **绝不直接篡改原工程作为测试区**：批量实验优先使用 `--work-dir` 或 `runs/` 隔离副本。
- **零机械破坏**：保留原有 `BOARD_OUTLINE` 与非目标器件位置，一切越界变更交由 `SnapshotManager` 字节级回滚。
- **实事求是**：若运行环境未安装 `lceda-pro`（如 Linux CI），自动降级为纯本地解析/排雷/DFM 检查并如实标注客户端跳过。
