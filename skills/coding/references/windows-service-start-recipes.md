# Windows 本地长驻服务启动配方（脱离 Agent 进程树）

> 用途：在 Windows 上以隐藏窗口、独立于 Agent 会话的方式启动本地后端/前端服务，并逐服务确认就绪。何时读：用户要求启动或重启本地服务做联调，且当前运行时工作空间 `.agents/runtime/<原仓库名>/` 没有可用服务脚本时。
> 适用范围：Windows 10/11 + Git Bash 调用 PowerShell；JVM 服务与 Node dev server。其他平台按同等原则（脱离会话、隐藏窗口、日志与 PID 可追踪、有界轮询）自行选型。
> 来源：2026-12-02 共享租赁联调启动验证通过；2026-12-03 脚本化启动实战补充；2026-12-04 重新编译确认规则补充；对应 SKILL.md「按需编译与脚本化启动」第 0–12 条。本文不含凭据。
>
> 脚本契约：每个服务一个 `<运行时工作空间>/.agents/runtime/<原仓库名>/<服务名>.ps1`，统一接收必填 `-RepoDir <目标代码目录>`、`-Action start|stop|status` 与可选 `-Rebuild`（仅 `start`：停止→clean→编译→启动）。同仓库 worktree 共用脚本；脚本验证 Git 顶层与原仓库名一致，不写死 worktree 绝对路径。禁止跨服务聚合启停脚本，也不在被测仓库/worktree 写 `.agents/runtime/`。PID 位于 `.agents/runtime/<原仓库名>/`（`<服务名>-<worktree目录名>.pid`）；运行与构建日志写运行时工作空间 `.agents/out/YYYYMMDD/coding/logs/<worktree目录名>/`；项目凭据在同目录 `<原仓库名>/.env`。

## 1. 启动前现场核验

```powershell
# 端口监听与归属 PID
Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 8082,9000,9011,9006,8088 } | Select-Object LocalPort, OwningProcess
# 现存解释器进程、父进程与命令行
Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(java|node)' } | Select-Object ProcessId, ParentProcessId, CommandLine
# 空闲内存
(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory / 1MB
```

- 旧 PID 文件指向的进程可能已不存在；日志在固定时刻戛然而止且无 shutdown/closing 行，说明进程被外力终止（如随上一会话进程树被杀）。
- 工作目录有 `hs_err_pid*.log` 时先读头部：`# There is insufficient memory`、`# Problematic frame` 是上次崩溃原因，评估内存后再启动。
- 是否需重建：比较产物与修改源码的时间戳，产物更新则只启动不构建；源码更新、构建期配置变化或产物缺失/无效时先向用户确认是否重新编译（见第 4 节），用户要求才 `-Rebuild`。
  `find . -path '*/target' -prune -o -type f -name '*.java' -newer <jar> -print`
- 读 `logback-spring.xml`：`logging.console.threshold`（如默认 WARN → 控制台无 `Started` 行）、文件 appender 路径（如 `./zzlogs/${APP_NAME}`）。

## 2. Java 首次启动判定

首次启动前确认现有 JAR/构建产物、对应源码与构建命令，并解析项目使用的绝对 JDK 路径。比较源码与产物时间戳；产物缺失、无效或源码更新只作为向用户确认是否重新编译的依据，用户确认后用 `-Rebuild` 由脚本对目标模块执行项目原生 clean 和最小构建，否则复用现有产物。Maven worktree 构建可加 `-Dmaven.gitcommitid.skip=true`，避免缺少 Git 元数据导致构建失败。构建及启动命令使用参数数组，Java JAR 启动必须显式包含 `-jar`。

优先使用适用的已有启动脚本和产物。Nacos 地址、namespace、group 等连接项若已确认可由运行参数覆盖，不因连接地址变化重建；配置的实际优先级仍须依据项目版本和配置源确认。前端代理目标与 Nacos 下发的服务端口不一致时，先核对端口映射/代理配置，再决定是否调整；不要因请求路径或端口不匹配盲目 clean/build 或重复启动。`javapath` 等 Java 启动器可能使启动器 PID 与实际 JVM PID 不同，按命令行和进程父子关系确认 JVM，日志与 PID 记录应能区分两者。

首次或未验证的启动命令先单独启动一个服务，确认命令有效且满足启动状态后，再按依赖层和启动峰值预算动态补位；成功的启动配方后续直接复用。已验证且互相独立的服务可在端口、资源和脚本均允许时同批受控并行。每个服务的启动上限独立计时，可并发监视或分批轮询，目标达标后立即结束该目标等待；不得逐个等待完整上限。若某次启动启动下游所需的依赖未满足契约状态，下游保持阻止。最终用每服务已有 `status` 脚本和本轮 PID/日志证据逐个核验。该确认仅检查项目约定的启动状态，不包含健康接口、浏览器或功能验证。

## 3. 分离启动：WMI → 隐藏 PowerShell → Start-Process

要点：`&`、工具内直接 `Start-Process` 仍可能处于 Agent 工具的进程树内，会话结束被连带终止。用 CIM `Win32_Process.Create` 创建进程，其父进程是 WMI 宿主而非 Agent shell。内层脚本用 `-EncodedCommand`（UTF-16LE Base64）传递，避免多层引号转义。WMI 创建的进程不继承当前 shell 的 PATH，java/pnpm 用绝对路径，Node 需要时在脚本内补 PATH。

内层 PowerShell 模板（占位符 `__NAME__`、`__JAR__`、`__REPO__`、`__REPO_NAME__`（原仓库名，非 worktree 目录名）；前端服务把 java 换成 `pnpm.cmd -C <app> dev`，并 `$env:Path = '<nodejs 目录>;' + $env:Path`）：

```powershell
$ErrorActionPreference = 'Stop'
$name = '__NAME__'; $jar = '__JAR__'; $repo = '__REPO__'
$runtimeWorkspace = '__RUNTIME_WORKSPACE__'
$worktreeName = Split-Path -Leaf $repo
$rt = Join-Path $runtimeWorkspace '.agents\runtime\__REPO_NAME__'
$logDir = Join-Path $rt ('logs\' + $worktreeName)
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$out = Join-Path $logDir ($name + '-restart-' + $stamp + '.out.log')
$err = Join-Path $logDir ($name + '-restart-' + $stamp + '.err.log')
try {
  $p = Start-Process -FilePath '<JDK>\bin\java.exe' `
    -ArgumentList @('-Xms256m','-Xmx2048m','-Dfile.encoding=UTF-8','-jar',$jar,'--spring.profiles.active=dev') `
    -WorkingDirectory $repo -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
  Set-Content -Path (Join-Path $logDir ($name + '.pid')) -Value $p.Id
} catch { Set-Content -Path (Join-Path $logDir ('launch-error-' + $name + '-' + $stamp + '.txt')) -Value ($_ | Out-String) }
```

Bash 侧调用（模板用 `<<'PS'` heredoc 保存，`sed` 或参数替换填占位符）：

```bash
launch() { local b64; b64=$(printf '%s' "$1" | iconv -f UTF-8 -t UTF-16LE | base64 -w0)
  powershell -NoProfile -Command "\$si = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ShowWindow=[uint16]0}; \$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine='powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -EncodedCommand $b64'; CurrentDirectory='<repo>'; ProcessStartupInformation=\$si}; 'wmi-rc=' + \$r.ReturnValue"; }
```

- JVM 参数与工作目录沿用项目既有用法；启动命令必须含 `-jar`。从 `hs_err_pid*.log` 的 `Command Line:` 复原命令时会缺 `-jar`（JVM 只记录 jar 路径为 java_command），不可照抄。
- 先拉起启动最快的服务验证命令，再批量拉起；多个重服务错开数秒，降低磁盘与内存峰值。

## 4. 服务脚本与停止安全

启停入口是当前运行时工作空间 `.agents/runtime/<原仓库名>/<服务名>.ps1`，每个服务一个脚本，参数为 `-RepoDir <目标代码目录>`（必填）、`-Action start|stop|status` 与可选 `-Rebuild`。脚本应从 `-RepoDir` 解析 Git 顶层，并拒绝仓库名与 `<原仓库名>` 不一致的目标；同仓库 worktree 共用一套脚本，不将绝对 worktree 路径写入脚本。禁止跨服务聚合启停脚本；可以共享 `common.ps1`。

PID 保存到 `.agents/runtime/<原仓库名>/<服务名>-<worktree目录名>.pid`；运行日志写运行时工作空间 `.agents/out/YYYYMMDD/coding/logs/<worktree目录名>/`，`-Rebuild` 的构建日志写同目录 `<服务名>-build-<yyyyMMdd-HHmmss>.log`。停止服务时，必须同时核对目标端口的 owning process 与进程命令行，二者均确认属于该服务后才停止；PID 文件仅作定位参考。归属不清时不停止，并报告阻塞。

重新编译规则：执行 `start` 前先向用户确认是否需要重新编译（一次一问）；用户在请求中已明确说明时不重复问；用户未说明或未答复时按不重新编译执行（默认），直接用现有产物启动，不得在用户未要求时擅自 clean/编译。单服务且不存在适用的批量入口时，用户要求重建可加 `-Rebuild`：后端 停止→`mvn -B -pl <模块> -am clean package -DskipTests -Dmaven.gitcommitid.skip=true`→启动；前端 operation-preview 停止→低内存 `vite build`（`GOMAXPROCS=1`，`NODE_OPTIONS=--max-old-space-size=768 --max-semi-space-size=32`，自动清空 dist）→preview。多目标时先检查是否有覆盖所有目标及必要依赖的适用构建入口；按 SKILL.md 第 2 节核实输出、依赖、clean 范围、并发冲突和资源预算，再决定复用或逐目标构建。运行中的 jar 被 JVM 占用会导致 clean 失败，故先按停止规则停止（句柄释放延迟见第 8 节）；编译成功才启动，失败不启动并以退出码 5 返回构建日志路径；只有清理范围互不重叠且资源预算允许时才并行，否则串行。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File <运行时工作空间>/.agents/runtime/<原仓库名>/<服务名>.ps1 -RepoDir <目标代码目录> -Action start
# 用户确认需重新编译时在末尾追加 -Rebuild（停止→clean→编译→启动）
```

## 5. 启动后 10 秒快速检查

- 读新 PID 文件；确认进程存活、`err` 日志为空、`out` 日志在增长；有 `launch-error-*.txt` 直接读原因。
- 典型失败：`错误: 找不到或无法加载主类 <jar 路径>` → 缺 `-jar`；`wmi-rc` 非 0 → 命令行或目录错误。
- 核对脱离成功：`Get-CimInstance Win32_Process -Filter "ProcessId=<pid>"` 的 `ParentProcessId` 对应进程已不存在。

## 6. 就绪轮询（有上限，逐服务）

- 每个服务同时满足三项才算达到启动状态：进程存活、目标端口由本次服务进程持有、启动标志（`Started <App>` 或应用自定义标志）出现。
- 标志位置逐服务确认：控制台阈值 WARN 的服务只在文件日志出现 `Started`；追加写的文件日志按启动时间过滤行。
- 轮询间隔 15 秒；总上限取历史最慢启动耗时的 1.5–2 倍（示例：单服务 133–192 s，四服务并发拉起后全部就绪约 2–3.5 分钟）。超时后看日志与进程，报告失败/仍在启动，不重复启动。
- 脱离会话后服务会继续运行；结束任务时只停止能确认归属的 PID。

## 7. 独立运行验证：注册中心核对

本节属于启动后的独立运行/集成验证，不属于启动状态确认。仅在用户明确要求并单独授权时执行；普通启动不得调用注册中心接口。凭据从 `<运行时工作空间>/.agents/runtime/<原仓库名>/.env` 读取，只输出必要实例信息，不回显 token 或密码：

```bash
set -a; source <(tr -d '\r' < <运行时工作空间>/.agents/runtime/<原仓库名>/.env); set +a
TOKEN=$(curl -s -X POST "http://${NACOS_SERVER_ADDR}/nacos/v1/auth/login" --data-urlencode "username=$NACOS_USERNAME" --data-urlencode "password=$NACOS_PASSWORD" | sed -nE 's/.*"accessToken":"([^"]+)".*/\1/p')
curl -s "http://${NACOS_SERVER_ADDR}/nacos/v1/ns/instance/list?serviceName=upms&groupName=$NACOS_GROUP&namespaceId=$NACOS_NAMESPACE&accessToken=$TOKEN"
# 只打印 hosts[].ip:port healthy enabled
```

- 配置注入方式先确认：`bootstrap.yml` 的 `@discovery.server-addr@` 是 Maven resource filtering，在 `-P <profile>` 构建期烘焙进 jar；切换环境要重新构建，运行时改 `NACOS_*` 环境变量无效。
- 实例 IP 不是预期网卡（VPN/Tailscale 在线时注册到 `100.x` 地址）：本机访问不受影响，跨机器访问异常。处理：断开 VPN 后重启，或启动参数加 `--spring.cloud.inetutils.preferred-networks=<网段>`，由用户决定。

## 8. 坑清单

| 现象 | 原因 | 处理 |
|---|---|---|
| 上一会话启动的服务全部消失，日志无关闭标志 | 服务处于 Agent 进程树内，会话结束时被连带终止 | 用第 3 节方式启动，并核对父进程已不存在 |
| 进程启动后立即退出，err 日志「找不到或无法加载主类 <jar>」 | 命令缺 `-jar`（从 hs_err 复原命令易漏） | 补 `-jar`；先拉起一个服务确认命令有效，再按预算补位 |
| 控制台始终没有 `Started` 行 | 控制台日志阈值 WARN，INFO 只写文件 appender | 到文件日志（如 `zzlogs/<app>/`）按启动时间查 |
| zzlogs 里也没有 `Started` 行但端口已监听、已注册 | INFO 日志 sink 逐服务不同：有的只写控制台重定向 out.log（如 upms/wms），有的只写 zzlogs（如 gateway） | 双源检测：同时查 `zzlogs/<app>/*.log` 与启动重定向的 out.log，任一命中即算 |
| `.ps1` 脚本中某行赋值后变量为 null、循环体整段不执行，无任何报错 | 脚本为 UTF-8 **无 BOM** 且含中文注释：PS 5.1 按 ANSI/GBK 误读，多字节序列吞掉换行符，后续整行代码被并入注释 | 所有 `.ps1` 保存为 UTF-8 with BOM；脚本内注释一律用英文（实测踩坑：`$x = @{}` 下一行即为 null） |
| `Start-Process -FilePath xxx.cmd` 后 `$p.ExitCode` 恒为 null，成功构建被误判失败 | .cmd 经 cmd 包装启动，ExitCode 不回传 | 不依赖 ExitCode；用构建日志尾部 `BUILD SUCCESS` / `BUILD FAILURE` 判定 |
| 杀掉旧实例后立即 `mvn clean` 报 Failed to delete target/classes | Windows 杀进程后文件句柄释放有延迟 | 停止逻辑内轮询端口真正释放（最长 10s）再返回；构建前置停服时留 1–2s 缓冲 |
| 多 JVM 同时启动时随机一个原生内存崩浄（hs_err：insufficient memory，malloc Chunk::new） | 启动峰值（Xmx + 堆外 0.5–1GB）叠加超过空闲物理内存；空闲内存小于估算峰值和时必现 | 按空闲内存动态补位：预算 = 空闲×0.88；每 JVM 峰值记账 = Xmx + 1GB；服务就绪后释放名额立即补下一个，不整批同时拉起 |
| Maven `-o` 离线构建偶发比在线慢或失败 | 离线依赖元数据缓存缺失/插件需网络 | 失败自动转在线重试一次；两者都固化在脚本内 |
| 注册中心实例 IP 为 `100.x`/虚拟网卡 | VPN 或 Tailscale 网卡被 InetUtils 选中 | 断开 VPN 重启，或指定 preferred-networks（用户决定） |
| WMI 启动的进程找不到 java/pnpm | 未继承 Agent shell 的 PATH | 用绝对路径，脚本内补 PATH |
| 失败拉起留下多个空/错误日志 | 首批命令错误即批量拉起 | 属本次临时产物，清理或在报告中列出 |
| nacos 连接信息是构建期烘焟（bootstrap.yml `@key@`），换环境要重建？ | resource filtering 在 package 期替换 | 连接项可运行时覆盖：`-Dspring.cloud.nacos.discovery.*/config.*` 系统属性优先级高于烘焟值；jar 不用重建（已验证：同一 jar 注册到不同 nacos 成功） |
| nacos 实例查询为空 | 服务注册发生在 Started 之后数秒 | 就绪判定后延迟几秒查询，空实例重试（≤4 次、间隔 3s） |

## 上游模块改动后的 fat jar 产物验证（多模块 Maven）

**适用**：多模块 Maven 项目中改动 common/framework 等上游模块后，打包并部署目标服务前；以及"修复已提交但部署后行为不变"的排查。

**根因**：目标服务单模块打包（`-pl X` 不带 `-am`）从本地 Maven 仓库取上游模块 jar——本地仓旧 jar 进包，git 代码新但产物旧。跨机器部署时两台机器的本地仓都可能旧。

**验证（30 秒，构建后必做）**：解包 fat jar 检查上游模块是否为本次新代码——读服务 jar 内 `BOOT-INF/lib/<上游模块>.jar`，再在其内读改动过的 `.class` 字节，搜本次新增的方法名/字符串：

```python
import zipfile
svc = zipfile.ZipFile('<服务>/target/<服务>.jar')
up = 'BOOT-INF/lib/common-monitor-1.0.0.jar'
svc.extract(up, '<临时目录>')
inner = zipfile.ZipFile('<临时目录>/' + up)
cls = 'com/sinomis/common/monitor/subscribe/RuleSceneActionSubscriber.class'
print('has new code:', b'hasUsableLocation' in inner.read(cls))  # 本次新增的方法名字符串
```

False 即旧包：`mvn clean install -pl <上游模块>` 后重新打包目标服务。跨机器部署失败反复出现时，第一嫌疑是构建机本地仓旧 jar，不是代码。

**实例（2026-12-10，basic-platform-service）**：common-monitor 新增 `hasUsableLocation`（报警定位有效性修复）后，两台机器构建的 monitor-service.jar 均打入 14:41 的旧 common-monitor，导致报警联动修复"部署后不生效"多轮排查；zipfile 搜类字符串定位后重新 install 修复。
