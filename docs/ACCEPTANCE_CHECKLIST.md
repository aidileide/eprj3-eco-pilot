# EPRJ3-ECO-Pilot 目标验收表

> 对应开源交付要求中的**目标验收表**，所有条目均需提供可运行的验证命令与实测证据。

| 编号 | 验收模块 | 量化验收标准 | 验证命令 / 方法 | 计划达成阶段 | 当前状态 |
| --- | --- | --- | --- | --- | --- |
| **AC-01** | `.eprj3` 无损解析与序列化 | 成功解析 `*.eprj3`、`.esch2`、`.epcb2` 全部器件、网络、`PAD_NET`、板框与走线过孔，容器行 round-trip 零字节/零字段丢失 | `uv run pytest tests/test_parser.py` | M1 | 待实现测试 |
| **AC-02** | 严格格式合规检查 | 基准工程与增量改版后的工程通过 `lceda-pro format validate` 严格校验（`error == 0`） | `uv run eco-pilot validate examples/case1-blink-baseline` | M1 | 基准工程已验证 0 Error |
| **AC-03** | 最小影响子图精准切割 | 隔离 `GND`/`VCC` 等全局供电网后，准确识别目标器件关联信号网与可冻结安全器件清单（准确率 100%） | `uv run eco-pilot impact examples/case1-blink-baseline --targets R1` | M1 | 待实现测试 |
| **AC-04** | 物理位姿与板框约束锁 | 正常增量改版时，所有锁定器件 `(x, y, angle, layerId)` 与 `BOARD_OUTLINE` 位移严格 `<= 0.001 mil`；人工破坏时 100% 检出精确 `delta_mil` | `uv run pytest tests/test_graph_and_locks.py` | M1 | 待实现测试 |
| **AC-05** | 事务快照与异常回滚 | 当改版触发约束锁违规或格式错误时，工程目录 **100% 恢复至修改前字节状态** | `uv run pytest tests/test_diff_and_snapshot.py` | M1 | 待实现测试 |
| **AC-06** | 三端硬件 ECO Diff 报告 | 自动输出包含 BOM/器件属性、PCB 位姿偏移、网络增删与回归通过状态的 Markdown 变更单 | `uv run eco-pilot diff <before> <after>` | M1 | 待实现测试 |
| **AC-07** | 真实客户端 Bridge 联动 | 与运行中嘉立创EDA专业版 `doctor` 连通，支持 `open` / `invoke` 真实网表、DRC 与截图导出 | `uv run eco-pilot doctor` | M1–M2 | Bridge 已连通 (`4.1.123`) |
| **AC-08** | 3 个梯度可运行测试案例 | 至少 3 个真实案例（Case 1 基础改版、Case 2 板级升级、Case 3 异常注入回滚）全部端到端一键复现 | `uv run pytest` + `examples/` 复现脚本 | M1–M3 | Case 1 已就绪，Case 2/3 跟进中 |
| **AC-09** | 多模型厂商兼容性验证 | 同一作品版本与同一组测试用例实测通过 **>= 10 家** 主流模型厂商，附模型名称/版本、运行命令与结果日志 | `uv run eco-pilot providers` + `eval/` 评测报告 | M1 / M3 | M1 先落 12 家适配器 |
