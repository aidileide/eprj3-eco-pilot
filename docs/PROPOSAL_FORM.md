# 嘉立创EDA「AI驱动硬件开发工具生态热身赛」报名立项参考表（v2.2 直填版）

> 本文件专为直接复制到嘉立创开源硬件平台活动页（<https://oshwhub.com/activities/ai-hardware-tool-ecosystem>）**【报名立项】** 表单而撰写。

---

## 1. 报名表单基本信息

| 表单字段 | 直接复制填入内容 |
| --- | --- |
| **参赛赛道** | **AI Agent 赛道**（独立 Agent + 多角色协同 Workflow） |
| **项目名称** | `EPRJ3-ECO-Pilot：嘉立创 .eprj3 投产前「排雷 + SMT 省钱 + 受控改版」AI 自愈平台` |
| **一句话简介** | 专为 `.eprj3` 与 `lceda-pro` CLI 打造：一键揪出传统 DRC 报 0 错的 10 类通电致命电路隐患，自动将扩展库阻容平替为立创 Basic 基础库省贴片费，并在全板物理锁与 SHA-256 回滚保护下完成 AI 原地自愈、官方图纸双视口预览与真机 DRC 闭环。 |
| **必填参赛话题** | `#嘉立创EDA AI生态热身赛` |
| **开源仓库地址** | `https://github.com/aidileide/eprj3-eco-pilot`（在 GitHub 公开新建后推送本仓库全部连续开发记录） |

---

## 2. 项目解决的真实痛点（清晰说明谁会用、解决什么问题）

面向**使用嘉立创EDA打板/SMT 贴片的个人开发者、电赛团队、嵌入式硬件工程师**：
1. **痛点一：传统 EDA 的 ERC/DRC 全绿通过，打板回来通电照样翻车。** 例如 Type-C CC1/CC2 误接或缺失 `5.1kΩ` 导致插 C-to-C 线无 5V 供电、TP4056 编程电阻过小导致 `>3A` 过充过热、锂电保护地 `BAT_N` 误连 `GND` 使保护失效、LED 限流电阻过小烧灯、I2C 忘加上拉、晶振电容缺失等，常规 DRC 默认放行。
2. **痛点二：随手选到扩展库，每单多交上百元嘉立创 SMT 换料费。** 新手或 AI 生成 BOM 时常误选 `C77020` / `C14445` / `C60490` / `C1591` 等扩展库阻容（每增加 1 种收 ¥20），却不知完全可用同封装、同规格的立创基础库无损替换。
3. **痛点三：AI 一改板就毁布局，缺安全回滚、可视化双图对照与变更审查。** 工程中 80% 为已有工程局部微调，不能破坏机械板框（`BOARD_OUTLINE`）、安装孔和既有布线。

---

## 3. 核心架构与技术差异化（严格对齐参赛规则与嘉立创生态）

1. **10 项「DRC 漏报」电路逻辑排雷引擎 + 中英文立创基础库降本自愈**：
   - 基于 `.eprj3` 多板/多页 `.esch2`/`.epcb2` 器件属性与焊盘级 `PAD_NET` 拓扑，检出 USB-C CC、TP4056 PROG、BAT_N 隔离、I2C 上拉、离散 LED 过流（智能豁免矩阵驱动 IC）、去耦电容、MCU BOOT/NRST 偏置、晶振对称电容及悬空网共 10 类逻辑与工艺隐患。
   - 兼容中文「基础库/扩展库」与英文「Basic Part/Extended Part」分类及 MCU 多 Part 符号去重，匹配经本机 `lceda-pro` 客户端 `eda.lib_Device.getByLcscIds` 实时核验过的 28 种高频阻容 `Basic Part` 原地平替省钱。
2. **4-Agent 分工协作 + 物理约束锁 + SHA-256 原子回滚**：
   - 由 `TopologyImpactAgent`（排雷体检+屏蔽全局电源轨+生成全板约束锁）、`EcoPlannerAgent`（12 厂商/自定义大模型接口+实时查库）、`ExecutionBridgeAgent`（事务快照+基线与改版双层 `format validate`+实机桌面客户端 `SCH_Drc`/`PCB_Drc`）与 `HardwareAuditorAgent`（健康分复验+三端 Diff+越界瞬间 `SHA-256` 100% 字节级自动回滚）组成闭环流水线。
3. **Web Studio v2.2（官方 `easyeda-viewer` 原理图/PCB 双引擎 + 桌面 CAD 工作台）**：
   - 嵌入官方 Apache-2.0 开源 `easyeda-viewer v0.7.15` 离线引擎与自研 HiDPI 物理仿真 Canvas，支持 **多页原理图 / 官方 PCB / 物理仿真正反面 / 1-hop 拓扑** 无缝切换、点击隐患与物料双向高亮定位、选中器件 CAD 属性浮卡及一键打开本地任意 `.eprj3` 工程目录（含 93 MB `H610` 主板压测脚本）。

---

## 4. 可复现的 5 块官方真板测试案例（已全量实测通过）

1. **Case 0（旗舰，`case0-tapeout-rescue-autoheal`，BREATH-555 2 层板）**：在 40 器件真实板注入 3 个 DRC 漏报致命雷 + 4 组阻容扩展库陷阱；联动桌面客户端实测：**投产健康分 `27 → 100/100`、致命雷 `3 → 0`、SMT 换料费 `¥240 → ¥160（立省 ¥80/单）`、全板 `40/40` 器件 `0.00 mil` 零漂移、真实 `SCH_Drc=0 / PCB_Drc=0`**。
2. **Case 1（官方开发板降本，`case1-ra6e2-mcu-devboard`，立创·地奇星 RA6E2）**：自动过滤多板+仿真页精准提取含 `485` 走线主板 `PCB1` 与 `35` 颗去重 BOM，将 `C77020`/`C14445`/`C882568`/`C60490` 原地平替为 0402 基础库（**立省 `¥80`，健康分 `87 → 100`**，`35/35` 器件零偏移）。
3. **Case 2（越界回滚，`case2-official-eprj3-rollback`，官方 `eprj3-example` 三页原理图参考板）**：强行移动 `L1 +45 mil` 且缩窄板框 `-120 mil`，写入前精准拦截并触发全工程 `8` 份文件 **`SHA-256` 100% 字节级回滚**。
4. **Case 3（跨 EDA 迁移审计，`case3-kicad-migrated-audit`，官方 `kicad-to-easyeda-eprj3`）**：多板筛选过滤空 `CBB1.epcb2`，`R2` 锚点 1-hop 收敛至 `['C1', 'R2']`，检出未绑定立创料号并通过格式基线门禁。
5. **Case 4（高密度 4 层工业板，`case4-4layer-294part-audit`，4 层 LED 矩阵胸牌）**：零报错解析 CRLF 编码的 `294` 原理图器件 / `301` PCB 封装 / `74` 网络 / `2475` 走线 / `2900` 过孔，锁定 `300` 项 PCB 位置并揪出 `256` 颗高用量扩展库 `LED (C130719)`。

---

## 5. 10+ 模型兼容性计划

已内置 OpenAI、Anthropic-compat、Google Gemini、DeepSeek、阿里云百炼 Qwen、智谱 GLM、Kimi、Doubao、MiniMax、讯飞星火、硅基流动与本地 Ollama 共 12 家模型统一抽象（同时支持 Web Studio 弹窗直填自定义 OpenAI 兼容端点）及 `eval/run_benchmark.py` 自动对比脚本，5 用例确定性引擎实测 **`5/5 PASSED (avg 27,274 ms)`**，待注入各家 API Key 后即可补充多厂商实测横评矩阵。
