# EPRJ3-ECO-Pilot v2.6 目标验收表

> 所有验收项均基于本仓库最新实测结果（`2026-12-06`），命令可直接在仓库根目录一键复现；未配置外部 API Key 的厂商均实事求是标为待测。

| 编号 | 验收模块 | 量化验收标准 | 验证命令 / 方法 | 最新实测状态 |
| --- | --- | --- | --- | --- |
| **AC-01** | 多板/CRLF/仿真过滤 `.eprj3` 解析 | 无损解析 5 块不同真板（含多板主 PCB 筛选、去重多 Part 符号、过滤 Simulation 页及 294 器件 4 层板） | `uv run pytest tests/test_parser.py tests/test_industrial_boards.py` | **已通过**（全部 5 块板主图、中文库别及 2475 走线零误差解析） |
| **AC-02** | 10 项投产前电路逻辑排雷 | 精准捕获 DRC 漏报隐患，对健康板、`RA6E2`、`eprj3-example`(0201)、KiCad 迁移板及 4 层板 **0 误报** | `uv run pytest tests/test_signoff_and_autoheal.py` | **已通过**（Case0 `27/100`；健康 555 `100/100`；4 层板 `95/100` `0 CRITICAL`） |
| **AC-03** | 立创 SMT 基础库降本自愈 | 自动平替 `0402/0603/0805` 可替代阻容并原地减免换料费 | `uv run eco-pilot signoff examples/case1-ra6e2-mcu-devboard/board` | **已通过**（Case0 与官方 Case1 `RA6E2` 各自愈实省 `¥80` 升至 `100/100`） |
| **AC-04** | 物理约束锁零漂移回归 | 自愈与受控改版期间锁定器件与 `BOARD_OUTLINE` 漂移 `<= 0.001 mil` | `uv run eco-pilot run-cases --out-dir runs/cases` | **已通过**（Case0 `40/40`、Case1 `35/35`、Case4 `300` 项 `0.00 mil` 锁死） |
| **AC-05** | 事务快照与 `SHA-256` 回滚 | 检测到越界修改或格式退化时自动还原并校验全工程文件 `SHA-256` 一致 | `uv run pytest tests/test_diff_and_snapshot.py tests/test_multi_agent_eco.py` | **已通过**（官方 Case2 `eprj3-example` 越界拦截后全 `8` 份文件 `100%` 字节复原） |
| **AC-06** | 官方 `format validate` 基线门禁 | 改动后禁止引入任何新增 `lenient` 或 `strict` 格式错误 | `uv run eco-pilot validate examples/case1-blink-baseline` | **已通过**（5 大官方/真实基准全部满足基线误差零新增） |
| **AC-07** | 真实客户端 `--live` 闭环 | 联动可见桌面 `lceda-pro` 完成 `getByLcscIds`、`SCH_Drc`、`importChanges`、`PCB_Drc` | `uv run eco-pilot run-cases --live --out-dir runs/live_v22_verification` | **已通过**（Case0 实测全料号 `lceda_live` 通过，`SCH_Drc=0 / PCB_Drc=0`） |
| **AC-08** | 5 块真板 + Case 5 开放语义套件 | 跑通 5 块独立硬件板确定性回归，并验证规则引擎在 Case 5 诚实报 `RULE_LIMIT` | `uv run pytest tests/test_multi_agent_eco.py` | **已通过**（`5/5` 规则用例通过，Case 5 严格区分纯规则与真 Agent 推理边界） |
| **AC-09** | Web Studio v2.6 双脑工作台、问答与导出 | 双视口基线对比 + 铜皮网络高亮 + 交互式电路问答 + 内嵌 ECO 报告导出 + SSE | `uv run pytest tests/test_web_api.py tests/test_v23_dfm_export_mcp.py tests/test_v24_agent_llm.py` | **已通过**（`1440×900` 浏览器视觉验收 0 JS Error，全套 **`41 passed`**） |
| **AC-10** | 13 厂商多模型与真工具调用横评 | 同一 6 用例评测统计 Token、工具调用与反思次数，绝不伪造未配密钥成绩 | `uv run python eval/run_benchmark.py --providers auto` | **已通过**（`deterministic` `5/6`；**`deepseek` / `openai` / `anthropic-compat` / `grok` 4 大真模型全部 `6/6 PASSED`**，自主调用工具 `10~18` 次） |
| **AC-11** | 嘉立创 PCB DFM 体检与铜皮加粗闭环 | 5 项 DFM 检查 + 窄电源线受控自动加粗 + 二维欧氏铜皮净距校验（越界短路秒回滚） | `uv run pytest tests/test_v24_agent_llm.py -k v26_ra6e2` | **已通过**（官方 `RA6E2` `+5V` 加粗 `21` 段至 `12 mil`，净距 `9.40 mil`，DFM `95→100`；`32 mil` 超限触发 `SHA-256` 回滚） |
| **AC-12** | 嘉立创 SMT 投产交付包与变更报告 | 生成 `jlcpcb_bom.csv`、`jlcpcb_cpl.csv` 与内嵌 AI ECO Diff / 审图结论的 `signoff_report.html` | `uv run eco-pilot export-pack examples/case1-ra6e2-mcu-devboard/board` | **已通过**（BOM/CPL 精确对齐，HTML 完整内嵌变更明细与裕量建议） |
| **AC-13** | 标准 9-Tool MCP Server 与 Skill | 实现 UTF-8 安全 `stdio` MCP Server（9 工具含电路顾问问答与用例发现）及一键挂载 | `uv run eco-pilot mcp-config` | **已通过**（9 工具握手与调用全通，适配 DeepSeek Harness / Antigravity） |
| **AC-14** | 无客户端降级与 GitHub Actions CI | 无 `lceda-pro` 时自动跳过 `format validate` 完成自愈与回滚，提供 `ci-gate` PR 门禁 | `uv run eco-pilot ci-gate examples/case1-ra6e2-mcu-devboard/board` | **已通过**（Case0 返回 exit `2` 阻断，Case1 返回 `0` 放行，Ubuntu Actions CI 全绿） |
| **AC-15** | 三级 LCSC 全库防误杀核验与反思闭环 | 52 项标准 E24 库 + 立创商城公开 API 全库核验 + 桌面端实时库，防误杀真料号并严拦假料号/错封装 | `uv run pytest tests/test_v24_agent_llm.py` | **已通过**（`15` 项 Agent/LLM/三级核验/铜皮净距单测全绿） |
