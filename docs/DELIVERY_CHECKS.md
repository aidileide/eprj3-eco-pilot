# 交付复核记录

2026-12-13 至 2026-12-14 复核记录。当前验证了软件行为、嘉立创客户端读写（含多 PCB 工程主板择优与 USB-C 同号多实体焊盘 Protel2 逐脚核对）、部分电路的数值模型，以及 11 款最新国产推理/对话大模型在全部 6 套基准用例与电路顾问上的真机闭环兼容性（详见 `../eval/benchmark_report.md`）。未验证实物样板焊接性能与量产良率。

## 从一条指令到验证结果

在项目根目录安装 Python 3.11 以上与 uv。复验命令分别对应隔离的静态副本和嘉立创客户端联动。后者需要本机打开版本匹配的嘉立创 EDA 专业版并使用离线或半离线模式。两次执行都生成新的运行子目录。

~~~powershell
$env:ECO_NO_DOTENV='1'
uv sync --locked --extra dev
uv run --no-sync python scripts/verify_agent_session.py --out runs/agent-check
uv run --no-sync python scripts/verify_agent_session.py --out runs/agent-check --live
~~~

本轮由 Codex 经标准输入输出调用项目 MCP，按返回结果选择后续工具。服务器协商版本为 2025-06-18，列出 14 个工具。改版引擎为 deterministic。随附脚本将这条路径固化为可重复检查，启动独立进程重读文件，不使用外部模型。脚本通过只能证明工具链满足这些断言，不能计入模型跑分。

| 操作 | 观察结果 | 判据 |
|---|---|---|
| 在 eval/LoadTap-checked 调用 discover_dividers | MON_OUT 有两条对地支路 R26、R45 | 仅凭连线不能确定负载身份。实验给定 R45 为固定负载 |
| plan_adc_clock 实验 A | 至少每秒 600000 次。最慢时钟下最快档只有 599970 次 | 返回 no_solution，差 30 次。原板不变 |
| plan_adc_clock 实验 B | 独立设定为每秒 590000 次。选定 7.5 周期，保底余量为每秒 9970 次 | 单个电阻候选为 R81，从 12 kΩ 改为 9.1 kΩ。A 仍未达标 |
| run_safe_eco 省略 work_dir，静态执行 | 原件和副本分离。原理图已改，PCB 尚未同步 | verification.code 为 SYNC_REQUIRED。重新计算必须拒绝阻值不一致的副本 |
| 从原板另起 run_safe_eco，live_eda 为真 | 客户端 4.1.123.e61f456f 已导入变更。原理图和 PCB 的 DRC 计数均为零，10 个联网引脚严格匹配 | LIVE_VERIFIED。关闭本次测试会话，在工作副本复算得到 keep。原板摘要一致 |

给定输入为 5 V，目标 2 V ±2%，电阻公差 ±1%，参考电压 3.3 V，ADC 12 位，采样电容 12 pF，开关电阻 1 kΩ，时钟 12 MHz ±50 ppm，采集档位为 7.5、13.5 周期，固定转换开销 12.5 周期。数值结论限于[模型假设](STUDIO_REVIEW.md#adc-时钟档位与最低采样速率)。禁止自行放宽设计要求。

## 两块独立公开工程

这两块板与内置案例分开计数。首次检查发现两项误报风险，随后用它们修订规则。因此它们属于外部回归样本，不能再当作调参后的独立盲测集，也不能据此计算总体准确率。交付包仅附来源、摘要和统计，不分发第三方工程与网表。

| 工程与固定版本 | 原理图位号 / 网络 | 联网焊盘 / 唯一引脚 | 严格匹配 | 原理图 / PCB DRC 分组 |
|---|---:|---:|---:|---:|
| [会计键盘](https://github.com/zhangHW137/keyboard-wish/tree/dc842b09598e1bab1e0d3108345346158f2eab1c/examples/keyboard/project) | 69 / 54 | 195 / 187 | 187 / 187 | 1 / 0 |
| [ESP32-S3 控制板](https://github.com/UnCrash-ORG/esp32_s3_central_control/tree/ebcaadc4f4049038326b2f492fe718dbd884bcff/lceda) | 80 / 63 | 280 / 270 | 229 / 270 | 7 / 1 |

- 键盘板的 LCD_SCL 与 LCD_SDA 在同一器件还有同组 CS、DC。[ZJY169T-IG01 引脚表，第 5 页](https://www.digole.com/products_pictures/YWRtaW4%3D/90/SPEC%20ZJY169T-IG01.pdf#page=5)支持四线 SPI 解释。SIGNOFF-04 提示确认接口，避免仅凭网络名要求加装 I²C 上拉。原理图另有 CHECKFLOATPIN。
- ESP32-S3 的 GY521_SCL 与 GY521_SDA 接至 IMU1 插座，板内信息不足以证明外接模块是否带有上拉。需核对模块、供电和总线时序。原理图有六组 NETOBJECTONGRID 和一组 CHECKFLOATPIN，PCB 有一组 Netlist Error。未证明这些告警与网名差异存在因果关系。
- 两项接口检查均从 HIGH 改为 REVIEW，单独计数，不计通过、不自动改件。0.8–15 kΩ 仅作为程序初筛区间，实际取值还要核对电容和上升时间，参见 [NXP UM10204 上拉电阻计算](https://community.nxp.com/pwmxy87654/attachments/pwmxy87654/other/18306/1/UM10204_I2CSpec.pdf?inline=true#page=50)。

### 逐脚检查如何复现

将上述版本的工程分别放入 runs/keyboard 和 runs/esp32。用匹配的客户端从各自原理图[导出 Protel2 网表](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_manufacturedata.getnetlistfile.html)，按 UTF-8 保存为同名 .net 文件。不要先导入变更。以下命令只读现成文件，不启动客户端、不执行 DRC。

~~~powershell
$env:ECO_NO_DOTENV='1'
uv run --no-sync eco-pilot signoff runs/keyboard
uv run --no-sync eco-pilot signoff runs/esp32
uv run --no-sync python scripts/verify_protel_pins.py runs/keyboard runs/keyboard.net
uv run --no-sync python scripts/verify_protel_pins.py runs/esp32 runs/esp32.net
~~~

键盘板预期退出码 0，ESP32-S3 预期 1。若客户端换版后导出的自动编号不同，以实际网表为准。退出码 2 表示输入或格式错误。网络名必须严格相同才能令 pins_match 为真。

- ESP32-S3 中 41 脚的网名不同，涉及 15 组两侧都符合自动编号格式的网络。同网端点集合逐组相等，因此 connectivity_match 为真、name_only_pins 为 41、connectivity_changed_pins 为 0。自动编号的形状不能证明语义相同，严格检查仍未通过。
- connectivity_changed_pins 统计端点缺失、同号跨网冲突或同网成员变化影响到的全部引脚。它还包括自身网名未变但同网伙伴变化的引脚，不能与 mismatches 直接相加。样例明细最多保留 12 个引脚、20 组同端点异名网络，计数不截断。
- [嘉立创公开四层 LED 胸牌](https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai/tree/84560a02a06ae3804fc7fb548f816f890463e947/board/rev3-4layer)与 Case 4 的 719 条焊盘记录按位号、脚号、网络名排序后完全相同。两者算同一设计。完整记录数包含未联网焊盘，695 条联网焊盘合并为 693 个唯一引脚。

## 在浏览器复验

启动本机 8766 工作台。在另一个安装了 Python Playwright 和 Chrome 的终端中，从仓库根目录运行以下命令。脚本使用独立上下文，只访问回环地址，不会连接外部模型。浏览器产生的截图、下载与结果写入 output/playwright 下独立目录。此检查可选，应用本身不依赖 Playwright。

~~~powershell
python scripts/verify_studio_delivery.py --port 8766
~~~

复核 LoadTap 在 500 ns、600 ns 两档的采集残差，检查 390 像素宽度、BREATH-555 的 3D 改版标记与待同步状态、BOM 中 R1 的实际料号、CPL 的 40 个位号、HTML 报告、基线切换与 Case 2 回滚。

## 软件验收与提交

- [验收表](ACCEPTANCE_CHECKLIST.md)列出回归项。纯规则六项任务命中五项，Case 2 必须触发回滚并确认结构化文件摘要，Case 5 应为 RULE_LIMIT。任务结论与执行状态分别保留在 actual_status 和 execution_status。默认复跑输出到 runs/recheck，不覆盖 eval 下的历史报告。
- client_verify.format_status 用 CHECKED 表示基线与改版后均有格式结果，POST_ONLY 表示只有改版后结果，SKIPPED 表示本机没有客户端，ERROR 表示执行失败。是否存在错误或退化，请另看审查明细。未执行的检查不计入通过项。
- 静态模式结果不代表实机验证。CLI 和 MCP 省略工作目录时使用独立副本。对一般工程，副本位于原工程的同级新目录中，确保父目录可写或显式指定其他可写目录。请自行保留需要的副本和报告。Python API 显式将工作目录指定为源路径时仍可原地执行。
- 按[比赛活动页](https://oshwhub.com/activities/ai-hardware-tool-ecosystem)及[官方答疑](https://oshwhub.com/article/article_lmhssouw)，正式参赛提交需核对立项回执、GitHub 公开版本和真实开发记录、测试案例、可访问的演示视频和统一话题。AI Agent 赛道需要模型参与，展示时请记录实际调用、输入、拒绝条件和输出。
