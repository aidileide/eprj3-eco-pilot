# EPRJ3-ECO-Pilot v2.7

面向嘉立创 EDA 的工程改版与投产复核工具。打开 `.eprj3` 工程后，按位号或网络定位风险，在独立副本中修改器件或走线，对照基线查看差异，导出 BOM、CPL 和离线签核报告。

> **公开主线版（v2.9 / 包内兼容版本 `2.7.0`）。** [多模型与基准回归评测报告](eval/benchmark_report.md)（含首轮 4 厂商及扩展 11 款国产推理/对话大模型 `6/6` 实测）和[验收表](docs/ACCEPTANCE_CHECKLIST.md)分别记录实测表现。请使用下方命令复验当前版本；规则分数、桌面 DRC 和实物验证分别记录。

## 从一个工作副本开始

准备 Python 3.11 或更高版本与 uv。Windows 可在仓库根目录双击 `Start-Studio.cmd`。首次准备虚拟环境可能需要下载依赖。工作台使用本机 8766 端口，默认规则模式无需模型密钥。手动启动可在仓库根目录打开 PowerShell，执行以下命令。

```powershell
$env:ECO_NO_DOTENV='1'
uv sync --locked --extra dev
uv run --no-sync eco-pilot studio --host 127.0.0.1 --port 8766
```

1. 打开默认 BREATH-555 样例，按 `/` 搜索 `R1`。点击条目定位，选择“设为锚点并分析”才会改变改版范围。
2. 在“改版复核”查看规则建议与换料试算。先记下计费单价和免收组数，再执行“检查并修复”。
3. 在基线和副本间切换，检查实际改动、剩余风险和约束。导出使用当前查看的版本。
4. 打开 Case 2，运行安全拦截测试，分别检查违规动作、回滚状态和摘要结果。选择“Agent 案例复核”可查看 Case 5 的历史轨迹与参数复算，回放不会重新请求模型。

![工作副本与基线对照](docs/assets/studio-review.png)

详细步骤见[工作台复核指南](docs/STUDIO_REVIEW.md)。[验收表](docs/ACCEPTANCE_CHECKLIST.md)列出各项复验方法和历史记录。

### 两分钟核对 Agent 工作流

用独立的 LoadTap 样例复验 MCP 工具。仓库附带的是可重复的脚本，脚本本身不调用大模型。它会比对原工程摘要、检查无解条件，并用独立的第二组参数测试改版和复算。结果写入新建的子目录。

~~~powershell
$env:ECO_NO_DOTENV='1'
uv run --no-sync python scripts/verify_agent_session.py --out runs/agent-check
~~~

默认在隔离副本做静态改版。遇到两端阻值不同，应拒绝继续计算。安装并打开嘉立创专业版客户端后，可在本地工程模式用同一命令加 `--live` 复核同步、逐脚网表、双端 DRC 和落盘的阻值。参见[复核记录](docs/DELIVERY_CHECKS.md)。

## 一、工程复核路径

```mermaid
flowchart TD
    A["载入工程与选择主板"] --> B["定位网络、器件与物料差异"]
    B --> C["复核规则证据与改版范围"]
    C --> D["在工作副本执行改版"]
    D --> E["核对差异、位置约束与间距"]
    E --> F["按需执行客户端格式校验与 DRC"]
    E --> G["审阅已执行的检查及未执行项"]
    F --> G
    G -->|违规| H["恢复快照并比对结构化文件摘要"]
    G -->|复核后| I["导出选定版本的 BOM、CPL 与离线报告"]
```

**三维复核** · 在工作台底部切换到「3D 预览」（窄屏见顶部，点「检查与改版」查看问题，点位号返回电路板），或打开 `http://127.0.0.1:8766/#3d`。拖动旋转、右键平移、滚轮缩放，按位号定位。板厚按 1.6 mm 示意，封装使用近似几何，不能代替 STEP 干涉检查。

**目标改版工作单（真大模型自主选工具 + 独立物理双检）** · 打开含分压拓扑的工程（如 [LoadTap 工作单](http://127.0.0.1:8766/?sample=loadtap&flow=eco#3d)）并点「目标改版」。配置外部/中转站大模型后，界面实时展示**大模型调用 9 项内置硬件工具轨迹 → 项目独立物理引擎二次复算对照 → 人工确认后原子写入工作副本**三步门禁（模型断流、缺密钥或提案与物理复算不符时立即停机报错，绝不静默降级）。支持联动本机嘉立创专业版同步 PCB、执行双端 DRC 与逐脚匹配，并在导出 BOM / CPL 时自动剔除明确不装配（DNP）器件。

**电源域上拉识别（第三方 GPS 实测）** · 识别 `3.3V_AON` 等常供电域上拉路径并支持一键 3D 定位，同时将 `3.3V_SW` 等开关电源域支路单独标为 `REVIEW` 交由工程师核对上电时序与跨域倒灌风险。

**封装与位号对照** · 在「物料」里核对原理图与 PCB 位号差异。三维预览和间距检查已统一按封装原点定位。[查看实测条件](docs/STUDIO_REVIEW.md#封装位置与位号差异)。

**真实主板引脚复核** · [准备公开样例](docs/STUDIO_REVIEW.md#公开主板的引脚复核) 后，打开 [H610](http://127.0.0.1:8766/?sample=h610&net=FAN1_TACH#3d) 或 [X86](http://127.0.0.1:8766/?sample=x86&net=FAN1_TACH#3d)。在右侧「分压试算」中查看直接连接和经电阻相邻的网络，点位号回到板上。

**桌面网表复核** · [四层胸牌实测](docs/STUDIO_REVIEW.md#嘉立创原理图网表和-pcb-逐脚复核)展示怎样用原理图 Protel2 网表核对 PCB 联网引脚，单列缺脚、错接与客户端 DRC 结论。

**ADC 时钟档位** · Agent 可调用 `plan_adc_clock` 同时核对离散采样周期、时钟偏差和最低速率，区分需要改阻、可保留原板和无解的情况。[复算示例](docs/STUDIO_REVIEW.md#adc-时钟档位与最低采样速率)。

**陌生工程与 ADC 复核** · 在 [已同步副本](http://127.0.0.1:8766/?sample=loadtap-verified&check=adc#3d) 对比 500、504 和 600 ns 的采集残差。也可[只读扫描自己的工程](docs/STUDIO_REVIEW.md#从网络开始)，查看分压候选、未建模支路和缺失证据。

**带载直流复核** · 在仓库根目录启动工作台，打开 [LoadTap 原板](http://127.0.0.1:8766/?sample=loadtap#3d) 或 [已同步副本](http://127.0.0.1:8766/?sample=loadtap-verified#3d)。在「检查结果」中选择固定负载 R45，输入 5 V、目标 2 V、偏差 2%，保留电阻 ±1%、输入 ±0%。试算后可定位候选器件、下载 ngspice 网表。详见[复核条件和限制](docs/STUDIO_REVIEW.md#带载分压与直流工作点)。

**空载分压试算** · 载入独立双电阻分压板后，选择输出网络、输入电压、目标及允许偏差，试算后查看候选再运行改版。MCP 工具 `analyze_voltage_divider` 可先只读求解。例如 `输入 5 V，输出 ADC_TAP 空载需要 1.67 V ±1%，只允许修改一个电阻。` 仅比较标称值，需另查电阻公差、负载和输入误差。已绑定采购料号的器件不自动改值。

## 二、规则、费用与 PCB 检查

规则依据工程中可见的标称值、网络连接、物料信息和几何数据给出提示。判断器件是否适用，还应复核器件手册、工作条件和电路用途。缺少证据时应把不确定项保留给工程师。

| 电路规则 | 复核内容 |
|---|---|
| `SIGNOFF-01` | USB-C 供电场景下 CC1、CC2 的偏置配置 |
| `SIGNOFF-02` | TP4056 的 PROG 电阻与设定电流 |
| `SIGNOFF-03` | 电池保护端与系统地之间的可疑连接 |
| `SIGNOFF-04` | I²C 总线的上拉证据。外接模块或疑似 SPI 复用等信息不足时，`REVIEW` 表示待确认，单列且不计通过 |
| `SIGNOFF-05` | LED 限流电阻和驱动方式 |
| `SIGNOFF-06` | 芯片去耦电容 |
| `SIGNOFF-07` | 启动与复位引脚的偏置 |
| `SIGNOFF-08` | 无源晶振两侧负载电容及适用条件 |
| `SIGNOFF-09` | 单引脚网络以及缺少采购料号的器件 |
| `SIGNOFF-10` | 扩展库阻容的基础库候选，需再核对额定值、精度、封装与库存 |

### 换料费如何估算

按扩展料组数试算，估算换料费为 `max(扩展料组数 − 免收组数, 0) × 每组费用`。默认每组 20 元、免收 0 组。假设有 12 组扩展料，其中 4 组可换成基础库料，费用变化如下。

| 每组费用 | 免收组数 | 改版前 | 候选全部采用后 | 估算差额 |
|---:|---:|---:|---:|---:|
| 20 元 | 0 | 240 元 | 160 元 | 80 元 |
| 20.50 元 | 10 | 41 元 | 0 元 | 41 元 |

工作台试算可调整计费条件。这里仅估算换料费，实际贴片收费、采购价和优惠以订单为准。导出时核对报告中的条件与选定版本。

### PCB DFM 与交付文件

| 项目 | 检查范围 |
|---|---|
| `DFM-01` | 从板框估算尺寸，按预设阈值提示。免费打样资格需在下单时确认 |
| `DFM-02` | 结合层数检查最小走线宽度 |
| `DFM-03` | 检查过孔钻孔与孔环 |
| `DFM-04` | 按器件中心与板边的距离提示装配风险 |
| `DFM-05` | 筛查细电源走线。调整线宽后检查与其他走线、过孔及同层异网贴片焊盘的二维净距 |

`export-pack` 输出 `jlcpcb_bom.csv`、`jlcpcb_cpl.csv` 和 `signoff_report.html`。导出后请核对位号、贴装面、旋转方向和缺料项。报告中出现 ECO 变更单或模型意见时，确认所用记录属于本次工程与版本。

## 三、五种设计、六项任务

**以下数据来自 v2.7 历史记录。** Case 0 与 Case 5 共用 BREATH-555 的设计。上一轮 294 器件胸牌与 Case 4 为同一设计。额外的引脚复核只补充证据，不增加独立样本数。

| 输入与任务 | 当时的记录 | 复验重点 |
|---|---|---|
| [Case 0 · BREATH-555 故障版](examples/case0-tapeout-rescue-autoheal/case_spec.json) | 健康分 27 → 100，严重项 3 → 0。桌面联动记录为 SCH 与 PCB 各 0 项 | 对照元件属性、40 个位置约束与换料假设。桌面结果须单独复验 |
| [Case 1 · RA6E2 开发板](examples/case1-ra6e2-mcu-devboard/case_spec.json) | 健康分 87 → 100，35 个位置约束，4 组换料候选 | 核对主 PCB、多 Part 去重与料号。默认费率下，Case 0 与 Case 1 各估算节省 80 元 |
| [Case 2 · 官方参考板](examples/case2-official-eprj3-rollback/case_spec.json) | 注入 L1 向右 45 mil、板框缩窄 120 mil 两个动作，触发 `ROLLED_BACK` | 核对两项违规、恢复结果和下文所列摘要范围。预期回滚属于任务达标 |
| [Case 3 · KiCad 迁移板](examples/case3-kicad-migrated-audit/case_spec.json) | 一跳影响范围为 C1、R2 | 检查主板筛选、复用模块、未绑料号和格式校验是否执行 |
| [Case 4 · 四层 LED 矩阵胸牌](examples/case4-4layer-294part-audit/case_spec.json) | 原理图 294 个去重位号，PCB 295 个封装记录，2475 段走线 | [逐脚复核](docs/STUDIO_REVIEW.md#复验四层-led-胸牌)中 693 个联网引脚匹配。客户端仍记录原理图警告和 PCB 网表错误，需要人工复核 |
| [Case 5 · BREATH-555 健康基线](examples/case5-agent-semantic-eco/case_spec.json) | 由 U1、U3 追踪到 R3、C5。历史样例使用 4.7 kΩ 与 10 µF | 对照 PROG 和 RAMP 连接、料号及计算条件。约 255 mA 与周期约为基线的 45.5% 均为计算结果 |

### 为什么要单独核对回滚摘要

Case 2 在工作副本中注入越界动作。快照用于恢复工程目录，SHA-256 比对限定在 `.eprj3`、`.esch2`、`.epcb2`、`.epan2`。该样例共 12 个文件，8 份结构化工程文件纳入摘要，3 份 `.ecfg` 和 1 份 `.evar` 未纳入。请分别查看 `rollback_triggered`、`rollback_verified` 及改版前后的摘要集合。

| v2.7 历史界面 · RA6E2 电源走线加宽 | v2.7 历史界面 · 电路问答 |
|---|---|
| ![RA6E2 加宽线段和间距复核](docs/assets/studio_dfm_widen.png) | ![电路问答示例](docs/assets/studio_ai_advisor.png) |

## 四、命令行与 MCP

在完成依赖同步的仓库根目录打开 PowerShell。以下示例使用规则模式，显式分开源工程、副本和报告。可在另一个终端保持工作台运行。

```powershell
$env:ECO_NO_DOTENV='1'
$source = 'examples/case0-tapeout-rescue-autoheal/buggy_board'
uv run --no-sync eco-pilot signoff "$source"
uv run --no-sync eco-pilot dfm examples/case4-4layer-294part-audit/board
uv run --no-sync eco-pilot eco "$source" --provider deterministic --instruction "投产前排雷与基础库省钱自愈" --work-dir runs/recheck/case0-work --out-dir runs/recheck/case0-report
uv run --no-sync eco-pilot export-pack examples/case1-ra6e2-mcu-devboard/board --out-dir runs/recheck/case1-baseline
```

CLI `eco` 与 MCP `run_safe_eco` 默认建立独立副本。显式指定的工作目录应位于源目录之外，两者不能相同或互相包含。重复运行时以实际返回的副本路径为准。上面的导出命令选取 Case 1 原始基线，要导出 Case 0 改版结果请换成实际副本目录。直接使用 Python API 时须单独检查 `work_dir`，显式传入源目录本身会原位操作。

### 4.1 接入 MCP 宿主

执行 `uv run --no-sync eco-pilot mcp-config`，将输出配置加入宿主并重载。通过 `tools/list` 检查以下 **14 个工具**，参数和操作顺序见 [Agent Skill](skills/eprj3-eco-pilot/SKILL.md)。

| 用途 | 工具 |
|---|---|
| 工程与环境 | `list_benchmark_cases`、`doctor_lceda` |
| 规则、物料和拓扑 | `signoff_eprj3`、`inspect_eprj3_bom_cost`、`compute_eco_impact`、`inspect_net_topology` |
| 分压与采样 | `discover_dividers`、`analyze_voltage_divider`、`plan_divider_dc`、`plan_adc_sampling`、`plan_adc_clock` |
| 问答、改版及导出 | `ask_eprj3_question`、`run_safe_eco`、`export_jlcpcb_pack` |

请分开查看 `status` 与 `verification.code`。前者记录流水线执行结果。后者记录验证范围，包括 `STATIC_ONLY` 静态检查、`SYNC_REQUIRED` 待同步核对、`LIVE_PARTIAL` 实机证据不全、`LIVE_VERIFIED` 双端 DRC 与联网引脚严格核对通过，以及回滚状态。单独看到 `PASSED` 不能推断 PCB 已同步或可直接投产。MCP 的 `keep_window_open=false` 可让桌面端在验证后关闭本次测试会话。

### 4.2 模型与桌面联动

快捷入口和本页命令通过 `ECO_NO_DOTENV=1` 跳过自动加载本地配置文件，仍可读取已设置的进程环境变量。独立宿主启动的 MCP 进程要在宿主配置中单独设置。选用外部服务前请确认工程上下文可以发送、凭据有效且费用可接受。详见[服务配置说明](docs/STUDIO_REVIEW.md#scnet-与密钥)。

桌面格式校验和 DRC 依赖 `lceda-pro` 及相应客户端环境。先用 `uv run --no-sync eco-pilot doctor` 检查环境，再按[验收表](docs/ACCEPTANCE_CHECKLIST.md)运行可选联动。缺少客户端或未执行联动时，不应填写“DRC 零错误”。

## 五、模型服务与历史评测

[历史报告](eval/benchmark_report.md)记录 2026-12-06 的六项任务。规则基线获得 5/6，Case 5 为 `RULE_LIMIT`。DeepSeek、Anthropic 兼容接口、OpenAI 兼容接口及 Grok 各有一条 6/6 记录，另有九条跳过。计分依据为是否符合预期，包括 Case 2 的预期回滚。当前分支提供的服务选项与历史参与评测的模型范围不同。

### 5.1 复跑规则基线

```powershell
$env:ECO_NO_DOTENV='1'
uv run --no-sync pytest -q
uv run --no-sync eco-pilot run-cases --provider deterministic --out-dir runs/recheck/cases
uv run python eval/run_benchmark.py --providers deterministic --json-out runs/recheck/results.json --md-out runs/recheck/report.md
```

检查 `runs/recheck/cases/cases_summary.json` 及逐案报告，分开记录执行状态和任务结论。规则复跑不验证在线模型效果。新报告写入 `runs/recheck/`，保留 `eval/` 的历史文件。多次复验需要留档时请为每次运行指定不同输出目录。

### 5.2 如何复核 Case 5

历史样例回放使用既有选型，在内存副本中复算目标，不会重跑整套物理验证。实际模型任务须另行选择可用服务。请核对 R3 和 C5 是否在目标网络上，改动数量与料号是否符合用例要求，并区分历史参数、计算值和样板测量值。

## 六、目录与材料

| 路径 | 用途 |
|---|---|
| [Start-Studio.cmd](Start-Studio.cmd) · [pyproject.toml](pyproject.toml) · [uv.lock](uv.lock) | 启动入口、项目依赖与锁定版本 |
| [工作台复核指南](docs/STUDIO_REVIEW.md) · [验收表](docs/ACCEPTANCE_CHECKLIST.md) | 交互步骤、案例输入、复验方法与已知限制 |
| [参赛材料草稿](docs/PROPOSAL_FORM.md) | 历史表单参考与活动页入口 |
| [examples](examples/) · [eval](eval/) · [scripts](scripts/) | 案例、评测与辅助复验脚本 |
| [src/eprj3_eco_pilot](src/eprj3_eco_pilot/) · [tests](tests/) | 工程解析、规则、改版、工作台及自动化测试 |
| [Skill](skills/eprj3-eco-pilot/SKILL.md) · [CI 配置](.github/workflows/ci.yml) · [许可证](LICENSE) | MCP 工具调用、持续集成与授权信息 |

#嘉立创EDA AI生态热身赛
