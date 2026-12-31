# 微舱（MicroCapsule）离线微应用托管平台

[下载 2.0.6 PostgreSQL 19 Web 向导完整离线安装包和代码升级包](https://github.com/hideoneself/MicroCapsule/releases/tag/v2.0.6-pg19) · [安装说明](docs/postgresql19.md)

当前源码及完整离线安装包版本为 2.0.6。完整包供全新安装；已有平台请使用签名代码升级包，不能用完整安装包覆盖。代码升级要求与现有平台的依赖锁一致。

2.0.6 在更新 Python 微应用时保留应用目录顶层的 SQLite 数据库，并拒绝更新包覆盖已有数据库。

2.0.5 优化 NAS 挂载状态面板，加入状态概览、异常原因、分行巡检时间和更清晰的操作按钮。

2.0.4 将 NAS 存储管理调整为分组连接设置和独立挂载状态面板，优化桌面与窄屏布局。

2.0.3 将存储管理表单改为紧凑网格，让只读选项和保存按钮与连接字段对齐。

2.0.2 优化存储管理中的“只读挂载”选项和“保存并挂载”按钮布局，保存时显示进度并防止重复提交。

2.0.1 的离线安装向导增加外部 PostgreSQL 19 地址选项，可填写服务器 IP、端口、预建空库及账号。安装前检查 TLS、版本和建表权限；备份及升级路径使用所配外部库连接。详见[安装说明](docs/postgresql19.md)。

1.9.7 增加 NAS 组件升级预检、应用详情中的启动前检查，以及存储管理页的 NAS 失败原因、最近巡检和恢复时间。1.9.8 修正非特权平台进程检查 root 专属系统目录时的权限错误。NAS 挂载缺失时每 60 秒自动重试；升级包缺少宿主组件时会在停机前给出缺项。已有安装的系统组件需先补齐，代码升级不会自动安装系统软件包。

1.10.0 将微应用详情调整为顶部状态与操作、主体页签、实时资源侧栏和下方配置页签；运行中的 Python 微应用可保存策略，进程内存与 CPU 限制在下次启动后生效。
1.10.0 完整离线包已在恢复空白快照的 Ubuntu 24.04 测试机上完成断网首次安装和重启验收，验证范围见安装说明。

适用于全新 Ubuntu Server 24.04 amd64。请下载 Release 附件，源码压缩包不含系统依赖。已有 SQLite 实例请勿直接覆盖安装。

面向企业内网隔离环境的微应用自动化托管与调度平台，支持微应用的
上传、静态扫描、沙箱运行、定时调度、日志审计与平台在线升级。

## 当前版本

本版包含独立的接口管理入口、管理员接口授权与审计、异步报表生成与七天文件保留、定时任务历史、平台数据库定时备份、微应用上传预检和本机 Python 微应用回滚，以及宿主 CPU／内存趋势与健康告警确认。

平台运行日志与账号登录、操作审计日志写入平台数据库的 `platform_logs` 表；微应用运行日志写入 `app_logs` 表。管理页面从数据库读取平台和审计记录。文件日志仍作为数据库故障时的恢复副本，旧文件可用 `tools/import_platform_logs.py` 从升级前快照幂等导入。数据库和文件日志均按默认 15 天保留。

一级「接口管理」对管理员、开发者及已有有效接口授权的账号可见。开发者和获授权账号只能查看自己拥有或可调用的接口；只有管理员能新增或更新授权。「系统管理 → 接口授权与审计」仅管理员可见，集中展示现有授权、撤销操作与最近接口审计。接入方法见[接口管理说明](docs/managed-api-registration.md)。

「报表中心」只列出声明支持报表生成的微应用；报表生成异步执行，记录支持分页，完成后可下载。生成文件默认保留七天，每天清理一次；管理员在「系统管理 → 报表权限」为账号授予相应应用的报表权限。

代码部署可通过 [OCI 服务单元](deploy/systemd/microcapsule-oci.service) 接入 Podman。原生 OCI 上传要求服务已配置并就绪，主服务通过 `MICROCAPSULE_OCI_WORKER_SOCKET` 访问本地代理。参考单元使用 `/opt/microcapsule` 安装路径以及已配置 rootless UID/GID 映射的 `micro` 账号。上传的 ZIP 根目录包含 `config.json` 和 `image.tar`。签名升级包用于已有平台，Podman 和配套 systemd 配置需在宿主机上准备。

## 当前部署与应用授权

平台通过 `install.sh` 安装为 systemd 服务。需要运行 OCI 微应用时，可接入独立的 rootless Podman 服务。

新注册普通用户默认没有应用授权，应用市场为空。平台管理员进入「用户管理 → 应用权限」，按应用选择「无权限 / 访问 / 管理」后保存。授权集中在用户管理中；应用所有者和委派管理账号不能转授权限。管理员对全部应用、开发者对自己拥有的应用保留固有管理权限，授权面板将其锁定。

| 应用权限 | 市场与资源 | 访问 | 详情、日志、配置、启停/重启 | 上传/替换、删除 | 修改授权 |
| --- | --- | --- | --- | --- | --- |
| 无权限 | 不可见 | 否 | 否 | 否 | 否 |
| 访问 | 可见，仅公开可用性与资源 | 是 | 否 | 否 | 否 |
| 管理（显式授权） | 可见 | 是 | 是 | 否 | 否 |
| 开发者所有者 | 可见 | 是 | 是 | 是 | 否 |
| 平台管理员 | 全部可见 | 是 | 是 | 是 | 是 |

市场卡片按权限显示操作：访问账号只有「访问」；管理账号可用「详情」及随状态变化的启停操作。访问通过独立应用网关的一次性短期凭据进行，授权变更会作废该用户该应用尚未兑换的凭据；撤权后现有网关会话也无法继续访问。

仪表盘显示后约每 5 秒请求一次当前用户可见应用的资源，离开页面或退出账号后停止轮询；慢请求期间不会叠加请求。`GET /api/apps/resources` 仅返回 `state / cpu_percent / memory_mb / sampled_at`，不接受客户端指定 PID、路径或容器。代码部署在 Linux 上聚合受管进程树的 CPU 与 RSS；CPU 按宿主总容量归一化，首次采样需建立差分基线，显示 `CPU —`。内存为进程 RSS 求和，共享页可能重复计算，不等同于 cgroup 内存账单。

停止的应用显示「未运行」。无法验证进程归属、采样超限、读取失败或内存值无效时显示「获取失败」。运行中的 OCI 应用暂不提供单应用资源采样。管理仪表盘另提供宿主机 CPU 和内存的 24 小时趋势。

## 特性

- 微应用 ZIP 上传 + AST 静态安全扫描（高危拦截）
- Python 微应用强制使用 rootless Bubblewrap 文件系统/PID/用户命名空间隔离；
  cgroup v2 内存、CPU 配额、进程数限制；隔离失败时拒绝运行。
- JWT + RBAC 三级角色（user / developer / admin），密码版本化吊销
- 定时任务调度、按日轮转日志（15 天保留 + 大小拆分）
- 平台升级包在线应用与回滚快照、数据备份脚本

## 从源码构建

直接安装请按 [PostgreSQL 19 离线安装指南](docs/postgresql19.md) 操作。自行打包需要在构建机配置提供 postgresql-19 的 PGDG 软件源。

当前安装入口针对 **Ubuntu 24.04 / Python 3.12**。先在联网的同架构 Ubuntu 24.04
机器安装 `python3-venv`，准备 Python 依赖，再构建部署包。内网目标机另需匹配版本的 `bubblewrap` 及系统依赖：

```bash
bash prepare_offline_env.sh
# 将准备好的源码和 wheels 转交断网签名机，以下命令在签名机运行
SOURCE_DATE_EPOCH="$(git show -s --format=%ct HEAD)" python3 build_dist.py \
  --version "$(cat VERSION)" --commit "$(git rev-parse HEAD)" \
  --key-id prod-1 --signing-key /离线密钥目录/release.key
```

安装 GitHub 官方发布包时，请使用该版本随附的公钥（例如 `prod-1.pub`）验签，无需自行生成密钥。自行构建并签发内部版本时，可以生成自己的 Ed25519 公私钥对，并提前在目标服务器配置信任对应公钥。自行生成的公钥只能验证由配对私钥签发的包，无法验证官方包。

从可信渠道取得安装脚本及配套 systemd 单元，并单独核对公钥。将签名归档和校验文件复制到目标服务器，私钥留在断网签名机。

```bash
sha256sum -c platform_dist.tar.gz.sha256
sudo bash backend/install.sh --package /交付目录/platform_dist.tar.gz \
  --trust-key-id prod-1 --trust-key /独立可信目录/release.pub
```

离线安装使用签名归档内的系统包和 wheel。服务通过独立 venv 启动，读取持久化配置，
保持单 worker（调度与运行时锁尚未支持多 worker）。

命令行新安装的管理员默认为 `admin`，随机初始密码在
`/opt/microcapsule/data/initial-admin-password.txt`，文件权限 600；首次登录必须修改。使用 Web 离线向导时，管理员账号和密码由安装者设置，不生成初始密码文件。
重装不会重置已有管理员密码。

当前安装器默认启用 Bubblewrap，并配置 `Delegate=cpu memory pids`、
`DelegateSubgroup=platform`、`NoNewPrivileges=true`。不再使用旧的 sudo/setpriv
独立用户模式；无需设置 `ENABLE_CONTAINER_SANDBOX=1`，不可同时设置
`ENABLE_APP_USER_ISOLATION=1`。旧版 `tools/prepare_offline_runtime.sh` 仅下载单包，
不是完整离线依赖方案。

安装前以服务账户检查 Bubblewrap 命名空间权限；平台每次通过 `python -m app.run`
启动时再次验证隔离与 cgroup。Ubuntu AppArmor 拒绝 userns 时，安装或服务启动会报错；
应检查发行版 bubblewrap 包和对应 AppArmor 策略，不要全局关闭 AppArmor 来绕过检查。

Python 微应用的 venv 创建和依赖安装也在 Bubblewrap 中执行。依赖安装禁用网络，
仅接受离线 wheel：应用 ZIP 应带 `requirements.txt` 和完整的 `packages/*.whl`。
不得依赖平台 venv、宿主机环境变量或平台数据目录；应用通过自己的 `.env` 和
`runtime_config.json` 获取配置。工作目录仍是本应用目录，另可通过 `/app` 访问。

新应用默认内存 256 MiB、CPU 配额 1 核、最多 128 个进程/线程；CPU 时间上限默认
300 秒（每个进程的 RLIMIT_CPU，非全应用累计 CPU 秒数）。可通过 config.ini 的
`default_max_memory_mb`、`sandbox_cpu_quota`、`sandbox_pids_limit` 调整。已有应用的
数据库资源上限不会自动改写；旧应用可能仍为 2048 MiB，应在 2 GB 服务器上人工核对。

默认运行时共享宿主网络，以兼容平台代理与内网 API；这不是应用间网络隔离。
`container_share_net=false` 会断开应用网络，也会使现有宿主回环代理无法访问该应用。
Bubblewrap 不解决前端同源访问问题，平台同源托管的微应用页面仍须可信。

Ubuntu 上可独立执行完整验收（包括仅在 64 MiB 测试 cgroup 内触发 OOM）：

```bash
sudo systemd-run --wait --pipe --collect --unit=microcapsule-sandbox-check \
  -p User=micro -p Group=micro -p WorkingDirectory=/opt/microcapsule \
  -p 'Delegate=cpu memory pids' -p DelegateSubgroup=platform -p NoNewPrivileges=true -p AppArmorProfile=microcapsule \
  /opt/microcapsule/venv/bin/python /opt/microcapsule/tools/check_bubblewrap.py --exercise-limits
```

OCI 应用需要另外配置 Podman 服务账户、存储和用户命名空间，并导入离线镜像；
本安装脚本不自动完成这些配置。Python 微应用本身的依赖也必须随应用准备。

只分发修复后的代码（不包含离线依赖）可在设置同样构建参数后执行
`python3 build_dist.py --code-only --version <版本> --commit <提交号> --key-id <公钥编号> --signing-key <离线私钥路径>`，
生成 `platform_code_ubuntu2404.tar.gz`。这不是可直接离线安装的完整包。
`SOURCE_DATE_EPOCH`、版本、提交号和源文件相同时，归档 SHA256 保持一致；
`release.json` 会记录构建时间和由 JS/CSS 内容计算的 `asset_version`。

验证代码（在独立 Python 3.12 venv 中）：

```bash
python -m pip install -r requirements-test.txt
python tests/test_fixes.py
python tests/test_integration.py
python tests/test_install.py
python tests/test_bubblewrap.py
```

各测试文件应分别运行；原有 `test_fixes.py` 会安装全局依赖桩。
旧版平台指南中的固定默认密码、系统 pip 和 Ubuntu 22.04 步骤不适用于当前安装入口。

## 运行与维护优化（2026-09-13）

Python 微应用 `config.json` 可增加以下字段：

```json
{
  "app_id": "demo",
  "name": "示例服务",
  "execution_mode": "service",
  "health_path": "/health",
  "max_memory_mb": 256,
  "max_cpu_time_s": 300,
  "restart_limit": 2,
  "max_disk_mb": 1024,
  "network_mode": "shared"
}
```

- `service` 为默认常驻服务，不再按累计 CPU 秒数终止；仍受 CPU 配额限制。`task` 才应用逐进程 CPU 时间预算，退出码 0 会记为正常停止。
- `health_path` 留空时检查 TCP 端口；配置路径时要求 HTTP 2xx，不跟随重定向。默认等待 30 秒，就绪前不会返回启动成功。该检查是启动就绪检查，不是持续的业务健康监测。
- 默认一次只创建/启动一个 Python 应用，等待最长 600 秒；平台恢复应用在后台顺序执行，不阻塞 `/healthz`。
- 内存准入同时检查主机和 systemd 服务可用内存，并保留默认 256 MiB。全部 Python 应用的共同 cgroup 内存上限为服务 MemoryMax 减去保留量；单应用 256 MiB 等数值是上限，不是预占。
- `restart_limit` 默认为 0（保持手动恢复行为），可设 0–5；每 30 秒巡检，对异常退出的常驻服务最多重启指定次数，失败尝试也计数。手动启动/重启重置计数；任务正常完成不重启。
- `max_disk_mb` 默认 1024，覆盖当前应用目录（包括 venv 和依赖）。启动前检查，运行中每 30 秒巡检；超限停止应用并停止自动重试。此为巡检保护，**不是文件系统硬配额**，高速写入可能在两次巡检间超限。
- 上传按 1 MiB 分块写入，保留至少 512 MiB 空间；清理超过 7 天的遗留微应用 ZIP、过期文件日志和分批清理数据库日志。自动代码快照和完整的升级回退目录合计保留最近 3 个、目标容量 1 GiB，至少保留最新一个；外部手工完整备份不会被自动删除。

已有微应用默认迁移为 `service`，原内存数值保持不变。约 2 GiB 服务器上的旧 2048 MiB 应用可能被内存准入拒绝，可在停止应用后调用 `PUT /api/apps/{app_id}/policy`，提交如 `{"max_memory_mb":256}` 调整，无需重新上传或覆盖应用数据。启动失败原因和重启次数在应用详情中显示。生产数据库非 SQLite 时请先使用对应数据库工具备份；本机 PostgreSQL 19 使用 pg_dump 备份。

### 升级路径

`build_dist.py --code-only` 生成带有 Ed25519 签名、`release.json` 清单和 SHA-256 校验文件的代码包。网页上传需通过服务器公钥信任库验签。受保护路径、链接、重复成员和清单不一致的归档会被拒绝。

网页预检成功后返回 HTTP 202 和任务 ID。独立更新服务接管后再次验签，备份数据库和配置，再切换版本并验证健康状态。升级失败时恢复原代码与配置。数据库备份保留供停机人工恢复。

管理员可用 `GET /api/admin/upgrade/jobs/{task_id}` 查看任务状态，运维可用
`sudo journalctl -u microcapsule-updater.service` 检查服务日志。当前发布指针可用
`readlink /opt/microcapsule/current` 查看。需手工回退时，先核对该历史发布的编号和数据库兼容性，再执行：

```bash
sudo /usr/bin/python3 -ISB /usr/local/lib/microcapsule-updater/tools/updater.py \
  --rollback <历史发布编号> --confirm-code-only
```

手工回滚会重新验证历史发布，并保留当前数据库的一致性备份。回滚后应检查服务状态和
`/healthz`，并核对 `/api/system/version`。升级任务指示需要人工数据库恢复时，
应保留数据库备份、当前数据库与日志，在停机维护窗口单独处理。

### 包含微应用数据的完整备份

**以下文件备份不能覆盖 PostgreSQL 数据库。** 请同时执行 [数据库备份](docs/postgresql19.md#备份)。

网页“一键备份”仍为平台代码快照，不含微应用。完整备份使用以下停机工具，包含平台配置、SQLite、微应用代码和数据，排除可重建的 venv、wheel 缓存。路径必须位于安装目录内部；外部数据目录、符号链接或特殊文件会拒绝备份，应由运维按存储实际情况单独备份。

```bash
sudo systemctl stop microcapsule.service
sudo /opt/microcapsule/venv/bin/python /opt/microcapsule/tools/backup_restore.py backup /opt/microcapsule-full-20260913.tar.gz
sudo systemctl start microcapsule.service
```

恢复时提供完整包及同名 `.sha256` 文件：

```bash
sudo systemctl stop microcapsule.service
sudo /opt/microcapsule/venv/bin/python /opt/microcapsule/tools/backup_restore.py restore /opt/microcapsule-full-20260913.tar.gz
# 工具保留 microcapsule-before-restore-* 目录。依赖锁未变时复用平台 venv；
# 若依赖已变，必须先按备份版本锁文件从匹配的离线 wheels 重建平台 venv。
sudo systemctl start microcapsule.service
```

完整恢复替换整个安装目录，因此备份之后新增的应用和数据也会回到备份时的状态；恢复前目录保留用于撤销。系统服务配置不包含在完整包内，应与发行包安装脚本一并归档。

### 离线发行准备

在与目标 CPU 架构一致的联网 Ubuntu 24.04 上运行 `bash prepare_offline_env.sh`。脚本准备锁定的 Python 3.12 wheel 和系统 deb。将准备好的依赖与审阅过的源码传入断网环境，再构建和签名。签名私钥可以用 `tools/release_keys.py generate --private <私钥路径> --public <公钥路径>` 创建，须保存在源码树之外。

交付签名归档、校验文件及可信的安装源码检出。安装脚本会从该检出读取 systemd 单元和独立更新器模块。公钥由独立可信渠道交付。目标环境验收包括实际断网安装、服务启动、签名升级和回滚演练。

### 可选网络和浏览器隔离

- `network_mode: "none"` 只允许用于 `task`，隔离网络命名空间；没有 Web 代理需求的任务可完全断网运行。依赖安装始终断网。
- Web 服务维持 `shared`，可访问宿主网络及内网。当前没有目的地址白名单或独立网络代理，不应将该模式视为网络隔离。
- 在平台 `config.ini` 的 `[security]` 设置 `frontend_sandbox = true` 可启用严格 CSP 浏览器沙箱：不授予同源权限、禁止主动连接和表单提交、限制资源来源，阻止应用脚本访问平台同源存储。此模式会影响 AJAX、表单、部分模块脚本，默认关闭以兼容现有应用。
- 对需要完整交互且来源不可信的 Web 应用，仍应使用独立域名/网关和跨站认证设计；本次未配置 DNS、TLS 或外部网关。

追加回归：`python -m unittest discover -s tests -p test_operations.py`（使用真实依赖，单独进程执行；需要本地回环端口权限）。


### Ubuntu 24.04 实测修正（2026-09-13）

系统默认 AppArmor 用户命名空间限制可能导致 `bwrap: setting up uid map: Permission denied`。安装器现在加载 `deploy/apparmor/microcapsule` 命名策略，并通过 systemd 的 `AppArmorProfile=microcapsule` 仅为平台服务及子进程授予 `userns` 权限，不修改全局 sysctl，也不为所有 `/usr/bin/bwrap` 调用解除限制。已有管理员策略文件会保留；首次安装失败时撤回新建策略。该策略使用 unconfined 模式以授予命名空间权限，实际文件系统/进程隔离由 Bubblewrap 完成。

创建 venv 和安装依赖使用独立的 300 秒 CPU 准备预算，仍保留 90/300 秒墙钟超时；短任务自身的 CPU 预算只在运行 main.py 时生效，避免 1–2 秒任务在准备环境时就被终止。

### 登录会话与安全策略

平台允许多设备同时登录，每次登录使用独立的服务端会话。用户可在“登录设备”中查看并退出单个设备或其他设备；管理员可在用户管理中查看和强制退出指定用户的会话。修改密码会撤销全部旧会话并为当前设备创建一个新会话，管理员重置或修改他人密码会撤销该用户全部会话。

默认策略为：账号连续失败 5 次锁定 15 分钟、同一 IP 每分钟最多 10 次登录、会话最长 12 小时、空闲 30 分钟失效、活动时间最多每 60 秒写入一次。管理员可在用户管理页的“登录与会话安全”控制台调整九项策略；对应 API 为 `GET/PUT /api/admin/security-policy`。配置以原子方式写入 `config.ini` 的 `[security]`，无效或损坏配置会拒绝保存或拒绝启动，不会静默降低安全强度。

若账号被锁定，应等待锁定期结束，或由管理员核对来源 IP 和审计日志后调整策略。若需立即中止访问，可在用户管理中强制退出全部会话；重置密码后应通过安全渠道一次性传递新密码。配置文件写入失败时策略不会部分生效；修复文件权限或内容后重启服务，并通过管理页重新读取确认。历史会话及登录限流记录按保留期分批清理，仍有效的会话不会被维护任务删除。

## NAS 存储管理

原生 Ubuntu 部署可选启用 SMB 3 和 NFS 4。参见[安装与回退步骤](deploy/nas/README.md)。
