# EPRJ3-ECO-Pilot v3.0 — 参赛提交材料包与多平台发布清单

> 适用于「嘉立创 EDA AI 驱动硬件开发工具生态热身赛（AI Agent 赛道）」正式提交表与 `#嘉立创EDA AI生态热身赛` 视频分享活动。

---

## 一、赛事提交表单（可直接整段复制粘贴）

- **项目名称**：`EPRJ3-ECO 投产排雷自愈平台 (EPRJ3-ECO-Pilot v3.0)`
- **赛道**：`AI Agent 赛道`
- **GitHub 公开仓库地址**：`https://github.com/aidileide/eprj3-eco-pilot`
- **开源协议**：`MIT License`
- **推荐演示视频（横屏 16:9 · 70s · 1080p60）**：先上传 `runs/eprj3_remotion_v8/EPRJ3-ECO-Pilot-v3.0_AllanVirtuoso_Agent_70s_1080p60.mp4` 至 B 站后粘贴链接
- **推荐短视频（竖屏 9:16 · 70s · 1080×1920 60fps）**：上传 `runs/eprj3_remotion_v8/EPRJ3-ECO-Pilot-v3.0_AllanVertical_9x16_70s_1080x1920_60fps.mp4` 至抖音 / 小红书 / 视频号（参与 100 元京东 E 卡与最高 2000 元点赞奖励）

### 立项目标完成情况简述（可直接粘贴进官方表单文本框）

> 本项目已全面达成并超额完成立项目标，构建了面向嘉立创 EDA 专业版（`.eprj3`）的全栈 **4-Agent 物理排雷、受控改版（ECO）与投产复核平台（v3.0）**，开源代码、CLI、Web Studio 3D 工作台及 **16 个标准 Stdio MCP 工具**均已实机跑通并通过 **410/410 自动化回归测试**。
>
> **1. 解决的核心工程痛点（专捕传统 DRC = 0 漏报隐患）**
> 传统 EDA 规则检查只看连通性与间距，无法识别开关电源过压、高压电容耐压不足、跨域休眠倒灌、检流热烧毁等上电即翻车的问题。项目实现了 **13 大投产排雷规则（`SIGNOFF-01` ~ `SIGNOFF-13B`）+ 5 项 PCB DFM 物理体检** 与 **6 项确定性物理求解器**（含 DC-DC Buck 反馈 `plan_buck_feedback`、低阻检流 `I²R` 热耗与 `IPC-2152` 载流 `plan_current_shunt`、带载直流分压与半 LSB ADC 采样时钟校核），并同步识别嘉立创 SMT 扩展库阻容，提供同封装、同耐压/精度护栏的 Basic Part 无损降本平替。
>
> **2. AI Agent 核心能力与安全底线（4-Agent 协同 + 幻觉拦截自主反思）**
> 由 `TopologyAgent`、`EcoPlannerAgent`（11 项内部物理与实库核验工具）、`ExecutionBridgeAgent`（联动本机 `lceda-pro` CLI 双端校验）与 `HardwareAuditorAgent` 组成受控闭环。任何改版均在独立工作副本上执行，默认施加全板 `0.001 mil` 物理位姿与板框锁；当大模型出现封装错配（如 `0402` 误选 `0603`）、虚构假料号或越界位移时，审计器立即拦截并执行 `SHA-256` 字节级零损回滚，同时回传结构化纠错上下文触发第 2 轮自主反思并重查实库收敛通过。
>
> **3. 跨工程通用性与硬核 4 层板实机验证（7 种独立设计 · 8 项内置案例 + 4 块陌生大板盲测）**
> - **两块全新实机自研 4 层工业板（嘉立创专业版 4.1.123 实机建板、4 层布线与内电层实铜铺设，双端 SCH/PCB DRC 均 0 违例）**：
>   - `IndusDrive-4L`（`90×60mm` · 4 层 · 3 页原理图 · 66 器件 · 1,281 走线 · 131 过孔 · `STM32G431` + `TPS54331` 24V→5V + `LM358` 5A 检流 + `CAN`/`RS-485`）：精准检出 24V 欠压电容 `C2`、Buck 反馈飙升 `6.24V`（自动修为 `R4=39kΩ C23153 = 4.960V`）、CAN `10kΩ` 错端接（修为 `120Ω C22787`）与 `R9` 0603 `2.5W` 检流烧毁预警，原地自愈健康分 `17 → 88`、致命项 `3 → 0`、省换料费 `¥60`；
>   - `EdgeSense-S3-4L`（`80×55mm` · 4 层 · 2 页原理图 · 45 器件 · 1,069 走线 · 117 过孔 · `ESP32-S3-WROOM-1` + `CH224K` 20V PD + 双域 `3V3_AON`/`3V3_SW` + `BMP280`）：精准检出 `VBUS_20V` 欠压电容 `C3`、`3.61V` ADC 过压（修为 `R15=15kΩ C22809 = 2.61V`）、`3V3_AON → 3V3_SW` I²C 休眠倒灌，同时对 `CH224K` 专用 PD 芯片自动免误报，DFM 100/100。
> - **跨工程与多模型复用**：已在 `RA6E2` 官方板（省 `¥80`）、`BREATH-555`（健康分 `27 → 100`）、官方参考板（越界 `ROLLED_BACK` 回滚）、KiCad 迁移板、294 器件 4 层 LED 矩阵板以及第三方 `TraceveilV2 GPS`、`CANable Pro`（70 网 / 321 焊盘）、`H610`（1,060 器件）、`X86`（1,066 器件）上完成复现；支持 DeepSeek / OpenAI / Claude / xAI Grok 等 15 类模型无缝切换，低成本 `deepseek-chat` 实测全通。

---

## 二、评委一键复现命令清单

```powershell
# 1. 克隆并同步依赖
git clone https://github.com/aidileide/eprj3-eco-pilot.git
cd eprj3-eco-pilot
$env:ECO_NO_DOTENV='1'
uv sync --locked --extra dev

# 2. 启动 Web Studio v3.0（默认置顶 4 层工业板 IndusDrive-4L 与 EdgeSense-S3-4L 实机 3D 视图）
uv run --no-sync eco-pilot studio --host 127.0.0.1 --port 8766

# 3. 命令行直接复现 4 层板排雷自愈、MCP 配置与 410 项自动化测试
uv run --no-sync eco-pilot signoff examples/case6-indusdrive-4layer-power/board
uv run --no-sync eco-pilot signoff examples/case7-edgesense-s3-4layer-pd/board
uv run --no-sync eco-pilot mcp-config
uv run --no-sync pytest -q
```

---

## 三、多平台流量冲榜发布文案（必带官方话题）

### 1. B 站（横屏 16:9 · `EPRJ3-ECO-Pilot-v3.0_AllanVirtuoso_Agent_70s_1080p60.mp4`）
- **标题**：`DRC全绿却上电炸板？我用4个AI Agent接管嘉立创EDA，从零画出2块4层0-DRC工业板并自动排雷！`
- **简介**：
  > 参加 #嘉立创EDA AI生态热身赛 的开源 AI Agent 作品 **EPRJ3-ECO-Pilot v3.0**！
  > - ✅ 真实调用嘉立创专业版 CLI 从零构建 2 块 4 层 0/0 DRC 工业板（STM32G431 24V 伺服板 + ESP32-S3 20V PD 双电源域板）
  > - ✅ 4-Agent 协同 + 16 个 Stdio MCP 工具 + 幻觉拦截与 SHA-256 零损回滚自主反思闭环
  > - ✅ 专捕传统 DRC=0 漏报的 Buck 过压（6.24V→4.96V）、24V 电容击穿、2.5W 检流烧毁、3V3_AON/SW 休眠倒灌，并自动平替立创基础库省换料费
  > - 🔗 GitHub 全栈开源（MIT · 410 测试全绿）：https://github.com/aidileide/eprj3-eco-pilot
- **标签**：`#嘉立创EDA AI生态热身赛` `嘉立创EDA` `PCB设计` `AI Agent` `MCP` `开源硬件` `嵌入式`

### 2. 抖音 / 小红书 / 视频号（竖屏 9:16 · `EPRJ3-ECO-Pilot-v3.0_AllanVertical_9x16_70s_1080x1920_60fps.mp4`）
- **标题**：`传统DRC全绿照样烧板🔥 我让4个AI Agent直接接管嘉立创EDA画4层板+排雷！`
- **正文**：
  > 别再让 AI 瞎猜阻容乱改焊盘了！用嘉立创 EDA 专业版 CLI + 16 个 MCP 物理工具，做了个真正懂硬件物理的开源 4-Agent 平台👇
  > 1️⃣ 实机从零建出 2 块 4 层 0/0 DRC 工业板（STM32G431 伺服主板 + ESP32-S3 20V PD 无线节点）
  > 2️⃣ 专抓传统 DRC 漏报的致命雷：Buck 飙 6.24V、24V 放 16V 电容、5A 检流 2.5W 烧毁、双电源域 I²C 休眠倒灌
  > 3️⃣ 大模型一旦幻觉编造假料号或选错封装，审计器瞬间 SHA-256 回滚并逼它第 2 轮自主查实库改对！
  > 4️⃣ 6 块真板 + 千级器件主板压测，全栈开源直接白嫖：`github.com/aidileide/eprj3-eco-pilot`
  >
  > `#嘉立创EDA AI生态热身赛` `#硬件工程师` `#PCB设计` `#AIAgent` `#开源项目`

- **活动链接提交入口**：`https://oshwhub.com/activities/ai-hardware-tool-ecosystem/share`
