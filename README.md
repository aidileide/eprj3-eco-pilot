# EPRJ3-ECO-Pilot v3.0

面向嘉立创 EDA 专业版（JLCEDA Pro / `.eprj3`）的 **4-Agent 物理排雷、受控改版（ECO）与投产复核平台**。打开 `.eprj3` 工程后，系统自动构建拓扑与物理约束锁，调用电力电子与模拟/数字物理求解器定位传统 `DRC = 0` 漏报的致命隐患，在独立工作副本中执行受控改版、幻觉拦截与 SHA-256 零损回滚，并联动本机嘉立创专业版完成双端 DRC、逐脚网表复核及 BOM / CPL / 离线 HTML 签核交付包导出。

> **公开主线版（v3.0 / 包内兼容 API 版本 `2.7.0`）**：新增两块基于嘉立创专业版 `4.1.123` 官方系统库从零设计并实机验收 **SCH/PCB 0/0 DRC** 的 4 层工业混合信号板（`IndusDrive-4L`、`EdgeSense-S3-4L`）、电力电子物理求解引擎（`power_electronics.py`）、`SIGNOFF-11/12/13` 工业排雷规则、`16` 个 Stdio MCP 工具、`11` 个内部 Agent 物理工具及哑光炭黑 × 酸橙绿 `#D9FF42` Web Studio v3.0 3D 工作台，全量自动化回归 **`410/410` 通过**。历史多模型横评与验收方法详见 [多模型评测报告](eval/benchmark_report.md)、[验收表](docs/ACCEPTANCE_CHECKLIST.md) 与 [参赛提交与复现清单](docs/COMPETITION_SUBMISSION_v3.md)。

| Web Studio v3.0 · 4 层工业主板 `IndusDrive-4L` 实机 3D | Web Studio v3.0 · 4 层无线 PD 板 `EdgeSense-S3-4L` 实机 3D |
| --- | --- |
| ![IndusDrive-4L 3D 预览](docs/assets/v3_studio_indusdrive_3d.png) | ![EdgeSense-S3-4L 3D 预览](docs/assets/v3_studio_edgesense_3d.png) |

| 嘉立创专业版实机 0/0 DRC · `IndusDrive-4L` (4L · 66 器件) | 嘉立创专业版实机 0/0 DRC · `EdgeSense-S3-4L` (4L · 45 器件) |
| --- | --- |
| ![IndusDrive-4L 官方 PCB](docs/assets/v3_indusdrive_4l_pcb.png) | ![EdgeSense-S3-4L 官方 PCB](docs/assets/v3_edgesense_s3_4l_pcb.png) |

---

## 一、快速启动 Web Studio v3.0（从一个独立工作副本开始）

准备 Python 3.11+ 与 `uv`。Windows 可在仓库根目录直接双击 `Start-Studio.cmd`，或运行：

```powershell
$env:ECO_NO_DOTENV='1'
uv sync --locked --extra dev
uv run --no-sync eco-pilot studio --host 127.0.0.1 --port 8766
```

1. 打开 `http://127.0.0.1:8766/#3d`，默认置顶载入 **4 层工业旗舰主板 `IndusDrive-4L`（66 器件 · 1,281 走线 · 131 过孔）** 与 **4 层无线 PD 节点 `EdgeSense-S3-4L`（45 器件 · 1,069 走线 · 117 过孔）**。
2. 鼠标拖拽即可旋转实时 Three.js 3D 电路板，按 `/` 搜索位号（如 `R4`、`C2`、`R9`、`R17`、`R15`）点击定位，右侧直接查看 `SIGNOFF-11/12/13` 物理核算证据与换料试算。
3. 点击右上角 **酸橙绿运行按钮** 在独立副本中执行 4-Agent 受控排雷与基础库降本自愈（`IndusDrive-4L` 健康分 `17 → 88`、致命项 `3 → 0`、立省 `¥60`，全部 66 颗封装 `0.00 mil` 锁死）；随后在基线/改版后之间一键对照并导出投产包。
4. 切换到 Case 2 运行安全拦截测试（注入 `L1 +45 mil` 与板框 `-120 mil`），核对 `ROLLED_BACK` 与改版前后结构化文件 `SHA-256` 字节级一致。

![IndusDrive-4L 实机一键自愈前后对比](docs/assets/v3_studio_indusdrive_healed.png)

### 两分钟核对 MCP 与 Agent 工作流

```powershell
$env:ECO_NO_DOTENV='1'
uv run --no-sync pytest -q
uv run --no-sync python scripts/verify_agent_session.py --out runs/agent-check
```

---

## 二、4-Agent 闭环架构与核心能力

```mermaid
flowchart TD
    A["1. TopologyAgent<br/>解析多页 .esch2/.epcb2 · 1-hop 影响子图 · 0.001 mil 物理锁"] --> B["2. EcoPlannerAgent<br/>调用 11 项内部物理求解与立创实库核验工具"]
    B --> C["3. ExecutionBridgeAgent<br/>SHA-256 快照 · 原子写回副本 · 联动 lceda-pro 双端验证"]
    C --> D["4. HardwareAuditorAgent<br/>封装/料号防幻觉门禁 · 0.001 mil 漂移审计 · 电气复核"]
    D -->|"拦截幻觉 / 封装错配 / 越界位移"| E["SHA-256 零损回滚<br/>回传 auditor_feedback_retry 触发自主反思"]
    E -->|"Round 2 自主重查实库"| B
    D -->|"全项通过"| F["导出嘉立创 BOM / CPL CSV 与离线 HTML 签核报告"]
```

- **真实自主反思防幻觉闭环**：当大模型初稿出现“给 0402 焊盘选错 0603 料号”或“幻觉编造不存在的 `C99999999`”时，`HardwareAuditorAgent` 立即拦截、触发 `SHA-256` 快照回滚并回传结构化报错，引导 `EcoPlannerAgent` 在第 2 轮自主重查实库并修正通过。
- **电力电子与混合信号物理求解（`power_electronics.py`）**：
  - `plan_buck_feedback`：按 13 款主流 DC-DC 芯片手册 `Vref`（如 `TPS54331 = 0.800V`）核算最坏公差输出，穷举单阻 E24 方案并优选嘉立创基础库；
  - `plan_current_shunt`：核算低阻检流电阻 `I²R` 热功耗降额、后端运放 ADC 饱和边界与 `IPC-2152` 载流最小线宽；
  - 结合既有 `discover_dividers` / `plan_divider_dc` / `plan_adc_sampling` / `plan_adc_clock`，覆盖直流分压、半 LSB RC 采集残差与离散采样时钟档位。
- **电源域与跨域倒灌识别**：准确区分 `3V3_AON` 常供域与 `3V3_SW` 休眠开关域，既支持第三方 GPS 盲测，也在 `EdgeSense-S3-4L` 上精准揪出 `BMP280(3V3_SW)` 被 `R12/R13` 错拉至 `3V3_AON` 的休眠倒灌风险。

---

## 三、13 大投产排雷规则 + 5 项 PCB DFM 物理体检

| 电路规则 | 复核内容（专捕传统 `DRC = 0` 漏报隐患） |
| --- | --- |
| `SIGNOFF-01` | USB-C `CC1/CC2` 5.1kΩ 下拉偏置检查；自动识别 `CH224K/STUSB4500/TPS25750` 等专用 PD 协议芯片避免误报 |
| `SIGNOFF-02` | TP4056 `PROG` 恒流充电电阻与超流过热检查 |
| `SIGNOFF-03` | 锂电保护负极 `BAT_N` 与系统 `GND` 隔离及 0Ω 误桥接检查 |
| `SIGNOFF-04` | I²C 总线上拉证据、SPI 显示复用消歧与电源域 `REVIEW` 单列 |
| `SIGNOFF-05` | 离散 LED 限流电阻过流烧灯检查（自动豁免矩阵驱动芯片） |
| `SIGNOFF-06` | 有源芯片 100nF 高频去耦电容配置检查 |
| `SIGNOFF-07` | MCU `BOOT0` / `NRST` 防悬空偏置电阻检查 |
| `SIGNOFF-08` | 无源晶振两侧对称对地负载电容检查 |
| `SIGNOFF-09` | 单引脚悬空网络与未关联立创料号排查 |
| `SIGNOFF-10` | 嘉立创 SMT 扩展库识别与同封装 Basic Part 无损降本平替（耐压/精度双守门） |
| **`SIGNOFF-11` / `11B`** | **高压轨（≥12V）电容耐压不足、高压 ADC 遥测分压超 3.3V MCU 耐压红线，以及 `*_AON → *_SW` 双电源域 I²C 休眠倒灌审计** |
| **`SIGNOFF-12`** | **开关电源 DC-DC Buck 反馈分压物理核算（基于 `Vref` 实算输出电压，自动给出 E24 单阻基础库修正）** |
| **`SIGNOFF-13` / `13B`** | **工业现场总线 CAN / RS-485 `120Ω` 差分终端匹配检查 & 毫欧检流电阻 `I²R` 小封装过热烧毁预警** |

**PCB DFM 体检（`DFM-01` ~ `DFM-05`）**：自动识别 `2/4/6/8` 层叠构（支持内电层 `L15/L16` `POUR` 识别）、板框免费打样尺寸、最小线宽、过孔孔环、板边器件安全距离与细电源线二维净距加粗校验。

---

## 四、7 种独立硬件设计 · 8 项内置基准案例 + 千级器件陌生主板盲测

| 内置案例 | 硬件架构与规模 | 实测核心能力与验收结果 |
| --- | --- | --- |
| **[Case 6 (旗舰) · IndusDrive-4L](examples/case6-indusdrive-4layer-power/case_spec.json)** | **4 层 · 90×60mm · 66 器件 · 3 页原理图**<br>`STM32G431` + `TPS54331` 24V→5V + `LM358` 5A 检流 + `CAN` + `RS-485` + `USB-C` | 嘉立创实机 **SCH/PCB 0/0 DRC**（1,281 走线 / 131 过孔 / `L15 GND` + `L16 3V3` 实铜）；检出 24V 欠压电容 `C2`、Buck 飙升 `6.24V`（`R4→39k=4.96V`）、CAN `10kΩ` 错端接（`R17→120Ω`）、`R9 2.5W` 检流烧毁预警，原地自愈 `17 → 88`、致命项 `3 → 0`、立省 `¥60` |
| **[Case 7 (无线PD) · EdgeSense-S3-4L](examples/case7-edgesense-s3-4layer-pd/case_spec.json)** | **4 层 · 80×55mm · 45 器件 · 2 页原理图**<br>`ESP32-S3-WROOM-1` + `CH224K` 20V PD + 双 `ME6211` (`3V3_AON`/`3V3_SW`) + `BMP280` | 嘉立创实机 **SCH/PCB 0/0 DRC · DFM 100**（1,069 走线 / 117 过孔 / 天线伸出板边净空）；检出 20V 欠压电容 `C3`、20V ADC `3.61V` 过压（`R15→15k=2.61V`）、`3V3_AON → 3V3_SW` 休眠倒灌、`CH224K` 自动免误报，原地自愈致命项归零、立省 `¥60` |
| [Case 0 · BREATH-555 故障版](examples/case0-tapeout-rescue-autoheal/case_spec.json) | 2 层 · 40 器件 · USB-C + TP4056 + NE555 | 3 项 0-DRC 致命雷 + 4 组扩展库自愈，健康分 `27 → 100`、立省 `¥80` |
| [Case 1 · RA6E2 官方开发板](examples/case1-ra6e2-mcu-devboard/case_spec.json) | 2 层 · 35 器件 · 瑞萨 RA6E2 MCU | 4 组 0402 扩展库平替为 Basic Part 立省 `¥80`，健康分 `87 → 100`，35 颗封装 0 漂移 |
| [Case 2 · 官方参考板安全回滚](examples/case2-official-eprj3-rollback/case_spec.json) | 2 层官方示例板 | 注入 `L1 +45 mil` & 板框 `-120 mil` 越界动作，触发 `0.001 mil` 物理锁拦截 `ROLLED_BACK` 与 `SHA-256` 100% 字节级一致 |
| [Case 3 · KiCad 迁移工程审计](examples/case3-kicad-migrated-audit/case_spec.json) | KiCad 迁移 `.eprj3` | 主板自动筛选、1-hop 影响子图与未绑料号只读审计 |
| [Case 4 · 四层 294 器件 LED 矩阵](examples/case4-4layer-294part-audit/case_spec.json) | 4 层 · 294 器件 · 2,475 走线 · 2,900 过孔 | 大板全拓扑解析、300 项物理位姿冻结与 693 联网引脚 Protel2 逐脚核对 |
| [Case 5 · 开放语义物理改版](examples/case5-agent-semantic-eco/case_spec.json) | BREATH-555 健康基线（LLM 语义推理） | 大模型从芯片锚点追踪 `PROG`/`RAMP` 自主推导 `R3`/`C5` 阻容，离线规则如实拒改 |

**第三方陌生工程跨架构盲测**：已在 `TraceveilV2`（4 层 GPS 双电源域）、`CANable Pro`（70 网 / 321 联网焊盘同号多焊盘 Protel2 严格匹配）、`H610`（1,060 器件主板）与 `X86`（1,066 器件工控板）上完成通用性验证，详情见 [工作台复核指南](docs/STUDIO_REVIEW.md)。

---

## 五、命令行与 16-Tool 标准 MCP Server

### 5.1 命令行复现示例

```powershell
$env:ECO_NO_DOTENV='1'
# 1) 4 层工业旗舰主板排雷与自愈
uv run --no-sync eco-pilot signoff examples/case6-indusdrive-4layer-power/board
uv run --no-sync eco-pilot eco examples/case6-indusdrive-4layer-power/board --provider deterministic --instruction "投产前工业级排雷与降本自愈" --work-dir runs/recheck/case6-work --out-dir runs/recheck/case6-report

# 2) 4 层无线 PD 节点排雷与 DFM 体检
uv run --no-sync eco-pilot dfm examples/case7-edgesense-s3-4layer-pd/board
uv run --no-sync eco-pilot signoff examples/case7-edgesense-s3-4layer-pd/board

# 3) 全量 8 用例回归与 410 项自动化测试
uv run --no-sync pytest -q
uv run --no-sync eco-pilot run-cases --provider deterministic --out-dir runs/recheck/cases
```

### 5.2 接入 MCP 宿主（16 个标准 Stdio MCP 工具）

执行 `uv run --no-sync eco-pilot mcp-config`，将配置粘贴至 Claude Code / Codex / Antigravity / DeepSeek Harness / Hermes 等宿主后，通过 `tools/list` 即可发现全部 **16 个 MCP 工具**（完整参数规范见 [Agent Skill](skills/eprj3-eco-pilot/SKILL.md)）：

| 类别 | MCP 工具列表 |
| --- | --- |
| 工程与桌面桥接 | `list_benchmark_cases`、`doctor_lceda` |
| 规则、物料与拓扑 | `signoff_eprj3`、`inspect_eprj3_bom_cost`、`compute_eco_impact`、`inspect_net_topology` |
| **电力电子与模拟求解（6 项）** | `discover_dividers`、`analyze_voltage_divider`、`plan_divider_dc`、`plan_adc_sampling`、`plan_adc_clock`、**`plan_buck_feedback`**、**`plan_current_shunt`** |
| 问答、受控改版与交付 | `ask_eprj3_question`、`run_safe_eco`、`export_jlcpcb_pack` |

---

## 六、多模型兼容性与项目目录

- **多厂商模型无缝切换**：统一接入 OpenAI / Anthropic / DeepSeek / xAI Grok / 智谱 / 通义 / 月之暗面 / 豆包 / 硅基流动 / SCNet 等 15 类模型接口；实测 DeepSeek、Claude、OpenAI、xAI Grok 及多款国产模型在基准套件上均达成满分（低成本 `deepseek-chat` 即可稳定全通，见 [benchmark_report.md](eval/benchmark_report.md)）。
- **目录速查**：
  - [Start-Studio.cmd](Start-Studio.cmd) · [pyproject.toml](pyproject.toml) · [uv.lock](uv.lock)：一键启动入口与锁定依赖
  - [src/eprj3_eco_pilot](src/eprj3_eco_pilot/) · [tests](tests/)：4-Agent 核心引擎、物理求解器、Web Studio 与 `410` 项自动化测试
  - [examples](examples/)：7 种独立设计的 8 项 `.eprj3` 基准板（含 2 块自研 4 层 0-DRC 工业板）
  - [docs/COMPETITION_SUBMISSION_v3.md](docs/COMPETITION_SUBMISSION_v3.md) · [docs/STUDIO_REVIEW.md](docs/STUDIO_REVIEW.md) · [docs/ACCEPTANCE_CHECKLIST.md](docs/ACCEPTANCE_CHECKLIST.md)：参赛提交成稿、交互复核指南与验收清单
  - [skills/eprj3-eco-pilot/SKILL.md](skills/eprj3-eco-pilot/SKILL.md) · [.github/workflows/ci.yml](.github/workflows/ci.yml) · [LICENSE](LICENSE)：Agent Skill、CI 与 MIT 开源协议

`#嘉立创EDA AI生态热身赛`
