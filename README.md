# rocos-test

在本机启动独立的 Talon 七轴 MuJoCo 仿真，验证 App v3、Viz 代理、控制权和采集链路。当前只包含前三阶段的基础用例。通过表示本次验证的链路可用，不代表运动性能或安全验收通过。

## 测试方案与执行规范

- [ROCOS 控制器自动化全流程测试方案](ROCOS控制器自动化全流程测试方案.md) 定义 T0 RESTful API 测试、T1 上位机点击测试、阶段准入和验收方法。
- [AGENTS.md](AGENTS.md) 说明测试工程师的执行边界、记录与交付要求。
- [控制器架构](rocos_controller_architecture.md)与[问题记录规范](ROCOS控制器自动化全流程测试问题记录规范.md)分别提供技术依据和记录模板。

**正式验收需要循环验证。** 下方命令每次只执行一轮。单轮 PASS 仅作本轮记录。按[循环验收规则](ROCOS控制器自动化全流程测试方案.md#cycles)分别记录 T0、T1 的连续轮次和恢复结果。当前 CLI 不自动判定整组是否通过，重复尝试统计也不能替代循环记录。

## 快速开始

在本仓库根目录运行。默认目录布局为同级的 rocos-app-v3、rocos-mujoco 和 rocos-viz。路径、端口和故障窗口见 [环境配置](config/environment.yaml)。需要 Linux x86_64、Python 3.10+、PyYAML、git、fuser、stdbuf，以及各仓库的构建依赖。

```bash
python3 -m rocos_test doctor
python3 -m rocos_test run startup
python3 -m rocos_test run trace --no-viz
python3 -m rocos_test run lua --no-viz
python3 -m rocos_test run heartbeat --no-viz
python3 -m unittest discover -s tests -v
```

| 命令 | 执行内容 |
|---|---|
| `doctor` | 检查可执行文件、端口、主站占用和配置，不启动仿真 |
| `run startup` | 校验配置，启动 MuJoCo、采集器、App、Viz，检查代理、诊断、控制权和未使能 IDLE，随后退出 |
| `run trace` | 仅在本次仿真中使能，J1 相对移动 +0.01 rad，运动中提交一次空关节数组，验证错误码 1003、运动终态和黑匣子，最后下使能、释放控制权 |
| `run lua` | 在独立仿真中使能，运行两行 Lua，J1 前进 0.01 rad 后返回，检查两条指令的父请求、脚本行号、参数、执行结果和下使能 |
| `run heartbeat` | 在未使能状态等待 30 秒，暂停本次 MuJoCo 进程，看到 -1008 后恢复，再采集 10 秒，检查窗口两端 |
| `up` / `down` | 前台运行，Ctrl+C 或在同一仓库的另一终端执行 `python3 -m rocos_test down` 收尾 |
| `analyze RUN_ID` | 重新分析已有记录，按原运行配置重新生成故障窗口和 analysis.json，不执行运动 |

默认控制端口 18080，诊断端口 18082，均绑定 127.0.0.1。运行 `up` 时可打开 [Viz 连接设置](http://127.0.0.1:15173/#/settings?tab=connection)。`--no-viz` 跳过 Viz，`--normal` 使用普通 App，仍保留外部的只读共享内存采集。普通构建不支持 `run trace` 和 `run lua`。退出码 0 表示通过，非零时先看输出中的运行目录。

启动器使用主站 53、周期 1000 µs，从 App 的 Talon 目录同时取 MJCF 和硬件映射。每次生成单独的 user.yaml，指定 mujoco，核对生效配置和监听进程。不要将用例指向生产控制器。自动用例运行期间不要在 Viz 手动接管或发送其他运动。每个仓库同时只运行一套环境。

## 1.2 架构与环境检查

[参考基线](config/baseline.yaml) 来自[架构指南](rocos_controller_architecture.md)的核对记录。doctor 检查本地模型、编译开关、端口和 IPC，输出分支、提交、工作区和 SHM 头文件差异。版本差异作为提示，不自动切换分支。App 和 MuJoCo 各自的 SHM、App 的 pin_ik 都独立记录。实际二进制、加载库、源码工作区分开保存，控制器未提供构建提交时保留 null。

- 仅使用 Talon 七轴 MuJoCo。校验入口、URDF、MJCF、位置执行器、轴序、驱动 ID、关节限位、比例、偏置及单位。运行时核对 effective.yaml、模型、主站 ID、1000 µs 周期、SHM ABI 2、实例、PDO 方向、名称、宽度和布局。
- 启动时确认七轴在线、OP、CiA 402 下使能、FSM 为 IDLE、RCI 关闭、HTTP 控制权空闲。申请后验证持有者，续期并验证释放。运动前再次确认 STOPPED、使能及七轴驱动状态。检查最近已写出的完整帧，等待采集器刷新，超过 250 ms 的快照不用于放行。该限制是测试工具的证据新鲜度要求。
- 只读状态和仿真反馈不能证明实机时序、真实力矩或驱动模式显示。接口基线记录本轮在线核对过的 Apifox 项目、分支、接口与模型 ID。命令运行时使用本地基线，不具备自动刷新在线契约的能力。接口变化后应重新核对并更新基线。

## 2.2 本地批次、判定和证据

依据[问题记录规范](ROCOS控制器自动化全流程测试问题记录规范.md)。单独的 `run` 自动建一个单项批次。多项批次先列计划，再逐条执行。下列命令中 B 是第一条命令输出的 batch_id，替换后使用。建批次、查询和历史导入都不会启动仿真。只有明确调用 run 才执行自动用例。

```bash
python3 -m rocos_test batch new startup trace lua heartbeat --no-viz
B=替换为批次号
python3 -m rocos_test run startup --batch "$B" --no-viz
python3 -m rocos_test batch show "$B"
python3 -m rocos_test batch block "$B" trace --reason "填写实际缺失的依赖和恢复条件"
python3 -m rocos_test run trace --batch "$B" --no-viz --reason "填写前置条件恢复的依据"
```

- 每个用例当前仅有固定参数组 P01。按计划项统计，按实际尝试分配 E 编号。未开始的项为 NOT_RUN，已知依赖阻塞可用 block 标记，不分配执行号。实际前置检查失败时记录一次 BLOCKED。证据完整且检查通过为 PASS，已证实偏差为 FAIL，其他证据不足为 BLOCKED。运行退出码与用例结论分开，非零表示用例未通过或命令本身失败。
- 各次使用相同的 `--no-viz` 和 `--normal` 选项。版本、工作区摘要、程序、配置、模型或环境不同需新建批次。启动后还会比对动态库和控制器版本。旧批次不会自动合并。无自动重试。重复执行必须给出 `--reason`。已确认失败需要原问题号，复测通过后等待人工确认，原记录保留。
- 默认持久化到 `~/Documents/ROCOS测试记录/{完整版本}/{批次号}/`，可设置 `ROCOS_TEST_REPORTS` 指向独立受控目录。同一归档根目录串行写入。每次自动运行会额外复制证据，需要预留相应空间。原始文件可能含本机路径和诊断信息，仅限本地访问。
- `report.md` 追加 T01 计划、T02 执行、失败时的 T03 问题、T04 证据、按需 T05 处理和 T06 复测、各截止时点的 T07 统计。以末尾总结为当前结果。`batch.json` 保存结构化记录。证据按执行号存入 `evidence/`，文件索引包含相对路径、大小、时间与 SHA-256。模型、配置和清单在 `environment/`。T08 预留 `sync.md` 和 `feishu/`，未连接或上传飞书。
- 单次运行中断后先确认无遗留子进程，使用 `batch recover "$B"` 从本地结果补归档或补写报告，不重放动作。无最终结果的中断按证据判定。已有 `results/RUN_ID/` 通过 `batch import RUN_ID` 在临时副本上离线复核，生成独立历史批次，保留原结论和原分析。历史记录只能按当时采集字段检查。交互式 up 不自动建计划，可在收尾后导入。
- FAIL 建立本地待定位问题，严重程度、优先级、根因和负责人留待确认。复测用原用例与 `--retest`，跨构建时改用新批次，会向原批次追加去向。关闭必须有关联的通过记录，并明确写入复核依据。以下为命令格式，使用实际编号与结论替换变量。

```bash
python3 -m rocos_test batch issue "$BUG" 定位中 --owner "$OWNER" --note "$NOTE" --severity S3 --priority P1
python3 -m rocos_test run trace --batch "$B" --no-viz --retest "$BUG" --reason "$REASON"
python3 -m rocos_test batch issue "$BUG" 已关闭 --owner "$OWNER" --note "$REVIEW"
```

覆盖率按已判定项除以计划项，通过率按通过项除以已判定项，首次通过率按首次就通过的项除以有尝试的项。分母为零显示“不适用”。跟进、回归范围和结案依据由复核人填写。

## 运行隔离和故障处理

启动前检查控制端口、诊断端口、仿真主站共享内存和信号量、模型文件、构建开关与可用磁盘空间。发现同名 IPC 会保留原对象并拒绝启动。启动时还会核对进程实际映射的主站、监听进程、程序文件和加载的控制器库。输出目录所在分区低于 64 MiB 时拒绝启动，运行中剩余空间低于 32 MiB 时停止并报告失败。

前台命令和负责管理子进程的工作进程共享运行锁。正常使用 down 或在 up 就绪后按 Ctrl+C 收尾。收到 SIGTERM、SIGHUP、前台启动器被杀或任一服务提前退出，工作进程会记录结束原因和原始退出状态。中断导致无法判定时记 BLOCKED，已证实的验收失败保留 FAIL。工作进程会先恢复被暂停的仿真，再逆序关闭服务。仅清理本次仿真映射过、inode 未变化且已无人使用的 IPC。断电、内核崩溃或工作进程本身也被强杀时无法保证自动清理，重启前请核实资源归属。

以下集成测试只在显式启用时运行。会启动独立 MuJoCo，并对本次创建的进程模拟中断。故障注入产生的 BLOCKED 和 FAIL 目录是预期证据，测试会检查退出码、目录、进程和 IPC 回收情况。

```bash
ROCOS_TEST_SIM=1 python3 -m unittest discover -s tests -v
```

## 指令和判定

- [生命周期校验](rocos_test/lifecycle.py) 检查请求与响应的双向对应、重复 ID、丢失记录、脚本起止和状态机事件。异步运动以终态事件为准。analysis.json 的 motions 分别给出请求耗时、运动耗时、参数、结果码和 completed、stopped 或 failed。
- Lua 脚本执行由父请求关联。MoveJ、MoveJ_IK、MoveL、MoveL_FK、MoveCByCenter、MoveCByPoints 和暂停、停止、恢复运动调用分别产生子请求，带 parent_id、script_id、line 和独立 request_id。脚本正文不写入命令日志。脚本失败、子调用失败或子调用缺少终态都会使运行失败。
- 仅 trace 用例允许一次参数为空关节数组、错误码 1003、未产生运动的 MoveJ 拒绝。仅 heartbeat 用例允许一次断流与恢复。有有效证据的控制周期错误、驱动故障、周期超限、拒绝的状态事件和意外错误级诊断报告 FAIL。仿真子进程异常退出伴随的心跳丢失单独作为环境异常处理。两个运动用例还检查 J1 实际位置是否向目标靠近，不判定轨迹精度。
- 新版 manifest.json 记录工作区改动摘要、程序与主要动态库 SHA-256、源模型和生效配置摘要、进程 PID 与退出状态。指纹用于核对运行版本，不包含未提交源代码副本。execution.json 独立保存启动、运行和清理异常。analyze 使用同一组验收检查，不重写原始 result.json，旧记录只能按实际存在的字段核查。

## 从源码构建

已有可执行文件时可直接运行 doctor。变更 App 或共享内存头文件后重新构建对应目标。以下命令使用本机已有的依赖前缀，其他机器请按 App 的说明准备依赖并调整路径。

```bash
cmake -S ../rocos-mujoco -B ../rocos-mujoco/build/headless -DCMAKE_BUILD_TYPE=Release -DROCOS_MUJOCO_ENABLE_VISUALIZATION=OFF
cmake --build ../rocos-mujoco/build/headless --target rocos_mujoco_sim --parallel 2
cmake -S ../rocos-app-v3 -B ../rocos-app-v3/build/trace -G Ninja -DCMAKE_BUILD_TYPE=Release -DROCOS_ENABLE_TRACE=ON -DCMAKE_PREFIX_PATH="$PWD/../rocos-app/build/deps/prefix"
cmake --build ../rocos-app-v3/build/trace --target rocosAppMain --parallel 2
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build
# 首次启用 Viz 时安装前端依赖
(cd ../rocos-viz && npm ci)
```

App 默认 `ROCOS_ENABLE_TRACE=OFF`，新增记录器不参与编译。测试构建还需 `ROCOS_TRACE_DIR` 指向新的可写目录才会开始记录，启动器自动设置。普通版本可在独立目录构建，无须删除源码。

```bash
cmake -S ../rocos-app-v3 -B ../rocos-app-v3/build -G Ninja -DCMAKE_BUILD_TYPE=Release -DROCOS_ENABLE_TRACE=OFF -DCMAKE_PREFIX_PATH="$PWD/../rocos-app/build/deps/prefix"
cmake --build ../rocos-app-v3/build --target rocosAppMain --parallel 2
python3 -m rocos_test run startup --normal --no-viz
```

## 查看证据

每次运行产生一个 `results/RUN_ID/`。结果、构建文件和本地环境均不进 Git。

| 文件 | 用途 |
|---|---|
| manifest.json、configuration/、logs/ | 版本、工作区修改标记、仿真与生效配置、各进程日志 |
| compatibility.json、info.json | 参考版本差异、控制器信息、总线与驱动准备状态，未就绪时可能只有部分记录 |
| initial.json、final.json、diagnostics.json | 启动及结束状态、用例读取的诊断信息 |
| data/commands.jsonl | 请求和响应、运动参数白名单、错误码、耗时、Lua 结束和主站超时。跳过高频状态查询，不记录请求头和脚本正文 |
| data/events.jsonl | 状态变化、事件、拒绝、失败原因和终态。用 request_id 对应当前请求，origin_id 追溯运动发起请求，motion_id 对应运动 |
| data/control.bin | App 执行器每次 Update 的记录，未使能时可以为空。控制线程只向有界队列交付数据，后台线程写文件 |
| data/shm.bin、shm.json、bus.jsonl | 独立只读采样的原始输入输出 PDO、布局、心跳和从站状态，未使能时仍采集 |
| data/blackbox/ | App 在运行中生成的控制周期片段及触发索引。历史缓存最多 64 MiB，连续触发延长录制 |
| faults/ | 结束后按单调时间合并重叠窗口，保存两路二进制数据、布局、事件和 window.json。检查 pre_short、post_short 是否缺少前后数据 |
| execution.json、result.json、analysis.json | 用例结论、证据完整性、丢帧与采样统计。异常退出后可尝试 analyze 恢复完整帧，尾帧截断或缺失总结会报告错误 |

**时间对齐**使用同一 Linux 主机的单调时钟纳秒值 mono_ns。unix_us 用于对照文本日志。共享内存中的源时间戳单独保留。ABI v2 没有跨轴原子快照，只读采样器按配置周期独立轮询，可能重读或错过主站更新。repeated 为时间戳重复，crossed 为读取期间源时间戳改变，stale 为心跳过期。不能用采样条数推断控制执行次数。

**故障触发**包括进入 ERROR_STATE、指令失败、Lua 失败、心跳超时、执行器负返回值、驱动故障位和周期超限。默认前 30 秒、后 10 秒，周期超限阈值 20 ms。短用例会如实标记不完整窗口。5 GiB 为启动器对 data 目录的停止阈值，日志与故障归档另占空间。记录器随测试运行，常规部署不需要启动本仓库。

## 读取二进制数据

[解析器](rocos_test/records.py) 识别小端 ROCTRL01 和 ROSHM001。控制帧头依次为单调时间、墙钟时间、序号、运动 ID、发起请求 ID、源时间戳、主站心跳、周期间隔、规划/控制/输出/总耗时、标称周期、轴数、结果码、标志和状态名。耗时为 ns，源时间戳、墙钟、标称周期为 µs。关节按模型顺序，包含参考、控制输出、PDO 目标及实测位置/速度/力矩、负载、CSP 跟随误差、状态字和模式，缺失值用 NaN 表示。共享内存帧头见 [采集器](native/shm_recorder.cpp)，PDO 原始字节按设备定义解码。

```python
from pathlib import Path
from rocos_test.records import frames, joints

run = Path("results") / "替换为本次运行 ID"
for stamp, header, raw in frames(run / "data/control.bin"):
    if header[3] and header[13]:
        print(stamp, header[3], header[4], next(joints(raw)))
        break
```

新增基础检查时，可参考 [用例入口](cases/basic.py)。控制权通过 [客户端](rocos_test/client.py) 的 control_lease 上下文管理，进程、隔离和清理由 [启动器](rocos_test/launcher.py) 统一负责。
