# EPRJ3-ECO-Pilot 目标验收表（v1.0 实测对齐版）

> 所有验收项均附可直接运行的复现命令与最新实测结果；未配置外部大模型 API Key 时如实标注待测，绝不虚报通过率。

| 编号 | 验收模块 | 量化验收标准 | 验证命令 / 方法 | 最新实测状态 |
| --- | --- | --- | --- | --- |
| **AC-01** | `.eprj3` 无损解析与 CRLF 兼容 | 兼容解析 40 器件与 294 器件 4 层 CRLF 工程，展开 `DEVICE` 元数据且容器 round-trip 零丢失 | `uv run pytest tests/test_parser.py tests/test_industrial_boards.py` | **已通过**（`5/5` 用例通过，解析 `294` 器件 / `2475` 走线 / `2900` 过孔零报错） |
| **AC-02** | 官方 `format validate` 门禁 | 改版后工程通过 `lceda-pro format validate` 宽容模式 0 Error，严格模式不新增违例 | `uv run eco-pilot validate examples/case1-blink-baseline` | **已通过**（`Case 1: 43->43`、`Case 3: 12->12`、宽容均 `0 Error`） |
| **AC-03** | 最小影响子图与电源轨隔离 | 屏蔽 `GND`/`VCC`/`VBUS`/`3V3`/`5V` 等全局供电网并独立审计 `BAT_N` 隔离 | `uv run pytest tests/test_graph_and_locks.py` | **已通过**（`40` 器件收至 `[R3, U1]`；`294` 器件收至 `[J1, R1]` 锁 `300` 项） |
| **AC-04** | 物理约束锁零偏移回归 | 锁定器件与 `BOARD_OUTLINE` 偏移严格 `<= 0.001 mil`；越界修改 100% 检出 | `uv run eco-pilot run-cases` | **已通过**（`Case 1` 零漂移，`Case 2` 精准拦截 `+45/-120 mil`） |
| **AC-05** | 事务快照与 SHA-256 自动回滚 | 检测到锁/格式违例时自动还原工程目录，全文件 `SHA-256` 逐字节一致 | `uv run pytest tests/test_diff_and_snapshot.py tests/test_multi_agent_eco.py` | **已通过**（`Case 2` 回滚 `3/3` 核心文件 `SHA-256` 一致） |
| **AC-06** | 三端 Diff 与 BOM 供应链审计 | 输出属性/PCB/网络三端变更单及 JLCPCB 基础库与扩展换料费估算建议 | `uv run eco-pilot diff <before> <after>` | **已通过**（准确识别 `4layer` `256` 颗重复扩展库 `C130719`） |
| **AC-07** | 真实嘉立创客户端实时闭环 | 联动可见桌面 `lceda-pro` 查库、`SCH_Drc`、`importChanges` 与 `PCB_Drc` | `uv run eco-pilot run-cases --live` | **已通过**（`C23162` 实时入库核验通过，`SCH_Drc=0 / PCB_Drc=0`） |
| **AC-08** | 3 个梯度工业级标准用例 | 一键串行跑通 `40` 器件 555 ECO、`+45/-120 mil` 回滚与 `294` 器件 4 层板审计 | `uv run eco-pilot run-cases --out-dir runs/cases` | **已通过**（`3/3` 全部命中预期状态并沉淀完整报告） |
| **AC-09** | 12 家多模型厂商横向评测 | 统一 OpenAI-compat 抽象 + 无虚报评测脚手架 | `uv run python eval/run_benchmark.py --providers auto` | **已就绪**（确定性基线 `3/3`；12 家厂商待注入 API Key 即刻复测） |
| **AC-10** | 交互式 Web Studio 工作台 | 2D PCB 约束锁 SVG、1-hop 拓扑图、4-Agent SSE 直播与置顶桌面联动 | `uv run eco-pilot studio --port 8765` | **已通过**（`tests/test_web_api.py` SSE 与全接口通过） |
