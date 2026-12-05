# EPRJ3-ECO-Pilot v2.2 目标验收表

> 所有验收项均基于本仓库最新实测结果（`2026-12-05`），命令可直接在仓库根目录一键复现；未配置外部 API Key 的厂商均实事求是标为待测。

| 编号 | 验收模块 | 量化验收标准 | 验证命令 / 方法 | 最新实测状态 |
| --- | --- | --- | --- | --- |
| **AC-01** | 多板/CRLF/仿真过滤 `.eprj3` 解析 | 无损解析 5 块不同真板（含多板主 PCB 筛选、去重多 Part 符号、过滤 Simulation 页及 294 器件 4 层板） | `uv run pytest tests/test_parser.py tests/test_industrial_boards.py` | **已通过**（全部 5 块板主图、中文库别及 2475 走线零误差解析） |
| **AC-02** | 10 项投产前电路逻辑排雷 | 精准捕获 DRC 漏报隐患，对健康板、`RA6E2`、`eprj3-example`(0201)、KiCad 迁移板及 4 层板 **0 误报** | `uv run pytest tests/test_signoff_and_autoheal.py` | **已通过**（Case0 `27/100`；健康 555 `100/100`；4 层板 `95/100` `0 CRITICAL`） |
| **AC-03** | 立创 SMT 基础库降本自愈 | 自动平替 `0402/0603/0805` 可替代阻容并原地减免换料费 | `uv run eco-pilot signoff examples/case1-ra6e2-mcu-devboard/board` | **已通过**（Case0 与官方 Case1 `RA6E2` 各自愈实省 `¥80` 升至 `100/100`） |
| **AC-04** | 物理约束锁零漂移回归 | 自愈与受控改版期间锁定器件与 `BOARD_OUTLINE` 漂移 `<= 0.001 mil` | `uv run eco-pilot run-cases --out-dir runs/cases` | **已通过**（Case0 `40/40`、Case1 `35/35`、Case4 `300` 项 `0.00 mil` 锁死） |
| **AC-05** | 事务快照与 `SHA-256` 回滚 | 检测到越界修改或格式退化时自动还原并校验全工程文件 `SHA-256` 一致 | `uv run pytest tests/test_diff_and_snapshot.py tests/test_multi_agent_eco.py` | **已通过**（官方 Case2 `eprj3-example` 越界拦截后全 `8` 份文件 `100%` 字节复原） |
| **AC-06** | 官方 `format validate` 基线门禁 | 改动后禁止引入任何新增 `lenient` 或 `strict` 格式错误 | `uv run eco-pilot validate examples/case1-blink-baseline` | **已通过**（5 大官方/真实基准全部满足基线误差零新增） |
| **AC-07** | 真实客户端 `--live` 闭环 | 联动可见桌面 `lceda-pro` 完成 `getByLcscIds`、`SCH_Drc`、`importChanges`、`PCB_Drc` | `uv run eco-pilot run-cases --live --out-dir runs/live_v22_verification` | **已通过**（Case0 实测全料号 `lceda_live` 通过，`SCH_Drc=0 / PCB_Drc=0`） |
| **AC-08** | 5 块独立官方真板可运行套件 | 一键跑通 5 块不同硬件板并产出完整报告与汇总 JSON | `uv run pytest tests/test_multi_agent_eco.py` | **已通过**（`5/5` 全部命中预期状态并持久化 `eco_report.md`） |
| **AC-09** | Web Studio v2.2 双引擎与 SSE | 同源官方 `easyeda-viewer` 原理图/PCB + HiDPI 仿真 PCB（正反面/多边形）+ 本机直开 + SSE | `uv run pytest tests/test_web_api.py` | **已通过**（全接口 `200 OK`、ZIP 打包、本机探测及 Case0 SSE `100/100`） |
| **AC-10** | 12 厂商多模型评测底座 | 同一 5 用例基准评测脚本就绪，绝不伪造未配置密钥成绩 | `uv run python eval/run_benchmark.py --providers auto` | **已就绪**（`deterministic` `5/5 PASSED, avg 27274 ms`；12 家待配密钥复跑） |
