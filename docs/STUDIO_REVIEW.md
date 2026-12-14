# 工作台复核指南

适用于当前公开主线版本（包内兼容版本号保持 `2.7.0`）。多模型与规则回归记录见 `eval/benchmark_report.md`。

## 启动

Windows 双击根目录的 `Start-Studio.cmd`。已安装依赖时直接使用项目的 .venv。新环境需要 Python 3.11 以上与 uv，首次启动通过锁文件安装依赖。默认只监听本机 8766 端口。浏览器打开 http://127.0.0.1:8766 。关闭命令窗口或按 Ctrl+C 停止。

其他平台可以用以下命令启动。

```sh
uv sync --locked --extra dev
ECO_NO_DOTENV=1 uv run --no-sync eco-pilot studio --host 127.0.0.1 --port 8766
```

快捷启动会跳过自动读取本地密钥文件，仍能读取明确设置的进程环境变量。模型和桌面联动均可保持关闭。运行改版会写入 runs/studio 下的独立工作副本。请保留原始工程备份，投产前务必复核。

## 三条可以直接验证的操作路径

### 1. BREATH-555 的改版差异

1. 保持离线规则模式，打开默认呼吸灯示例。按 / 查找 R1 或 R9，点击条目仅定位。要修改任务范围，请在器件卡中明确选择“设为锚点并分析”。
2. 在“改版复核”查看规则建议。输入每组 20.50 元、免收 10 组。12 组扩展料中可替换 4 组，计费从 2 组变成 0 组，预计节省 41 元。导出的签核报告会写明这套假设。顶部健康概览仍按默认 20 元、免收 0 组显示。
3. 点击“检查并修复”。原板 3 项严重问题应消除。改版复核里蓝色框表示规格变化，黄色框表示其他属性变化。可隐藏标记、按位号定位、切换原始基线和副本。示例涉及 4 处规格变更及 7 处其他变更。
4. “导出”针对当前查看的版本。切回基线时导出的是原版。试算只评估当前版本剩余的替代机会，想看改版前的节省空间请切回基线。

### 2. Agent 历史样例

点击画布上方“Agent 案例复核”，无需配置模型。选择 PROG 或 RAMP 可在布局中高亮线路，点击位号定位。

| 任务 | 复核方式 | 预期 |
|---|---|---|
| U1 充电电流 | 确认 PROG 与 GND 焊盘、R3 同封装和料号，按样例给定公式计算 | 3 kΩ → 4.7 kΩ，约 255.3 mA |
| U3 闪烁周期 | 确认 RAMP 与 GND 焊盘、C5 料号及 R8 × C5 相对基线的比例 | 22 µF → 10 µF，周期约为原来的 45.5% |

历史摘要来自 v25_case5_probe 中的一次通过记录，保留位号、参数、工具名称、耗时及约束数量。复核时在内存副本重建参数，调用当前语义验收程序。没有重新请求外部模型，也没有重新执行整套物理验证。电流、周期均为计算值。需通过仿真、样板测试和实际选料确认最终效果。

运行本次真实任务需要先配置可用的模型。编辑样例指令后将按自定义任务处理，原样例的专项断言仅对原始任务生效。

### 3. 约束拦截

从工程选择器打开 Case 2，运行安全拦截测试。查看“改版复核”中的位移、板框违规项及回滚摘要。只有回滚校验通过才显示摘要一致。执行日志保留失败原因。

## SCNet 与密钥

- 工作台内置 SCNet（按量服务），地址固定为 https://api.scnet.ai/api/llm/v1 。设置中选 AI Agent，再选 SCNet，填写通用密钥和账户支持的模型 ID。默认示例 Qwen3-30B-A3B，可通过 SCNET_MODEL 覆盖。SCNET_API_KEY 仅放在运行环境中。未验证账户模型权限，工具调用能力取决于所选模型。工作台不会自动将该通道切到其他中转站。默认全厂商跑分不包含 SCNet。
- Token Plan 套餐密钥仅在支持的交互式客户端配置。工作台的“模型与工具设置”里展开 MCP 设置，复制配置到支持 MCP 的客户端，在客户端选择 SCNet。套餐密钥无需传给本项目。可先调用只读检查工具验证连接。
- 已公开的密钥请立即重置。请勿在聊天、代码、命令行参数或报告中粘贴新密钥。模型可能接收任务和工程上下文，涉及保密设计时请使用本地规则。
- [SCNet 接入与使用范围](https://www.scnet.ai/ac/openapi/doc/2.0/moduleapi/tutorial/quickstart.html) · [套餐常见问题](https://www.scnet.ai/ac/openapi/doc/2.0/zh/moduleapi/plans/faq.html) · [模型接口](https://www.scnet.ai/ac/openapi/doc/2.0/zh/moduleapi/api/chat.html)

## 复验

```sh
uv run pytest -q
```

重点回归文件为 tests/test_studio_review.py。模型测试通过本地模拟响应检查请求路径、认证头和返回值解析。桌面端实机 DRC、SCNet 在线推理、生产报价和硬件实测属于独立验证项。

## 带载分压与直流工作点

从仓库根目录启动工作台，打开 [LoadTap 原板](http://127.0.0.1:8766/?sample=loadtap#3d) 或 [导入变更后的工程](http://127.0.0.1:8766/?sample=loadtap-verified#3d)。这两份工程由本项目构造，用于复验，未计入历史评测。路径分别为 eval/LoadTap-checked 和 eval/LoadTap-verified。工作台窄屏先点「检查与改版」。

1. 打开「分压试算与公差复核」。选择 MON_OUT，输入 5 V，目标 2 V，选择固定负载 R45。板上 R26 与 R45 并联，二者都可以作为对地支路，必须由设计者指定哪个不可改。
2. 目标设为 ±1%，电阻默认 ±1%，输入 ±0%。原板仅改一颗未绑定采购料号的电阻时，E24 范围内找不到全公差解。目标放宽到 ±2% 后，286 种非原值替换中只有 R81 从 12 kΩ 改到 9.1 kΩ 满足条件。两个目标需分别评估，程序不会自行放宽要求。
3. 点击位号在 3D 或 PCB 上定位。浅绿区间表示目标，横条表示输出范围。原板标称 1.66667 V，已同步副本标称约 1.98675 V，估算范围为 1.96286 至 2.01075 V。电路中各阻值公差使用 Name 和 Value 的明确标注，缺失才采用输入假设。两端标注相互冲突时拒绝计算。
4. 下载网表后，在装有 ngspice 的本机运行下面的命令。before 和 after 分别对应当前和候选，nom、lo、hi 依次代表标称、最低和最高输出。无候选时只有当前状态。

~~~sh
ngspice -n -b divider-dc.cir
~~~

### Agent 调用

MCP 工具 plan_divider_dc 读取工程和结构化约束，返回 keep、propose 或 no_solution。只读规划不会修改文件、调用网络或启动仿真程序。参数示例见下方。工作台接口为 POST /api/project/divider/dc。

~~~json
{"project_dir":"eval/LoadTap-checked","tap":"MON_OUT","vin":5,"target":2,"percent":2,"load_ref":"R45","resistor_pct":1,"vin_pct":0}
~~~

- 仅适用于独立双电阻分压，可指定一个固定对地电阻。外接负载填 load_ohm，按精确值计算。板载填 load_ref，按元件公差计算。两者不能同时指定。连接器和测试点假设高阻，板载并联支路不明时拒绝求解。
- 只筛选 10 Ω 至 9.1 MΩ 的单阻 E24 替换。按最大电压误差排序。同分优先总阻值更大的组合。假设替换件维持相同公差。采购料号锁定、未知负载、缺失标签和冲突属性均可能限制求解。无解仅指当前条件和搜索范围。
- 引脚交叉检查只覆盖无旋转、无镜像、两脚符号与带标签的导线端点。unchecked_refs 列出尚未逐脚复核的器件。计算不覆盖动态 ADC 采样、漏电、温漂、额定功率或实板测试。3D 使用简化封装和位号避让，权威位置以工程文件为准。
- 旧版空载标称改版流程仍独立。直流建议需审核后另行改版，随后在嘉立创导入变更，同步原理图和 PCB，复跑 DRC 与直流试算。演示板 5 个器件未绑定采购料号，不能直接视作量产签核。

## 陌生工程与 ADC 采集时间

### 从网络开始

在仓库根目录运行以下命令。把目录换成自己的工程即可。省略 --details 时只打印汇总。MCP 客户端也可先调用 discover_dividers，参数为 project_dir。

~~~powershell
uv run python scripts/scan_dividers.py eval/LoadTap-checked --details
~~~

只读扫描 PCB 焊盘网络，查找两至三颗电阻共点且至少一端接 GND 的网络。位号按 R 加数字识别。连接器和测试点按高阻处理。发现其他负载、输入不明确或原理图引脚证据不足时，查看 review 原因并核对原图。choose_load 表示需人为确认哪颗是固定负载。candidate 仅表示拓扑可供试算。结果不能用作整板缺陷率，未命中也不能说明电路正确。

用 [嘉立创 easyeda-viewer 的公开样例](https://github.com/easyeda/easyeda-viewer/tree/6afb7258e8e46bd636240e8113a48a883f9488f8/samples) 复测。将该版本的 samples 目录放在本地，传入 H610-eprj3 与 X86-PC-eprj3 两个子目录。前者 34 页原理图、1060 个 PCB 器件、1046 个有名焊盘网络，后者分别为 36、1066、1105。分别命中 14 和 19 个待核网络，全部需人工复核。例如 FAN1_TACH 还连接了 SU3，不能直接套用纯电阻模型。这两项验证了读取及拒绝能力，尚无人工标注可衡量召回率。

### 同一块板，直流合格仍可能采样不足

打开 [LoadTap 已同步副本](http://127.0.0.1:8766/?sample=loadtap-verified&check=adc#3d)。输入 5 V，输出目标 2 V ±2%，R45 为固定负载，电阻公差 ±1%。假设 12 位 ADC、3.3 V 满量程、12 pF 采样电容和 1 kΩ 开关电阻。这些是实验输入，未从 MCU 手册自动推断。

1. 有效采集时间为 500 ns 时，最坏残差约 0.528 LSB，超出半个 LSB。
2. 点击「试算 504 ns」。理论下限约 503.031 ns，503 ns 仍不足。504 ns 是模型下最短整纳秒窗口。另试 600 ns 可查看余量。
3. 回到 [原板](http://127.0.0.1:8766/?sample=loadtap&check=adc#3d)，选 600 ns。求解器枚举 286 种单阻改法，只有 R81 换为 9.1 kΩ 同时满足本次试算的三项条件。比较两板的瞬态网表。

MCP 工具 plan_adc_sampling 和工作台 POST /api/project/divider/adc 接受以下字段。timing_trial 是原条件无解时的独立复算，原 decision 保持不变。unchecked_refs 非空时须另验引脚。生成网表不会执行外部程序。

~~~json
{"project_dir":"eval/LoadTap-verified","tap":"MON_OUT","vin":5,"target":2,"percent":2,"load_ref":"R45","resistor_pct":1,"vin_pct":0,"bits":12,"reference_v":3.3,"sample_pf":12,"switch_ohm":1000,"acquisition_ns":500}
~~~

按 [Microchip 对采集时间的说明](https://onlinedocs.microchip.com/oxy/GUID-CDC7FB8C-8AE7-4D58-956F-BD0E8F76F317-en-US-2/GUID-8C0F2053-AC7F-4381-8A01-3025E69D28AA.html) 采用半个 LSB 作为采集残差上限。理想满量程阶跃模型取最大戴维南源阻抗，时间常数为 (Rth + R开关) × C采样，下限为 (位数 + 1) × ln(2) × 时间常数。此处只算充电时间，未覆盖放大器、漏电、外部电容、温漂或转换开销。应按具体芯片核对可选时钟档位、吞吐量及实测波形。

### 独立复验

第一条命令需安装 ngspice。第二条需本机安装并启用 [嘉立创 EDA CLI](https://prodocs.lceda.cn/cn/api/guide/cli.html)，会创建新工作副本并调用桌面 EDA，检查改版、导入 PCB、原理图和 PCB 的 DRC 结果以及磁盘回读。它只对 LoadTap 验证板运行。两条命令均无需模型密钥。

~~~powershell
uv run python scripts/verify_adc_sampling.py --out runs/adc --ngspice ngspice
uv run python scripts/check_live_loadtap.py --out runs/live-loadtap
~~~

## 公开主板的引脚复核

取 [easyeda-viewer 的固定版本](https://github.com/easyeda/easyeda-viewer/tree/6afb7258e8e46bd636240e8113a48a883f9488f8/samples) 下的两个样例文件夹，分别放在仓库根目录的 runs/review-samples/H610-eprj3 和 runs/review-samples/X86-PC-eprj3。保留 .eprj3、pcb 和 sch 目录结构。程序不会自动下载这些样例。首次打开需解析上千个器件，等左上角显示工程名后再操作。

打开 [H610 的 FAN1_TACH](http://127.0.0.1:8766/?sample=h610&net=FAN1_TACH#3d) 或 [X86 的 FAN1_TACH](http://127.0.0.1:8766/?sample=x86&net=FAN1_TACH#3d)。在窄屏点「检查与改版」。两板均可看到 SU3.1、R789.1 和 R790.2。点 SU3.1 定位 SU3 器件。经 R790 另一端，H610 可看到 CPUFAN1.3，X86 可看到 CPU_FAN.3。两者均保留人工复核，不能据此断定信号方向或设备工作状态。

### Agent 如何跟进待复核网络

1. 调用 discover_dividers，传入 project_dir。对于 review 项，trace.direct 保存同一网络的焊盘，trace.adjacent 保存跨过一颗电阻后的相邻网络。已识别的电源和地不继续展开。每组预览最多 12 条，omitted 标明其余数量。
2. 取该项的 next_tool 和 inspect_nets，将后者作为 nets 传给 inspect_net_topology，并传入相同 project_dir。只给网络名时返回相连器件及命中焊盘，只给位号时返回其相连网络。两者同时给出时分别筛选。未命中时返回空集合。
3. 按网络查找时，nets 中保留该网络的完整焊盘列表。器件资料预览最多 40 项，查更多资料可显式传 designators。omitted_components、omitted_nets 记录截断数量。unnamed_pads 和 missing_schematic_refs 提醒位号或原理图资料缺失。出现未建模负载时保留人工复核。

~~~powershell
uv run python scripts/verify_public_topology.py runs/review-samples
~~~

脚本先核对 PCB 文件的 SHA-256，再通过本地 MCP 消息调用发现及追查工具，核验两板共 12 个指定网络的 41 条焊盘记录，包括相同位号在不同板上焊盘编号相反的情形。对照值来自该版本原始 PAD_NET 与 Designator 记录。两板有大量相似电路，此测试不能用于估计其他工程上的准确率。

### 晶振检查的适用范围

SIGNOFF-08 先查看频率或晶体标注，同时兼容常见的 Y 加数字位号。公开样例中的 YR128 为 22 Ω 电阻，X86 板的 YY1 标注为 32.768 kHz。检查按焊盘网络寻找每侧对地电容，不把跨接两侧的电容重复计数，不计标记为不装的器件。

单颗 5–47 pF、两侧总值相差不超过 1 pF 是本工具的初筛条件。PASS 仅表示符合该条件。请结合器件手册核对负载与寄生参数，可参考 [ST AN2867 的负载电容说明](https://www.st.com/resource/en/application_note/cd00221665-oscillator-design-guide-for-stm8afals-stm32-mcus-and-mpus-stmicroelectronics.pdf#page=12)。无法仅凭对称性确认实际起振。

### 大型工程的图纸切换

从上面的 3D 链接进入，先查看风扇测速网络。首次点「官方图纸」才加载查看器和工程归档。下载失败时点「重试图纸」。切换到其他工程或改版后，旧工程的图纸不再显示。

图纸超过四张或名称较长时，用下拉框选原理图。切换后点「主 PCB」回到板图。原工程内往返 3D 和图纸会复用已加载的归档。X86 和 H610 样例分别显示 37 和 35 张图纸。

本地已按上文放置两块主板、启动工作台并安装 Chrome 时，可选运行下面的浏览器复验。脚本在浏览器内模拟 H610 第一次归档下载失败，验证重试、窄屏返回主板和重复切换请求数。浏览器只访问本机工作台，不需要模型密钥。

~~~powershell
uv run --with playwright python scripts/verify_studio_viewer.py --port 8766
~~~

## 嘉立创原理图网表和 PCB 逐脚复核

启用桌面联动后，Agent 会在原理图同步完成后调用[嘉立创网表导出接口](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_manufacturedata.getnetlistfile.html)，按 Protel2 的位号、脚号和网络名称，与工作副本 PCB 文件中的 PAD_NET 记录比对。没有改版动作时，验证桥不主动保存文档、导入或重铺铜。改版路径仍等待落盘，再审计改版结果。判定分开保留。

- client_verify.netlist_check 中的 pins_match 只回答联网引脚是否一致。同一器件、同一脚号在同一网络上的多个焊盘合并计数，多网冲突、缺脚和错接均计入 mismatches。examples 最多列出 12 处差异。报告不保存整份网表。
- pcb_only_refs 和 schematic_only_refs 单列位号差异。未联网的焊盘不参与逐脚比对。引脚一致不能证明实物已经连通，也不能说明封装、物料和未接脚正确。
- 客户端原理图与 PCB 的 DRC 独立审核。多板工程、空网表、截断、位号或脚号不明确时，逐脚检查不予通过。实时改版审计未通过会触发工作副本回滚。未开启桌面联动时没有实时网表结论。

另见[交付复核记录](DELIVERY_CHECKS.md)。端点集合对照只用于解释差异，无法取代严格网名检查或 DRC。MCP 的 run_safe_eco 也返回 verification、client_verify 与 netlist_check。

### 复验四层 LED 胸牌

比对 719 条焊盘记录发现，以下公开样板与内置 Case 4 属于同一设计，计为回归对照。

取[嘉立创公开的四层胸牌工程](https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai/tree/84560a02a06ae3804fc7fb548f816f890463e947/board/rev3-4layer)，将 rev3-4layer 文件夹放在 runs 下。用嘉立创客户端从该工程的原理图导出 Protel2 网表，保存为 runs/badge.net。以下脚本只读取现成网表和本地工程，不启动客户端。

~~~powershell
uv run python scripts/verify_protel_pins.py runs/rev3-4layer runs/badge.net
~~~

退出码 0 表示联网引脚匹配，1 表示存在差异，2 表示输入或格式不支持。脚本不运行 DRC。

| 验证内容 | 本地副本结果 |
|---|---|
| 原理图网表 | 294 个位号，74 条网络，693 个联网引脚 |
| PCB | 295 个器件，695 条联网焊盘记录。J1 的 13、14 脚各有两个同网焊盘，合并后 693 个引脚全部匹配 |
| 仅 PCB 位号 | U6 无联网焊盘，需另行确认用途 |
| 原理图 DRC | 两组警告，分别为 ATTRMATCHCODE 和 CHECKFLOATPIN |
| PCB DRC | 一组 Netlist Error，客户端提示用 Import Changes 查看差异。此次未执行导入，也没有认定 U6 就是差异原因 |

对照实验仅在网表副本中互换 J1-A5 和 J1-B5，位号和引脚数量不变。脚本报出两处差异，分别涉及 CC1 和 CC2。此项为注入测试，原工程没有这两个错接。桌面客户端的 DRC 结果与逐脚比对范围不同，不能据此宣称这块板已通过投产验收。

## 封装位置与位号差异

进入 [X86 主板](http://127.0.0.1:8766/?sample=x86&net=FAN1_TACH#3d)，在左上角搜索 PCIEX1_1，按回车定位。再点「物料」中的「查看差异」。窄屏先点「检查与改版」。本地样例的准备方法见[公开主板的引脚复核](#公开主板的引脚复核)。

### 如何验证封装位置

[嘉立创封装原点说明](https://prodocs.lceda.cn/cn/footprint/place-canvas-origin/)介绍了封装自己的坐标原点。程序先减去封装文档 CANVAS 的 originX 和 originY，再由视图或间距检查程序按器件的面、角度和板上坐标进行变换。焊盘、封装本体、引脚、丝印和孔位使用相同的局部坐标，板框、板级文字和原始器件位置保持不变。未提供封装原点时按零处理。路径先平移到局部坐标再插值和舍入，避免小数原点让相同图形的端点出现偏差。

- X86 样例的 PCIEX1_1 原点为 (226.4, 3927.25) mil。38 条焊盘记录的中心均在板框外包络内。以同网络的走线端点为参照，A10、A11 等 12 个已知焊盘的中心误差均不超过 0.1 mil。该检查不覆盖所有走线、铜皮或阻焊间距。
- RA6E2 样例的 C5 原点为 (16.7323, 0) mil。旋转后两个焊盘中心到对应网络最近走线端点的距离均小于 0.5 mil。
- 三维封装为工程几何近似，未载入厂商 STEP 实体。验证脚本检查坐标，不判定机械干涉。

### 如何解释数量

工作台顶部、状态栏和三维预览显示 PCB 封装记录数。「物料」同时列出按原理图位号去重的数量。电源和端口不计入原理图数量。MCP 工具 inspect_eprj3_bom_cost 和工作台概览共用 designator_check 结果，包含两侧独有的位号、重复位号、待定位号与无位号 PCB 记录。共同位号只说明文字匹配，不能证明引脚、封装或采购料号一致。

X86 样例有 1098 个原理图位号、1066 个 PCB 封装，1066 个位号在两边都出现。仅原理图存在的 32 个位号中，31 个的值以 /NI 结尾，另一个为 U?，对应 Sort_Symbol。该标注只供人工核对，不会因此删除 BOM 行、改写工程或断言缺件。运行上面的 verify_public_topology.py 可复核两块主板的计数及 X86 插槽坐标。

## ADC 时钟档位与最低采样速率

plan_adc_sampling 给出的 504 ns 是数学模型下的整纳秒试算。芯片只支持有限档位时，Agent 可接着调用只读 MCP 工具 plan_adc_clock。先用 discover_dividers 核对网络和负载，再提供标称时钟、手册允许的有效采集周期列表、每次采样的其余固定开销和最低采样速率。不要把寄存器编码当成周期数。

~~~json
{"project_dir":"eval/LoadTap-verified","tap":"MON_OUT","load_ref":"R45","vin":5,"target":2,"percent":2,"bits":12,"reference_v":3.3,"sample_pf":12,"switch_ohm":1000,"adc_clock_hz":12000000,"sample_cycles":[1.5,7.5,13.5,28.5,41.5,55.5,71.5,239.5],"conversion_cycles":12.5,"min_rate_sps":600000}
~~~

档位及 12.5 周期转换时间参考 [ST RM0008 第 11 章](https://www.st.com/resource/en/reference_manual/rm0008-stm32f101xx-stm32f102xx-stm32f103xx-advanced-arm-based-32-bit-mcus-stmicroelectronics.pdf#page=225)。12 MHz 与 LoadTap 的开关电阻、采样电容均为本次实验输入。未将样板识别为某款 MCU。

- 单通道、采集和转换不重叠时，有效窗口等于采集周期数除以时钟频率，理论速率等于时钟频率除以每次采样总周期数。若有额外固定开销，应一并计入 conversion_cycles。
- rows 逐档列出电气判断和速率。只有 selected 同时满足直流、公差、量程、采样残差与速率要求。优先保留电阻，再选择同类方案里的最快档位。selected 为空时不得用表中其他行改版。缺少逐脚证据时暂停选择。
- 示例中 1.5 周期只能采集 125 ns，7.5 周期可采集 625 ns，理论速率为每秒 600000 次。将最低速率改成每秒 600001 次就无解。原板还需 R81 换为 9.1 kΩ，已同步副本保留现有电阻。
- 规划只读，不会写入寄存器。需另行核对时钟树、采样序列、源阻抗、通道切换、模拟前端与传输开销。独立仿真仅复核 RC 残差，不验证芯片吞吐量。

在项目根目录执行以下命令。省略 --ngspice ngspice 时仅生成网表并运行规划检查。使用 --check-logs 可复核已生成的对应网表与日志。

~~~powershell
uv run python scripts/verify_adc_clock.py --out runs/adc-clock --ngspice ngspice
~~~

### 时钟有偏差时还能达标吗

在上方 MCP 请求里加入 "clock_tolerance_ppm": 50，表示 ADC 时钟相对标称值最多偏差 ±50 ppm。省略时按固定时钟计算。输入应覆盖实际时钟链的总偏差。晶体负载和温度也可能改变频率，参见 [ST AN2867 第 28 页](https://www.st.com/resource/en/application_note/cd00221665.pdf#page=28)。此工具不推断时钟源，不检查芯片最高频率、逐周期抖动或外设传输瓶颈。

- clock_bounds_hz 给出最低和最高频率。对同一档位，用最快时钟算最短采集窗口 acquisition_ns，再用最慢时钟算保底理论速率 rate_sps。两者来自不同端点。rate_margin_sps 是后者减去要求值。
- 12 MHz、±50 ppm、采集 7.5 周期和转换 12.5 周期时，下限为 11,999,400 Hz，除以 20 得每秒 599,970 次。即使标称值刚好满足每秒 600,000 次，保证值仍差 30 次。此时 selected 为空。Agent 应报告缺口，不能擅自放宽速率要求。
- 另一个实验使用 14.8 pF、±10,000 ppm 和最低每秒 450,000 次，其他输入不变。偏差是刻意放大的测试输入。LoadTap-verified 在 12 MHz、7.5 周期时，ngspice 算得残差约 0.468 LSB。频率升至 12.12 MHz 后，残差约 0.512 LSB，超过半个 LSB。改成 13.5 周期后降至 0.00039 LSB，低频端每秒约 456,923 次，仍满足速率要求。结果仅针对上述 RC 模型。

运行下列命令复核两块 LoadTap。保留公差实验和原有对照共 8 份网表。clock.json 与 tolerance.json 分别记录固定时钟和时钟偏差结果。仿真复核残差，吞吐量按周期数独立计算。仅生成网表时 readings 为空。

~~~powershell
uv run python scripts/verify_adc_clock.py --out runs/adc-bounds --tolerance --ngspice ngspice
uv run python scripts/verify_adc_clock.py --out runs/adc-bounds --tolerance --check-logs
~~~
