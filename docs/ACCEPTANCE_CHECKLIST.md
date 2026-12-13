# EPRJ3-ECO-Pilot v2.7 目标验收表

> **历史记录与开发版复验分列。** v2.7 记录日期为 2026-12-07，[多模型报告](../eval/benchmark_report.md)生成于 2026-12-06。以下命令是复验方法，表内历史数字不代表开发分支已重新通过。每次复验应记录版本、环境、命令、退出码与原始产物。

最新复核范围、两块公开样板与复现方法见[交付复核记录](DELIVERY_CHECKS.md)。

## 开始复验

使用 Python 3.11 或更高版本及 uv，在仓库根目录打开 PowerShell。依赖首次同步可能需要下载。以下命令不选择外部模型，也不启用桌面联动。

```powershell
$env:ECO_NO_DOTENV='1'
uv sync --locked --extra dev
uv run --no-sync eco-pilot run-cases --provider deterministic --out-dir runs/recheck/cases
uv run python eval/run_benchmark.py --providers deterministic --json-out runs/recheck/results.json --md-out runs/recheck/report.md
```

- 查看 `runs/recheck/cases/cases_summary.json`，结合各用例子目录下的 `eco_report.md` 与 `eco_run_result.json` 复核。对照 `runs/recheck/results.json` 和 `runs/recheck/report.md` 时区分原始执行状态与任务结论。保留历史 `eval/` 报告。重复执行前若需留存上轮输出，请另选目录。
- 六项任务使用五种设计。Case 0 与 Case 5 分别取 BREATH-555 故障版和健康基线。上一轮的 294 器件胸牌与 Case 4 为同一设计，只计一个样本。
- Case 2 预期为 `ROLLED_BACK`，还需核查 `rollback_triggered` 和 `rollback_verified`。Case 5 在纯规则下预期为 `RULE_LIMIT`，核对有无意外改动或异常。外部模型要按目标参数单独验收。
- 复验状态建议分别记为“通过”“未通过”“待人工确认”“未执行”，并附判断依据。`SIGNOFF-04` 返回 `REVIEW` 时单列，不能计入通过项。

## 逐项验收

表中路径以仓库根目录为准。只运行某项测试时，使用 `uv run --no-sync pytest` 后接对应的测试路径。测试文件覆盖范围与人工核对项目分别记录。

| 编号 | 模块 | 开发版复验方法与判据 | v2.7 历史记录或参照范围 |
|---|---|---|---|
| AC-01 | 工程解析 | 运行 `tests/test_parser.py`、`tests/test_industrial_boards.py`。核对主 PCB、多页原理图、仿真过滤和多 Part 位号去重 | 五种设计。胸牌记录 2475 段走线 |
| AC-02 | 电路规则 | 运行 `tests/test_signoff_and_autoheal.py`。比较故障版与健康基线，核对风险位号。对外接模块、疑似 SPI 复用等证据不足的网络，复核 `SIGNOFF-04` 的待确认项 | Case 0 原始分 27，健康基线 100，Case 4 为 95。分数受规则版本影响 |
| AC-03 | 换料与费率 | 运行 `tests/test_multi_agent_eco.py`，比较 Case 1 改版前后料号、扩展组数和健康分。`signoff` 只能展示评估与建议 | Case 0 与 Case 1 各从 12 组降至 8 组。每组 20 元、免收 0 组时，估算各省 80 元 |
| AC-04 | 物理约束 | 查看 `run-cases` 逐案报告，核对锁定范围、位移及板框变化。比较位置时以 0.001 mil 容差为准 | Case 0、1、4 锁定数量分别为 40、35、294。锁定数和 PCB 封装记录数口径不同 |
| AC-05 | 事务与回滚 | 运行 `tests/test_diff_and_snapshot.py`、`tests/test_multi_agent_eco.py`。对 Case 2 检查 L1 偏移、板框收缩、回滚状态和摘要集合 | 历史示例核对 8 份结构化工程文件，具体范围见下文 |
| AC-06 | 格式校验 | 需 `lceda-pro`。比对每案改版前后的 strict、lenient 错误数和执行备注。单独 `validate` 一个基线无法说明改版后是否退化 | 原验收项为格式错误数无新增。客户端缺失或基线未取到时注明未验证 |
| AC-07 | 桌面 DRC | 按下方可选命令运行。确认实际执行标记、导入结果、联网引脚检查、原理图和 PCB DRC 结果 | Case 0 历史记录为 SCH 与 PCB 各 0 项，不外推到其他板 |
| AC-08 | 标准用例 | 对照 `examples/` 下六份 `case_spec.json` 和 `tests/test_multi_agent_eco.py`，逐案核对预期、实际状态与改动 | 规则基线 5/6，包含 Case 2 预期回滚。Case 5 为能力边界 |
| AC-09 | 工作台 | 运行 `tests/test_web_api.py`、`tests/test_v28_web.py`、`tests/test_studio_review.py`，再按[复核指南](STUDIO_REVIEW.md)手动核对定位、基线切换和导出版本 | v2.7 记录含浏览器检查。旧版测试总数不能作为本轮结果 |
| AC-10 | 模型评测 | 先运行上方规则基线。在线结果需标明服务、模型、任务、时间、调用记录和失败项 | [历史评测](../eval/benchmark_report.md)中 4 条外部模型记录各为 6/6，另 9 条跳过 |
| AC-11 | PCB DFM | 运行 `uv run --no-sync pytest tests/test_v24_agent_llm.py -k v26_ra6e2`。核对加粗前后的线宽、同层异网间距与超限处理 | RA6E2 的 +5V 走线 21 段加粗至 12 mil，历史 DFM 分数 95 → 100 |
| AC-12 | 交付文件 | 运行下方导出命令，检查 BOM、CPL 和 HTML 是否来自选定工程。若要核对内嵌 ECO 报告，先确认存在同工程变更记录 | 历史验收覆盖 CLI、MCP 和工作台。单次导出只验证实际使用的入口 |
| AC-13 | MCP 与 Skill | 用 `uv run --no-sync eco-pilot mcp-config` 取得配置。宿主实际握手后，将 `tools/list` 的 14 个名称与 [Skill 清单](../skills/eprj3-eco-pilot/SKILL.md)逐项核对 | 开发版扩展了分压发现与 ADC 规划。历史握手记录不覆盖全部现有工具 |
| AC-14 | 规则门禁 | 分别对 Case 0 与 Case 1 源工程运行 `ci-gate`，记录每次退出码及失败原因。核对无客户端时跳过了哪些步骤 | v2.7 记录为 Case 0 退出码 2，Case 1 退出码 0 |
| AC-15 | 料号与封装 | 运行 `tests/test_v24_agent_llm.py`、`tests/test_v27_fixes.py`，区分本地目录、模拟响应与在线查询。查不到时保留待核实状态 | 历史覆盖假料号与封装不匹配样例，不能据此保证当前在售、可替换或有库存 |
| AC-16 | 异常与兼容 | 运行 `tests/test_v27_fixes.py`、`tests/test_v28_core.py`、`tests/test_v28_agent.py`、`tests/test_v28_cli_mcp.py`、`tests/test_v28_web.py`。另查 `tests/test_workspace_integrity.py` 的副本与快照保护 | 按本次收集的用例、跳过项和失败详情记录结果 |

### 回滚证据范围

Case 2 在副本上注入 L1 向右移动 45 mil 和板框宽度缩小 120 mil。快照用于恢复工程目录，SHA-256 摘要只比较 `.eprj3`、`.esch2`、`.epcb2`、`.epan2`。该样例共 12 个文件，其中 8 个纳入摘要，其余 3 个 `.ecfg` 和 1 个 `.evar` 未纳入。需要全目录证明时，应另行逐文件比对。

### 工作台与客户端复核

[四层胸牌复核](STUDIO_REVIEW.md#复验四层-led-胸牌)使用 Case 4 的设计。294 个原理图去重位号、295 个 PCB 封装记录、693 个联网引脚各有不同含义。联网引脚匹配的同时，桌面端仍记录两组原理图警告和一组 PCB 网表错误。该结果仅用于界定检查范围。

以下导出针对 Case 1 的原始基线。若要复核改版结果，可把工程参数替换为 CLI 或 MCP 返回的实际副本目录。

```powershell
$env:ECO_NO_DOTENV='1'
uv run --no-sync eco-pilot export-pack examples/case1-ra6e2-mcu-devboard/board --out-dir runs/recheck/case1-baseline
```

桌面联动为独立的可选操作。确认客户端就绪且允许操作工程副本后再执行。`--live` 仅对推荐的用例启用联动，须逐案核对 `executed_live`，不能把跳过记成零错误。

```powershell
$env:ECO_NO_DOTENV='1'
uv run --no-sync eco-pilot doctor
uv run --no-sync eco-pilot run-cases --provider deterministic --live --out-dir runs/recheck/live
```
