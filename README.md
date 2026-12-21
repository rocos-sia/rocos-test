# rocos-test

在本机启动独立的 Talon 七轴 MuJoCo 仿真，验证 App v3、Viz 代理、控制权和采集链路。包含基础用例、覆盖矩阵、分层连续验收和浏览器联调。通过表示本次验证的链路可用，不代表运动性能或安全验收通过。

## 测试方案与执行规范

- [ROCOS 控制器自动化全流程测试方案](ROCOS控制器自动化全流程测试方案.md) 定义 T0 RESTful API 测试、T1 上位机点击测试、阶段准入和验收方法。
- [AGENTS.md](AGENTS.md) 说明测试工程师的执行边界、记录与交付要求。
- [控制器架构](rocos_controller_architecture.md)与[问题记录规范](ROCOS控制器自动化全流程测试问题记录规范.md)分别提供技术依据和记录模板。

**正式验收需要循环验证。** 原有 `run` 每次执行一轮。单轮 PASS 仅作本轮记录。按[循环验收规则](ROCOS控制器自动化全流程测试方案.md#cycles)分别记录 T0、T1 的连续轮次和恢复结果。按计划循环请使用 `campaign`，旧批次重试与计划轮次分开记录。

## 覆盖矩阵与连续验收

在仓库根目录使用以下命令。`matrix` 只读本地契约快照、Lua 输入与 App 源码，输出可执行编号、预期结果和缺口。`--json` 输出逐项清单。若 HTTP 路由、Lua 注册或状态转移与基线不一致，退出码非零。HTTP 快照来源为 Apifox 项目 8387612、main 分支 8154879、模块 7912103，核对日期 2026-12-21。更换版本前重新核对在线契约。离线检查不会自动刷新契约。

```bash
python3 -m rocos_test matrix --json
python3 -m rocos_test doctor
python3 -m rocos_test campaign t1-ready --rounds 10
# 将下行的 <T0-ID> 换成上一步输出的 campaign-... 目录名
python3 -m rocos_test campaign t1 --rounds 10 --prerequisite '<T0-ID>'
python3 -m rocos_test campaign owned --rounds 10 --no-viz
python3 -m rocos_test campaign lua-motion --rounds 10 --no-viz
python3 -m rocos_test campaign lua-read --mode session --rounds 10 --no-viz
python3 -m rocos_test campaign http-all --mode flow --rounds 1 --no-viz
```

| 入口 | 验证范围 |
|---|---|
| `campaign` | 默认 10 轮，`--rounds 1` 只作 SMOKE。`cold` 按计划每步冷启动，`session` 单场景保留同一 App、仿真器与 SHM，`flow` 每轮在同一栈中依次执行多项 HTTP 检查。每个 T1 场景建立新的浏览器上下文。 |
| `http-all`、`http-read`、`http-auth` | 88 个操作每个至少一项。按方法和路径区分操作。含 57 个未持权拒绝，公开查询、控制权、预览和 RCI 关闭态检查。具体条件见 `matrix`。契约检查通过不等于写操作正向、全部参数和异常恢复均通过。 |
| `power`、`competition`、`pause-resume`、`pause-stop`、`rci-ready`、`script-debug` | 使能与下使能、双客户端竞争、低速运动暂停后继续或停止、RCI 待命退出、脚本断点和单步。`fsm` 按顺序执行这一组。涉及运动，仅在本次私有 Talon 仿真执行。 |
| `lua-all` | `cases/lua/` 下的 Lua 正文由 T0 上传执行。按脚本名可单独选 `lua-read`、`lua-bounds`、`lua-power`、`lua-modes`、`lua-frames`、`lua-payload`、`lua-movej`、`lua-invalid`、`lua-idle`。60 个函数有调用点。非法输入与空闲拒绝只验证反例。文件保存在本轮私有工作目录，负载用例要求冷启动。 |
| `owned` | 17 个冷启动场景，逐项验证持权写入、状态变化、运动反馈、工具包二进制内容及结果回读。保留 `http-auth` 的无权拒绝检查。 |
| `lua-motion` | 五条轨迹与中断、停止、故障复位共八个脚本，覆盖九个正向函数。控制脚本由同一租约下的 HTTP 运动或受控仿真故障建立前态。 |
| `t1-ready`、`t1` | 全部界面用例的 T0 前置组合与实际点击组合。支持按下表单独选项，T0 必须包含选中行的所有前置用例，启用 Viz 且基线、模式一致，轮数不得少于 T1。 |

### 持权与页面回归

按当前快照的请求方法和路径去重。57 个受控操作中，39 个有新增持权场景，14 个由已有的生命周期、运动与脚本流程覆盖。刚度、阻尼、拖动起停四项保留负例。查看 `matrix --json` 的 `positive_cases` 和 `gaps` 区分可执行条件与剩余边界。数量仅表示用例设计，不能代替运行结论。

- 运动组可选 `owned-movel`、`owned-movel_fk`、`owned-movej_ik`、`owned-movec-center`、`owned-movec-points`，四种点动后缀为 `joint`、`cartesian`、`nullspace`、`svd`，例如 `owned-jog-joint`。另有 `owned-servo`、`owned-workmode`、`owned-script-control`。
- 环境组可选 `owned-frames`、`owned-payload`、`owned-six-point`、`owned-packages`。每轮复制未标定设备配置，所有写入只在本轮目录内生效。六点法使用七轴 Talon 腕部几何，检查采样、求解误差、结果查询和保存后的 TCP。
- `owned-fault-reset`、`lua-reset`、`ui-logs` 只允许在本次持有的私有仿真中执行。静止使能后短暂停挂本轮 MuJoCo 子进程，确认心跳超时、恢复和错误态，再由对应通道复位。必须匹配诊断、总线事件及完整状态序列。意外错误仍判异常。
- 新增场景均需冷启动。正式验收按每项连续 10 轮，较短序列只用于开发检查。套件遇到失败立即停组，后续场景留为未执行。

| Viz 场景 | T0 前置 | 页面与反馈判据 |
|---|---|---|
| `ui-connect`、`ui-reconnect` | `startup` | 建立连接和释放控制权，后者主动断开后再连接，未覆盖网络抖动 |
| `ui-power`、`ui-lua` | 分别为 `power`、`lua-read` | 使能与下使能，编写、取消、确认及脚本完成 |
| `ui-jog`、`ui-blur` | `owned-jog-joint` | 1% 速度点动 J1，鼠标松开或按住空格并用 Tab 移走焦点，检查停止及位移 |
| `ui-preview` | `http-post-robot-motion-preview` | 预览 J1 到 2°，暂停预览，检查无执行命令和真实位移 |
| `ui-trajectory` | `pause-resume` | 实际执行通道连接私有 MuJoCo，检查暂停、恢复、到位 |
| `ui-competition` | `competition` | 两个独立上下文争用，只有第二客户端应收到 3008 |
| `ui-tooling` | `owned-frames owned-payload` | 新建并删除工具，保存并回读负载 |
| `ui-debug` | `script-debug` | 第六行断点，单步行号变化，恢复并确认完成 |
| `ui-logs` | `owned-fault-reset` | 核对真实告警 -1008、页面复位和 IDLE |
| `ui-rci` | `rci-ready` | 进入只读待命并退出，核对租约与安全收尾，不发送外部运动流 |
| `ui-calibration`、`ui-packages` | 分别为 `owned-six-point`、`owned-packages` | 页面采集六个重复点，检查退化几何被拒绝且不能保存。正向标定由 T0 验证。工具包通过文件控件导入和下载，比较归档内容 |

**结果读取。** `results/campaign-*/summary.json` 保存目标、已执行、未启动、首次异常、连续通过、最慢轮耗时和运行目录编号。`inventory.json` 固定基线，`coverage.json` 区分已检查的条件、脚本内函数、已观测状态边和连续通过的用例。新序列独立于旧 `batch` 的重试与复测账本，遇到 FAIL 或 BLOCKED 停止，保留失败轮。多条件整轮完成才推进。脚本内部循环不增加轮数。单次 `run` 的 PASS 仍然只代表该次尝试。

在对应 `results/<run_id>/` 查看 `rounds.json`、每步的 `evidence.json`、脚本快照与 `analysis.json`。T1 另存页面截图、脱敏请求 `network.json` 及 `links.json`。使用本机单调时间、方法、路径、响应和请求 ID，关联关键写请求和机器人信息查询到 FSM、脚本及最近的同实例 SHM 样本。重复或缺失匹配不能算通过。App 不追踪周期性 state GET，诊断服务、WebSocket 与一般轮询不计入该关联。时间邻近只证明采样位置，运动效果仍需独立断言。

## 首次准备与冻结

在仓库根目录执行。联调仅支持 **Linux x86_64**，需要可访问的 `/proc`、可读写的 `/dev/shm` 以及本机回环网络。容器须允许查看本次进程和监听端口。所有受测产品仓库必须检出 **v3**，包括 App、MuJoCo 和启用时的 Viz。测试框架使用自己的开发分支。子模块按各自父仓的 gitlink 校验，允许 detached HEAD。

准备 Python 3.10+、pip、venv、Git、CMake、C++17、fuser、stdbuf 和产品编译依赖。Debian/Ubuntu 可以从下面的系统包开始，具体版本以受测仓库的构建说明为准。T1 还需 Node.js（20.19+ 的 20.x 或 22.12+）、npm 和本机 Google Chrome。Viz 的锁文件提供 Playwright。

```bash
sudo apt-get install python3-pip python3-venv git psmisc coreutils build-essential cmake ninja-build \
  libarchive-dev libssl-dev libboost-all-dev libyaml-cpp-dev libeigen3-dev libnlopt-dev liburdfdom-dev libtinyxml-dev libtinyxml2-dev
# 首次准备。需具备对应 GitHub 仓库及子模块的读取权限
bash scripts/bootstrap.sh --clone
source .venv/bin/activate
rocos-test doctor --json
```

只做 T0 时可改用 `bash scripts/bootstrap.sh --clone --no-viz`，后续体检和执行也带 `--no-viz`。已有仓库可省略 `--clone`。脚本在本仓 `.venv` 安装可编辑包，只克隆缺失的 v3 仓库，不更新已有分支，不覆盖本地配置。按需初始化 SHM、Pinocchio、pin_ik 和 Pinocchio 的 cmake 子模块，跳过未参与编译的示例模型。依次构建无窗口仿真器、App Trace / 普通版和采集器。Viz 缺少 node_modules 时运行 npm ci，`--npm-ci` 可显式重装。最后检查两种构建。可以用 `--jobs 1` 降低主目标构建并发度。脚本不启动控制器。

### 选择工作区

优先级为环境变量、忽略的 `config/environment.local.yaml`、受控的 [默认值](config/environment.yaml)。本地文件只需填写覆盖项，blackbox 按字段合并。路径支持 `~` 和绝对路径，仓库相对路径以本仓为准，App 构建相对路径以实际 App 为准。

| 环境变量 | YAML 字段 | 默认值 |
|---|---|---|
| ROCOS_APP_DIR | app | ../rocos-app-v3 |
| ROCOS_MUJOCO_DIR | simulator | ../rocos-mujoco-v3 |
| ROCOS_VIZ_DIR | viz | ../rocos-viz |
| ROCOS_APP_TRACE_BUILD | trace_build | build/trace |
| ROCOS_APP_NORMAL_BUILD | normal_build | build |

仅当没有显式覆盖且默认目录不是 v3 时，尝试同级标准名或带 `-v3` 后缀的 **v3** 工作区。显式选择了其他分支会阻止开测，另选 v3 目录即可。可单独克隆，例如 `git clone -b v3 --single-branch https://github.com/rocos-sia/rocos-app.git ../rocos-app-v3`。

```yaml
# config/environment.local.yaml 示例
app: ../rocos-app
simulator: ../rocos-mujoco-v3
blackbox:
  after_s: 15
```

### 体检和版本追溯

`doctor` 按选定的 Trace / 普通构建检查系统、Git 分支与子模块、依赖、可执行文件、CMake 来源和开关、模型、端口、IPC、证据与报告路径。默认还会通过 Viz 的 Playwright 启动并关闭空白的无头 Chrome，不连接控制器。体检不清理端口或共享内存。仅有 WARN 返回 0，任一 FAIL 返回 1。`--json` 的 `checks` 包含 id、status、actual、expected、fix。修复建议只供准备阶段使用。启动时复用安全检查，实际总线、SHM ABI、进程归属、控制权仍要在线核实。

[版本参考](config/versions.lock.yaml) 记录 v3 提交、子模块、依赖与模型摘要。相同分支的提交偏差或工作区改动会告警，主仓分支错误、子模块偏离父仓锁定提交、缓存选错源码或 Trace 开关错误均阻止启动。按实际 Git 状态、已解析路径和参数、契约、构建缓存、模型、程序、依赖版本冻结批次或序列身份。开始后不得调整输入或验收条件。

### 接口契约与离线降级

[脱敏 OpenAPI 快照](config/openapi-snapshot.json) 保存 82 个路径、88 个操作和 56 个模型，保留结构、鉴权、媒体类型和响应状态，省略示例、描述、默认值、脚本和服务地址。它不能替代完整业务语义。HTTP 执行清单由快照投影生成。正常测试不改快照或清单。

- 无 Apifox MCP 时，直接使用快照和 [基线](config/baseline.yaml)。批次报告、运行清单及循环汇总标注 **契约来源：本地快照（未在线核对 Apifox）**。依赖缺失语义的结论单列。
- 有权限时，用 MCP 读取项目 8387612、分支 8154879、模块 7912103 的全部 listEndpoints 和 listDataSchemas 分页。分别把合并后的 `{"items":[...]}` 保存到仓库外的私有临时目录。核实 API 版本，使用下列命令转换。CLI 不自行访问 MCP，环境变量只指向本次独立获取的当天导出，禁止用仓内快照冒充在线数据。
- 比对状态为 ONLINE_VERIFIED、OFFLINE_SNAPSHOT 或 CONTRACT_DRIFT。差异列表保留接口和模型编号，比较命令在有差异时返回 1。独立检查可继续使用冻结基线，受影响项需核对差异。只有单独授权的维护阶段才更新快照、基线和摘要，并运行 `python3 -m rocos_test.contract --generate` 重建清单。

```bash
# PRIVATE 为已存放两份导出的私有目录
python3 -m rocos_test.apifox "$PRIVATE/ops.json" "$PRIVATE/models.json" \
  --branch 8154879 --version 3.0.0 > "$PRIVATE/checked.json"
export ROCOS_APIFOX_SNAPSHOT="$PRIVATE/checked.json"
python3 -m rocos_test.contract
```

## 快速开始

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
- 批次归档优先使用 `ROCOS_TEST_REPORTS`，其次是可写的 `~/Documents/ROCOS测试记录`，再回退到 `${XDG_STATE_HOME:-~/.local/state}/rocos-test/reports`。目录下按版本和批次号分组。原始证据和 campaign 仍在本仓 `results/`。同一归档根目录串行写入。每次自动运行会额外复制证据，需要预留相应空间。原始文件可能含本机路径和诊断信息，仅限本地访问。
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

## 手工构建与依赖前缀

优先使用准备脚本。手工构建时先激活虚拟环境，按上表解析仓库路径。App 的 `cmake/build_pinocchio.sh` 从固定版本的子模块生成依赖前缀。已有兼容的 Pinocchio 3.9.0 前缀可显式设置 `ROCOS_DEPS_PREFIX`，准备脚本会复用它。手工示例使用默认构建子目录。

```bash
ROCOS_APP_DIR=$(python3 -m rocos_test.environment)
ROCOS_MUJOCO_DIR=$(python3 -c 'from rocos_test.environment import config; print(config()["simulator"])')
(cd "$ROCOS_MUJOCO_DIR" && git submodule update --init third_party/rocos-shm)
cmake -S "$ROCOS_MUJOCO_DIR" -B "$ROCOS_MUJOCO_DIR/build/headless" -DCMAKE_BUILD_TYPE=Release -DROCOS_MUJOCO_ENABLE_VISUALIZATION=OFF
cmake --build "$ROCOS_MUJOCO_DIR/build/headless" --target rocos_mujoco_sim --parallel 2
(cd "$ROCOS_APP_DIR" && git submodule update --init 3rdparty/rocos-shm 3rdparty/pinocchio 3rdparty/pin_ik)
if [ -z "${ROCOS_DEPS_PREFIX:-}" ]; then
    (cd "$ROCOS_APP_DIR" && bash cmake/build_pinocchio.sh build)
    ROCOS_DEPS_PREFIX="$ROCOS_APP_DIR/build/deps/prefix"
fi
for flag in ON OFF; do
    out="$ROCOS_APP_DIR/build"
    if [ "$flag" = ON ]; then out="$out/trace"; fi
    cmake -S "$ROCOS_APP_DIR" -B "$out" -DCMAKE_BUILD_TYPE=Release -DROCOS_ENABLE_TRACE="$flag" -DCMAKE_PREFIX_PATH="${ROCOS_DEPS_PREFIX}"
    cmake --build "$out" --target rocosAppMain --parallel 2
done
cmake -S . -B build -DROCOS_APP="$ROCOS_APP_DIR" -DCMAKE_BUILD_TYPE=Release
cmake --build build --target shm_recorder
python3 -m rocos_test doctor --normal --no-viz
```

CMake 首次配置使用 Python 的相同解析逻辑，显式 `-DROCOS_APP` 和已有缓存优先。更换 App 后重新指定实际路径并重建采集器。普通版关闭 Trace，测试版由启动器设置独立的 `ROCOS_TRACE_DIR`。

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
