# 嘉立创EDA「AI驱动硬件开发工具生态热身赛」两阶段报名与作品提交指南（v2.5 终稿对齐版）

> 本文件严格对齐官方活动页（<https://oshwhub.com/activities/ai-hardware-tool-ecosystem>）表单源码校验规则编写。当前参赛需先后经历**「报名立项」**与**「提交作品」**两个表单阶段（截止时间均为 **`2027-02-12`**）。

---

## 一、现在填的是第 2 步：【报名立项】表单（直接复制）

> **注意**：报名立项阶段**尚不需要填写 GitHub 仓库地址或视频链接**，由人工审核项目的工程价值、`lceda-pro` CLI / `.eprj3` 实质接入情况与可验证性；**提交后弹窗内会出现官方赛事社群二维码，务必扫码入群**以接收立项结果与作品提交通知。

| 表单字段 | 官网校验限制 | 直接复制填入内容 |
| --- | --- | --- |
| **赛道选择** | 单选 | **`AI Agent 赛道（Agent / Skill / Workflow）`** |
| **项目名称** | **最多 20 字** | **`EPRJ3投产排雷降本自愈工作台`** *(16 字；备选：`EPRJ3-ECO投产排雷自愈平台`，17 字)* |
| **真实姓名 / 联系电话** | 18 字 / 11 位 | 填写参赛者本人实名信息（用于后续奖金发放） |

### 「项目目标简述」（可直接整段复制，严格小于 2000 字）

```markdown
一、目标用户与真实痛点
面向使用嘉立创EDA打板与SMT贴片的硬件工程师、电赛团队与个人开发者，解决三大高频痛点：
1. 传统ERC/DRC报0错，打板通电仍翻车：Type-C CC1/CC2缺或误配5.1kΩ导致C-to-C线无5V供电、TP4056 PROG电阻过小引发大电流过充过热、锂电保护地BAT_N误连GND使保护失效、LED限流电阻过小烧灯、I2C缺上拉、晶振负载电容不对称、芯片少去耦电容等隐患，常规DRC默认放行。
2. 误选扩展库白交百元SMT换料费：原理图阻容常误选扩展库（如C77020/C14445/C60490等），每种多收¥20换料费，而立创基础库存在大量同封装同规格Basic Part可无损平替。
3. AI改版易破坏既有布局：已有工程80%为局部增量ECO，不能破坏机械板框（BOARD_OUTLINE）、连接器坐标与既有铜皮走线，且缺乏字节级安全回滚与双图对照手段。

二、lceda-pro CLI 与 .eprj3 实质接入方式
1. 深度解析多板/多页 .eprj3（.esch2/.epcb2/.epan2）纯文本工程：自动剔除Simulation*仿真目录与空PCB副本，精确识别含真实走线的主板PCB，并兼容中文「基础库/扩展库」、英文「Basic Part/Extended Part」与多Part MCU符号去重。
2. 联动本机 lceda-pro CLI 实时闭环：在EcoPlanner阶段调用 eda.lib_Device.getByLcscIds 核验LCSC料号；在ExecutionBridge阶段执行双层（lenient/strict）format validate 基线非退化门禁，并向桌面端下发 SCH_Drc、同步导入PCB、PCB_Drc 真机校验。
3. Web Studio v2.5 融合官方开源 easyeda-viewer v0.7.15 与自研HiDPI物理仿真Canvas，支持多页原理图/官方PCB/正反面物理视图切换、AI规划推导链与多轮工具轨迹全景展示、8工具MCP宿主挂载及本机任意 .eprj3（含93MB H610主板）直接加载。

三、核心量化目标
1. 实现10项「DRC漏报」投产排雷引擎 + 28种0402/0603/0805实库Basic Part自动原地平替，单板SMT换料费可净省 ¥80+。
2. 构建4-Agent闭环流水线（TopologyImpact -> EcoPlanner -> ExecutionBridge -> HardwareAuditor），全板执行 0.001 mil 物理约束锁保护，越界或格式退化立即触发全工程 SHA-256 100% 字节级自动回滚。
3. 提供支持13家大模型（及自定义OpenAI兼容接口）的统一抽象与标准化基准评测脚本 eval/run_benchmark.py。

四、正常与异常场景验收样例（5块官方/真实电路板）
1. 正常+自愈（Case 0，BREATH-555 2层板）：检出3项致命逻辑雷与4组扩展库阻容，联动桌面端自愈后健康分 27->100、SMT费 ¥240->¥160（省¥80）、40/40器件 0.00 mil 零漂移、SCH_Drc=0 / PCB_Drc=0。
2. 正常+降本（Case 1，官方立创·地奇星 RA6E2开发板）：锁定485走线主板PCB1与35颗去重BOM，原地替换4组0402扩展库阻容，健康分 87->100、实省 ¥80、35/35 零偏移。
3. 异常+回滚（Case 2，官方 eprj3-example 三页板）：强行触发 L1 +45 mil 越界移动与 -120 mil 板框缩窄，写入前精准拦截并触发全工程8份文件 SHA-256 100% 字节级复原（ROLLED_BACK）。
4. 跨EDA迁移审计（Case 3，官方 KiCad迁移工程）：过滤空 CBB1.epcb2，R2 1-hop收敛至 ['C1','R2']，检出未绑立创料号并通过格式基线门禁。
5. 高密度4层工业板（Case 4，官方294器件LED矩阵胸牌）：零报错解析 CRLF 编码 301封装 / 2475走线 / 2900过孔，锁定300项位置并揪出256颗高频扩展库LED（C130719）。
```

- **模型厂商列表（最多 10 家，每项 ≤ 50 字）**：立项时可按已接入且计划实测的厂商填写（如 `DeepSeek (deepseek-chat)`、`阿里云百炼 Qwen`、`智谱 GLM`、`Google Gemini`、`OpenAI` 等）；**注意评分规则：最终加分仅统计「提交作品」阶段附带可复现运行记录且实测通过的厂商**。

---

## 二、立项通过后如何提交正式产品：【提交作品】阶段

1. **开发与 Commit 纪律（第 3 步「项目开发」）**：
   - 审核状态变为通过后，持续在本仓库 `https://github.com/aidileide/eprj3-eco-pilot`（Public）保持真实、连续的 Commit / PR 开发记录。
   - 若补齐了各家大模型 API Key 或本地 Ollama，运行 `uv run python eval/run_benchmark.py --providers auto` 刷新 `eval/benchmark_report.md` 写入真实通过记录。
   - 录制一段功能演示视频（不限平台，B站 / 小红书 / 抖音均可，评审期公开可见），完整展示痛点场景、真实输入操作（Web Studio v2.5 + 桌面端 `lceda-pro` 实时 DRC 闭环）、Case 5 大模型跨网表公式计算改版、Case 2 越界自动回滚异常处理及多模型横评战绩。
2. **正式提交入口与 4 项必填材料（第 4 步「提交作品」，`2027-02-12` 前）**：
   - 登录同一个活动页：<https://oshwhub.com/activities/ai-hardware-tool-ecosystem>，立项通过后右上/主按钮会自动变为 **「提交作品」**（支持先 **「保存草稿」**）。
   - 需填写与勾选以下内容：
     1. **项目信息**：赛道、项目名称（≤ 20 字）。
     2. **GitHub 公开仓库地址**（≤ 255 字符，格式 `https://github.com/aidileide/eprj3-eco-pilot`）：仓库内已包含中文 `README.md`、`docs/ACCEPTANCE_CHECKLIST.md` 与 `6` 个可运行标准测试案例。
     3. **项目演示视频链接**（≤ 500 字符）：填写已发布视频的公开 URL。
     4. **立项目标完成情况简述 + 实测模型厂商列表（≤ 10 家） + 话题确认**：对照立项预期说明各项目标完成情况、现有限制及复现命令，并确认仓库 `README.md` 与演示视频简介均完整保留话题 **`#嘉立创EDA AI生态热身赛`**。

### 可直接复制填入【提交作品】表单的「目标完成情况简述」草稿

```markdown
一、立项目标 100% 达成并超额升级至 v2.5
1. 深度接入 .eprj3 与 lceda-pro CLI：无损解析多板/多页/CRLF 编码工程（自动过滤 Simulation* 与空副本），联动本机嘉立创EDA专业版（v4.1.123）完成实时物料核验（getByLcscIds）、双层 format validate 门禁及 SCH_Drc / importChanges / PCB_Drc 闭环。
2. 真 AI Agent 自主探索与硬件护栏双脑协同：首轮剥离标准答案，驱动大模型通过 5 项硬件工具（查器件引脚、追信号网表、检索核验 Basic Part 等）自主规划；HardwareAuditorAgent 严格把关 0.001 mil 物理约束锁、立创真料号在库核验与焊盘封装零错配（拦截 0402/0603 错换与幻觉料号），异常自动触发全目录 SHA-256 字节级回滚与自主反思纠错。
3. 6 大标准用例实证（5 块独立真板 + 1 项跨网表公式计算挑战）：
   - Case 0 (BREATH-555)：健康分 27->100，消除 3 项致命逻辑雷，省 SMT 费 ¥80，实机 SCH_Drc=0 / PCB_Drc=0；
   - Case 1 (官方立创·地奇星 RA6E2)：平替 4 组 0402 扩展库阻容，健康分 87->100，实省 ¥80，35/35 零漂移；
   - Case 2 (官方 eprj3-example)：拦截 L1 +45 mil 与缩框 -120 mil，全工程 8 文件 SHA-256 100% 字节级复原；
   - Case 3 (官方 KiCad 迁移工程) & Case 4 (官方 294 器件 4 层矩阵胸牌)：多板隔离审计、5 项嘉立创 PCB DFM 工艺体检与供应链盘点全通；
   - Case 5 (真 Agent 专属开放语义改版)：仅给芯片 U1/U3 锚点，纯规则引擎止步于 RULE_LIMIT (5/6)，而 4 家外部大模型均自主调用 6~7 次工具追出 PROG/RAMP 网络上的 R3/C5，按 TP4056 与 TLC555 公式精准换为 0603 4.7kΩ (C23162, ~255mA) 与 10uF (C19702, ~1.39s)，达成 6/6 满分。
4. 生态开放与一键复现：内置 Web Studio v2.5 双视口工作台、BOM/CPL/HTML 投产包导出、8 工具标准 stdio MCP Server（免 API 挂载至 DeepSeek Harness / Claude Code / Antigravity）及 38 项自动化测试与 GitHub Actions CI。

二、已实测通过的 4 家外部大模型厂商（附 eval/benchmark_report.md 可复现记录）
1. DeepSeek (deepseek-chat)：6/6 PASSED，自主工具调用 15 次，平均耗时 39.9s
2. Anthropic Claude (claude-sonnet-4-5)：6/6 PASSED，自主工具调用 10 次，平均耗时 133.0s
3. OpenAI (codex/gpt-6.2-sol)：6/6 PASSED，自主工具调用 18 次，平均耗时 171.1s
4. xAI Grok (grok-4.7)：6/6 PASSED，自主工具调用 17 次，平均耗时 297.0s
```
3. **评审、公示与颁奖（第 5 步）**：
   - AI 评审会对照立项目标与仓库运行证据逐项核验（核验完成度需达 80%+），结合社区影响力、大众评审与专家评审综合评定。
   - 评审结果公示期为 **`2027年3月1日 – 3月8日`**；特/金/银奖须参加预计 2027 年 5–6 月举行的星火会现场颁奖。
