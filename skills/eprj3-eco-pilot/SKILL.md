---
name: eprj3-eco-pilot
description: 嘉立创 .eprj3 投产前「电路排雷 + PCB DFM + SMT 基础库省钱 + 受控 ECO 改版 + 交付包导出」开源硬件 Agent Skill，支持 CLI 与标准 stdio MCP Server 接入。
---

# EPRJ3-ECO-Pilot Agent Skill

当你需要在任意 AI 编程 Agent（如 Google Antigravity、Claude Code、Codex、Trae、OpenClaw 或嘉立创专用 Agent）中审查、省钱优化、受控修改或导出嘉立创 `.eprj3` 硬件工程时，调用本技能。

## 方式一：标准 MCP Server（推荐持久化挂载）

在宿主 `mcp_config.json` 中配置以下 stdio MCP Server（无需额外 API 密钥）：

```json
{
  "mcpServers": {
    "eprj3-eco-pilot": {
      "command": "uv",
      "args": ["run", "--project", "<repo_path>", "eco-pilot", "mcp"]
    }
  }
}
```

暴露的 6 个 MCP 工具：
1. `signoff_eprj3(project_dir)`：10 项电路逻辑排雷（Type-C CC 5.1kΩ、TP4056 PROG、BAT_N 隔离等）+ 5 项 PCB 物理 DFM 检查。
2. `inspect_eprj3_bom_cost(project_dir)`：BOM 审计（兼容中英文「基础库/扩展库」）并定位无损 0402/0603/0805 Basic Part 平替方案。
3. `compute_eco_impact(project_dir, anchors, hops)`：剥离电源轨计算受控影响子图与 `0.001 mil` 约束锁。
4. `run_safe_eco(project_dir, instruction, anchors, live_eda, provider, work_dir)`：执行 4-Agent 自愈或增量改版，越界或格式退化立即触发 `SHA-256` 字节级自动回滚。
5. `export_jlcpcb_pack(project_dir, out_dir)`：导出嘉立创标准 `jlcpcb_bom.csv`、`jlcpcb_cpl.csv` 与离线签核 `signoff_report.html`。
6. `doctor_lceda()`：检查本机 `lceda-pro` CLI 与桌面客户端实时 Bridge 状态。

## 方式二：直接调用 CLI 工作流

```bash
# 1. 运行电路逻辑 + SMT 省钱扫雷
uv run eco-pilot signoff <project_dir>

# 2. 运行嘉立创 5 项 PCB DFM 物理工艺检查
uv run eco-pilot dfm <project_dir>

# 3. 执行投产自愈或局部受控 ECO（--live 联动桌面端 SCH_Drc / PCB_Drc）
uv run eco-pilot eco <project_dir> --targets R1,R2 --instruction "投产前排雷与基础库省钱自愈" --live

# 4. 生成嘉立创下单交付包（BOM CSV + CPL CSV + 单文件 HTML 签核报告）
uv run eco-pilot export-pack <project_dir> --out-dir runs/export_pack

# 5. GitHub Actions / PR 硬件质量门禁（有 CRITICAL 时以退出码 2 阻断）
uv run eco-pilot ci-gate <project_dir> --fail-on-critical
```

## 安全工作原则
- **绝不直接篡改原工程作为测试区**：批量实验优先使用 `--work-dir` 或 `runs/` 隔离副本。
- **零机械破坏**：保留原有 `BOARD_OUTLINE` 与非目标器件位置，一切越界变更交由 `SnapshotManager` 字节级回滚。
- **实事求是**：若运行环境未安装 `lceda-pro`（如 Linux CI），自动降级为纯本地解析/排雷/DFM 检查并如实标注客户端跳过。
