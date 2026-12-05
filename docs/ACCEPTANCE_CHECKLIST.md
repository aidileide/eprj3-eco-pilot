# EPRJ3-ECO-Pilot v2.0 目标验收表

> 所有验收项均基于本仓库最新实测结果（`2026-12-05`），命令可直接在仓库根目录一键复现；未配置外部 API Key 的厂商均实事求是标为待测。

| 编号 | 验收模块 | 量化验收标准 | 验证命令 / 方法 | 最新实测状态 |
| --- | --- | --- | --- | --- |
| **AC-01** | CRLF/LF `.eprj3` 全量解析 | 无损解析 40 器件 555 与 294 器件 4 层板全部器件、网络、`PAD_NET`、走线与过孔，容器 round-trip 零丢失 | `uv run pytest tests/test_parser.py tests/test_industrial_boards.py` | **已通过**（`294` 器件 / `2475` 走线 / `2900` 过孔零报错解析） |
| **AC-02** | 10 项投产前电路逻辑排雷 | 精准捕获 DRC 漏报的 CC/PROG/BAT_N/I2C/LED 过流等隐患，且对健康 2 层板与 294 器件 4 层板实现 **0 CRITICAL 误报** | `uv run eco-pilot signoff examples/case0-tapeout-rescue-autoheal/buggy_board` | **已通过**（Case0 检出 `3 CRITICAL` `27/100`；干净 555 `100/100`；4 层板 `0 CRITICAL` `95/100`） |
| **AC-03** | 立创 SMT 基础库降本自愈 | 识别可平替阻容扩展库，使用客户端实测 `Basic Part` 原地自愈并消减换料费 | `uv run pytest tests/test_signoff_and_autoheal.py` | **已通过**（11 项自愈将扩展费 `¥240 → ¥160`，立省 `¥80`，健康分 `27 → 100`） |
| **AC-04** | 物理约束锁零漂移回归 | 自愈与受控改版期间锁定器件与 `BOARD_OUTLINE` 漂移 `<= 0.001 mil` | `uv run eco-pilot run-cases --out-dir runs/cases` | **已通过**（Case0 `40/40` 器件 `0.00 mil` 锁定零偏移） |
| **AC-05** | 事务快照与 `SHA-256` 回滚 | 检测到越界修改或格式违例时自动还原工程并校验全文件 `SHA-256` 一致 | `uv run pytest tests/test_diff_and_snapshot.py tests/test_multi_agent_eco.py` | **已通过**（Case2 越界移位拦截后 `3/3` 文件 `SHA-256` 100% 一致） |
| **AC-06** | 官方 `format validate` 门禁 | 所有通过用例均达宽容模式 `0 Error` 且严格错误不增加 | `uv run eco-pilot validate examples/case1-blink-baseline` | **已通过**（全套 4 用例基线门禁均通过） |
| **AC-07** | 真实客户端 `--live` 闭环 | 联动可见桌面 `lceda-pro` 完成 `getByLcscIds` 实时核验、`SCH_Drc`、`importChanges`、`PCB_Drc` 并保留窗口前台 | `uv run eco-pilot run-cases --live --out-dir runs/live_v2_verification` | **已通过**（Case0 实测 `lceda_live` 全料号核验通过，`SCH_Drc=0 / PCB_Drc=0`） |
| **AC-08** | 4 个梯度可运行工业用例 | 一键串联跑通排雷急救、局部 ECO、越界回滚与 294 器件 4 层板审计 | `uv run pytest tests/test_multi_agent_eco.py` | **已通过**（`4/4` 全部命中预期状态并输出完整报告） |
| **AC-09** | Web Studio v2.0 与 SSE 直播 | 四联 KPI、2D PCB `!`/`¥`/锁高亮、点击切片、SSE 推流与置顶桌面客户端全通过 | `uv run pytest tests/test_web_api.py` | **已通过**（全接口 `200 OK` + Case0 SSE 自愈达到 `100/100`） |
| **AC-10** | 12 厂商多模型评测底座 | 同一 4 用例基准评测脚本就绪，不伪造未配置密钥成绩 | `uv run python eval/run_benchmark.py --providers auto` | **已就绪**（确定性基线 `4/4 PASSED (avg 9155 ms)`；12 家待配密钥复跑） |
