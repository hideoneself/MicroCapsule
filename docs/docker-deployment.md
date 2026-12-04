# 微舱 Docker 部署与运维

本指南对应仓库中的 `docker/compose.yaml`、三个 Dockerfile 和六个运维脚本。目标是 **Ubuntu 24.04 amd64、Docker Engine、Docker Compose v2、单机 SQLite**。目录名中历史遗留的 Ubuntu 2204 不代表 Docker 版支持 Ubuntu 22.04。平台和应用各用独立容器；原有 Python ZIP 格式、权限、配置和网关访问方式保持兼容。

## 当前启用状态与资源契约

生产路径为 **systemd + 代码部署**；Docker 部署代码和本操作手册保留，但当前未启用，不表示生产服务器已经运行 Docker。本次不包含服务器部署。

两种部署入口遵循相同的应用权限：新注册普通用户默认无授权、市场为空。管理员从「用户管理 → 应用权限」设置 `none / access / manage`；只有管理员能写授权，开发者所有者的固有权限锁定。访问权限只允许市场、可用性、访问与资源；管理权限另允许详情、日志、配置和启停/重启；委派管理账号不能上传/替换、删除或转授权限。开发者所有者可上传/替换和删除自己的应用；管理员可管理全部应用。授权 API 为 `GET/PUT /api/admin/users/{user_id}/app-permissions`，成功写入会作废该用户该应用待兑换的访问凭据，撤权会阻止已有网关会话继续访问。

仪表盘约每 5 秒刷新当前用户可见应用资源。有效运行样本首次显示 `CPU —`，停止态显示「未运行」，无法采样或内存值无效时显示「获取失败」。代码部署的 Linux 采样聚合经 cgroup/进程身份校验的受管进程树 CPU 与 RSS，CPU 按宿主总容量归一化；不保存长期历史。

**Docker/OCI 运行中应用资源目前返回 `unavailable`，停止态返回 `stopped`。** Docker 统计需要后续 runtime-agent stats 协议与签名客户端支持，本次明确跳过，平台不得直接访问 Docker Socket 获取统计。部署模式相同的权限与响应字段不代表所有模式都有可用指标；访问账号仍不得得到 PID、完整容器 ID、宿主路径或原始异常。

## 1. 准备条件与版本

- 目标机先安装 Docker Engine、Compose v2 插件和系统 Python 3；部署脚本不安装 Docker 或系统包。断网机器须另备与 Ubuntu 24.04 amd64 匹配的 deb 及完整依赖，并通过组织批准的离线包流程安装。
- 至少为代理临时目录预留 4 GiB 可用空间；另为镜像、应用虚拟环境、升级快照和备份规划空间。
- 固定三个镜像：`microcapsule/platform:1.1.0`、`microcapsule/runtime-agent:1.1.0`、`microcapsule/python-runner:3.12-1.1.0`。禁止改用 `latest`。安装记录还锁定实际本地镜像 ID；相同标签被替换也会被运维脚本拒绝。
- 运维脚本及其父目录必须由 root 拥有且不可被组或其他用户写入，不可放在 `/tmp` 或普通账号家目录运行。不要修改随版本提供的 `compose.yaml` 来绕过拓扑或摘要校验。
- 平台保持单进程；应用锁与调度器不支持多个 Web worker 或多个平台副本。

## 2. 联网构建与 Compose 安装

在受信任、联网的 Ubuntu 24.04 amd64 构建机，从 `backend/` 源码目录执行。构建会下载固定版本的基础镜像、系统包及锁定的 Python 包：

```bash
docker build --platform linux/amd64 -f docker/platform.Dockerfile -t microcapsule/platform:1.1.0 .
docker build --platform linux/amd64 -f docker/runtime-agent.Dockerfile -t microcapsule/runtime-agent:1.1.0 .
docker build --platform linux/amd64 -f docker/python-runner.Dockerfile -t microcapsule/python-runner:3.12-1.1.0 docker
```

以下安装步骤同样用于在线和离线目标机；三个镜像须已在本地。将本版本 `docker/` 整个目录复制到受保护的发行目录，连同这份指南保留：

```bash
sudo install -d -m 0755 /opt/microcapsule-release-1.1.0
sudo cp -R docker/. /opt/microcapsule-release-1.1.0/
sudo cp docs/docker-deployment.md /opt/microcapsule-release-1.1.0/README.md
sudo chown -R root:root /opt/microcapsule-release-1.1.0
sudo chmod -R go-w /opt/microcapsule-release-1.1.0
sudo sh /opt/microcapsule-release-1.1.0/install-docker.sh --check
sudo sh /opt/microcapsule-release-1.1.0/install-docker.sh
```

脚本检查系统、Docker Socket 的组权限、Compose 版本、本地镜像及存储布局，创建数据目录、私有配置、代理密钥和安装记录，迁移数据库并通过固定 Compose 项目启动平台。容器启动使用本地锁定镜像，不执行在线拉取。不要用源码模板直接 `compose up` 代替安装器；模板的必需目录、密钥和 `DOCKER_GID` 由安装器创建。

默认平台为 `http://服务器地址:8080`，应用网关为独立的 `:8081`。新安装 `admin` 初始密码在 `/opt/microcapsule-docker/data/initial-admin-password.txt`，只在服务器终端读取，首次登录后修改；重装不重置既有管理员。

## 3. 断网发行包

在联网构建机保存三个独立 Docker-save 归档，每个归档仅包含对应镜像。校验文件必须使用归档的 **basename**，不可写带目录前缀的文件名：

```bash
mkdir -p release/images
docker save -o release/images/platform.tar microcapsule/platform:1.1.0
docker save -o release/images/runtime-agent.tar microcapsule/runtime-agent:1.1.0
docker save -o release/images/python-runner.tar microcapsule/python-runner:3.12-1.1.0
(cd release/images && sha256sum platform.tar > platform.tar.sha256)
(cd release/images && sha256sum runtime-agent.tar > runtime-agent.tar.sha256)
(cd release/images && sha256sum python-runner.tar > python-runner.tar.sha256)
```

发行包还应包含 `docker/` 全部文件、本指南、应用示例 ZIP，以及整个交付物的 SHA-256 清单；另行交付所需 Docker deb。镜像 ID、清单和发行包必须通过受信渠道核对，SHA-256 本身不证明发布者身份。仓库中既有的 `build_dist.py`/`install.sh` 是原 systemd 交付入口，不能代替上述 Docker 镜像交付。

在断网目标机校验清单，将发行目录和归档复制到 root 拥有、不可被组/其他用户写入的 `/opt` 路径，先加载本地镜像：

```bash
cd /opt/microcapsule-release-1.1.0/images
sha256sum -c platform.tar.sha256
sha256sum -c runtime-agent.tar.sha256
sha256sum -c python-runner.tar.sha256
sudo docker load -i platform.tar
sudo docker load -i runtime-agent.tar
sudo docker load -i python-runner.tar
sudo sh /opt/microcapsule-release-1.1.0/install-docker.sh --check
sudo sh /opt/microcapsule-release-1.1.0/install-docker.sh
```

此阶段不需要镜像仓库或 Python 包索引。基础镜像构建与干净服务器断网验收必须在真实 Linux Docker 环境完成；单元测试不代替此验收。

## 4. 上传 Python / OCI 应用

上传页先选应用类型，再选 ZIP。所有者和平台管理员可用相同 `app_id` 替换应用；委派管理账号不能上传、升级、删除或转授权限。替换会停止旧应用、替换整个应用目录；应用自己的业务文件和运行时配置文件也可能被替换，升级前须备份。数据库中保存的 ENV / JSON 配置与授权保持不变。

**Python** 为默认选项，兼容已有客户端不传 `runtime_type` 的请求。ZIP 保持 `config.json`、`main.py`、可选 `requirements.txt`、`packages/*.whl` 和静态资源。代码经过现有 AST 扫描，高危结果阻止安装。准备容器使用固定 Python 3.12 Runner，在无网络环境创建 venv，并用 `--no-index --only-binary=:all:` 安装包内 wheel；必须带齐 Python 3.12 / Linux amd64 的依赖，不能带宿主机或其他平台 venv。

**OCI** 仅在 Docker 部署启用。ZIP 根目录必须恰好为 `config.json` 和 `image.tar`，不能有嵌套目录、额外成员、符号链接或目录穿越。`image.tar` 是包含所声明镜像的本地 Docker-save 归档，配置示例：

```json
{
  "app_id": "mysql-reader",
  "name": "MySQL 只读查询",
  "version": "1.0.0",
  "description": "内网只读查询应用",
  "runtime": "oci",
  "image": "example/mysql-reader:1.0.0",
  "container_port": 8080,
  "max_memory_mb": 256,
  "max_cpu": 1.0,
  "read_only": true
}
```

Docker 应用 ID 只含小写字母、数字和连字符，首尾均为字母或数字。完整容器名须为单个 DNS 标签并预留 `-prepare` 后缀：应用 ID 长度最多为 `47 - len(安装实例 ID)`；默认实例 `default` 时最多 40 位，32 位实例时最多 15 位。此约束同时适用于 Python 与 OCI；原生 Python 的 1–64 位旧 ID 并不都能直接迁入 Docker，迁移前须核对。Docker 应用内存为 **64–2048 MiB**，CPU 为 0.1–4 核，PID 为 16–256，只读根文件系统固定启用。上传会复用代理的命名/资源/镜像引用策略预检，不支持的配置返回 400，且在停止旧应用、替换目录或导入镜像之前拒绝。当前网页及 API 上传压缩包上限为 100 MiB（OCI 同样适用），OCI 解压总量上限为 512 MiB；更大镜像包会被拒绝。

HTTP 接口 `POST /api/apps/upload` 使用 multipart 字段 `file` 及可选 `runtime_type=python|oci`，没有镜像 URL、宿主路径或导入路径参数。镜像引用仅从受检包中读取，用于核对归档内容；不会从仓库拉取该引用。平台只安装规范路径下的 `image.tar`，代理再次校验后导入并核对不可变 SHA-256 镜像配置 ID；启动要求数据库中的已核对摘要。

OCI 通过包结构、镜像归档与运行策略检查，**不提供 Python AST 扫描、恶意软件扫描或供应链可信证明**。只安装可信来源的镜像。

准备及数据库提交都成功后才报告安装成功。失败会回滚本次目录替换、元数据、镜像摘要和上传记录；旧应用保持停止，须人工检查后启动。**Docker 镜像导入不属于 SQLite 事务**：成功导入后数据库失败，已加载镜像及其安装实例标签可能保留。旧目录和旧摘要会恢复，启动仍核对旧摘要，不会静默运行新镜像。如果旧标签已变化导致摘要冲突，使用已备份的旧 OCI ZIP 重新上传以重新导入旧镜像，再启动。不要直接修改数据库摘要、删除未知镜像或全局 prune。

## 5. 状态、权限与审计

详情页的紧凑运行轨道显示后端（Docker / Podman / 本机 Python）、健康文字和 12 位不可变容器 ID 摘要。健康可能为健康、不健康、未报告健康检查、已停止或暂不可用；“未报告”不代表业务健康。详情和状态接口查询当前运行服务，列表为已保存状态快照，不逐个访问代理。

访问账号只获得应用可访问/暂不可用，不获得运行后端、容器健康、故障详情、PID 或容器身份。所有者、委派管理账号和平台管理员可查看规范化运行信息。公开状态/生命周期/上传响应不包含完整容器 ID、内部 DNS、Socket、宿主路径、完整内部异常、ENV 或运行配置；有管理权限的配置编辑接口仍按其功能显式读写本应用配置。

用户触发的状态、启停、重启、删除、运行准备、镜像导入、容器创建/删除及上传回滚写入按日轮转的 `audit.*.log`。结构化事件只有 `actor`（账号 ID，后台恢复/调度为 0）、`app`（已验证应用 ID，尚无法识别时为空）、`action`、`result`，action 使用固定操作枚举，result 仅为 `success`、`failure` 或 `denied`，不记录凭据、配置值、归档路径或原始异常。创建、停止、删除、准备及镜像导入在代理返回经核对的成功响应时记录，后续数据库失败不会把已完成的运行时操作改记为失败；重启分别记录旧容器停止/删除和新容器创建。授权更新的拒绝、无效目标和提交失败也记录；即使数据库 rollback 自身失败，授权、生命周期和状态失败审计也不依赖清理成功。已登录但未获授权的状态请求记录 denied，查找/存储失败记录 failure，保持原有 403/404 行为且不访问代理；目录/数据库回滚不完整时记录 `upload_rollback=failure` 并保留可用的旧目录备份。运维脚本另保留事务恢复日志；它们以 root 执行，不属于网页用户事件流。网页日志接口（包括历史文件、汇总和管理员近期审计）只提供时间、级别和固定事件类别。文件名、AUDIT 前缀或四字段 JSON 均不能证明事件来源，因此所有文件文本都不提升为受信审计对象；应用输出即使伪造新式审计结构也只按普通日志投影。结构化审计仍写入服务器文件，API 不回传其字段。任意文本、异常、堆栈和审计细节不会回传；需要详细排查时仅由主机运维在服务器上查看受保护的原文件。启动/恢复/调度和错误处理不再记录完整运行 ID、数据库连接或原始异常。

代理不可用时平台管理页仍可打开，健康显示暂不可用；生命周期操作返回规范化错误，服务不可用为 HTTP 503。不要把未知状态当成健康或绕过代理直接启动应用。

## 6. 端口、防火墙与网络

| 流量 | 当前部署 |
| --- | --- |
| 平台 Web/API | 主机 TCP 8080 |
| 独立应用网关 | 主机 TCP 8081，浏览器必须可达 |
| 应用内部端口 | 仅专用 Docker 网络，不向宿主发布 |
| 运行代理 | 仅 Unix Socket，无 TCP 监听 |
| Docker API | 本地 Socket，不开放远程 TCP |

只向授权网段开放 8080/8081；公网访问需由组织的 TLS 反向代理、安全认证和 Docker 主机防火墙策略控制。Docker 发布端口的过滤应按主机 Docker 防火墙规则核验，不能只凭 UFW 页面判断。平台和应用网关必须使用不同浏览器源；配置的网关 origin 必须与实际浏览器访问的源一致，反向代理不得将应用内容放回平台同源路径。

**当前发布的 `microcapsule-apps` 为 `internal: true`，代理仅允许其配置的共享网络。应用默认不能访问外网/外部数据库；`network_mode=none` 的应用选项当前也不被 Docker 适配器支持。** 设计中的共享网络外连、逐域名白名单和独立无网络任务不在此版本已验证能力内。需要访问企业 MySQL 等外部服务时，先在真实目标环境评审并交付受控网络方案；不要直接编辑受校验 Compose 或把应用放到 host 网络。

## 7. 持久化布局与权限

默认根为 `/opt/microcapsule-docker/`：

| 路径 | 内容 |
| --- | --- |
| `config/config.ini` | 平台及 Docker 运行配置 |
| `data/platform.db` | SQLite 业务数据、权限和已核对镜像摘要 |
| `apps/<app_id>/` | 应用、依赖、业务文件及 OCI 的规范 `image.tar` |
| `uploads/` | 上传临时文件及平台升级包；应用 ZIP 在安装尝试后清理 |
| `logs/` | 平台、应用及审计日志 |
| `secrets/agent-secret` | 安装生成的代理 HMAC 密钥 |
| `agent-tmp/` | 代理导入镜像时使用的隔离临时文件 |
| `backups/` | 完整备份及对应 SHA-256 文件 |
| `.env`、`compose.yaml`、`deployment.json` | 受保护的安装参数、拓扑和镜像锁定记录 |

平台/应用 UID:GID 为 10001:10001，运行代理为 10002:10001。OCI 的规范 `image.tar` 在原子发布前显式设置为平台所有者、共享服务 GID 10001、0640，应用目录为该组可遍历的 0750；即使 umask 为 077 也不依赖默认权限。代理仅能读归档，不能写归档，其他账号不能读取；不要改成 0644/0666。可在隔离 Linux 测试机以 root 执行 `python3 -m unittest discover -s tests -p test_oci_upload_permissions.py -v` 检查 UID 10002 / GID 10001 的实际读取以及禁止写入/读取平台私有文件。配置、数据库文件为 0600；代理密钥为 root:10001、0440，父目录限制遍历；代理临时目录为 10002、0700。密钥权限是为了让两个非 root 服务通过受限组读取，不应照旧文档改成无法读取的 root:root 0600。不要对根目录递归 `chmod 777` 或把代理临时目录改为平台可写。

容器重建不删除持久目录。删除应用与替换应用目录可能删除应用文件，必须有应用级备份。镜像存储仍由 Docker 管理，不在上述业务数据归档中；恢复前必须保留发行版三个镜像，OCI 应用须保留其 `image.tar`。

## 8. systemd 安装迁移

先备份旧 `/opt/microcapsule`，确认当前安装为已知布局、SQLite 及有效的非默认服务密钥。目标必须没有已安装的 Docker 微舱，三个固定镜像已加载。迁移脚本会检查旧服务单元、来源树/数据库和可恢复性，备份旧安装后停止并禁用旧服务，复制业务目录、改写部署路径、迁移数据库，先验证候选平台，再准备应用和恢复运行意图：

```bash
sudo sh /opt/microcapsule-release-1.1.0/migrate-to-docker.sh --check
sudo sh /opt/microcapsule-release-1.1.0/migrate-to-docker.sh
```

旧目录保留，不自动删除。旧安装的自定义目录、外部数据库、异常权限、挂载或无规范镜像包的 OCI 应用可能不符合受支持迁移布局；先解决预检错误，不能跳过它们。

事务提交前失败会尝试停止新服务并恢复原文件/服务状态。提交后的 OCI 准备、应用恢复属于可重试的前向阶段，失败时保留日志和恢复意图，使用原命令 `--resume`；不能保证所有提交后失败都自动回到旧 systemd。不要同时启动旧版与 Docker 版，也不要手动删除 `.transaction-*` 目录。

## 9. 备份、恢复、升级与卸载

每个脚本支持 `--check` 预检。操作串行化；运行中断后按输出对 **原操作** 使用 `--resume`，保留全部恢复文件。

```bash
sudo sh /opt/microcapsule-release-1.1.0/backup-docker.sh --check
sudo sh /opt/microcapsule-release-1.1.0/backup-docker.sh
sudo sh /opt/microcapsule-release-1.1.0/restore-docker.sh /opt/microcapsule-docker/backups/docker-实际时间-随机值.tar.gz --check
sudo sh /opt/microcapsule-release-1.1.0/restore-docker.sh /opt/microcapsule-docker/backups/docker-实际时间-随机值.tar.gz --confirm
```

备份会停止平台和微应用，在停写状态取得一致的 SQLite 与文件快照，验证清单和数据库后发布 `.tar.gz`/`.sha256`，再恢复服务；预留停机窗口。归档含配置、密钥、ENV、业务数据，应按敏感数据离线加密保存。恢复会验证路径、成员、SHA-256、数据库与版本契约，并保留恢复前反向备份。恢复会覆盖当前业务数据，故必须 `--confirm`。不用 tar 手工覆盖正在运行的数据库，也不跨未经验证的版本强行恢复。

新版本升级必须使用 **新发行包中的脚本、拓扑和三镜像归档**，路径均受保护：

```bash
sudo sh /opt/microcapsule-release-新版本/upgrade-docker.sh /opt/microcapsule-release-新版本/images --check
sudo sh /opt/microcapsule-release-新版本/upgrade-docker.sh /opt/microcapsule-release-新版本/images
```

升级先校验归档、已安装镜像及原数据库，再备份、加载镜像、迁移并验证候选；提交前失败回滚，提交后应用恢复失败保留可重试状态。网页中的原平台代码升级入口面向旧 systemd 部署，Docker 平台升级应使用这些版本化运维脚本。

```bash
sudo sh /opt/microcapsule-release-1.1.0/uninstall-docker.sh --check
sudo sh /opt/microcapsule-release-1.1.0/uninstall-docker.sh
```

默认卸载移除本实例托管容器和 Compose 服务，保留业务数据和镜像。显式删除数据或镜像需 `--purge-data` / `--purge-images` 与 `--confirm`，只在已验证备份后使用；脚本拒绝可疑路径/嵌套挂载，不执行全局 Docker prune。保留的部署记录可用于原镜像的同版本重装。

## 10. 故障排查与验收

在服务器上由运维人员检查私有日志，不把原始输出粘贴给访问账号：

```bash
sudo docker compose --env-file /opt/microcapsule-docker/.env -f /opt/microcapsule-docker/compose.yaml ps
sudo docker compose --env-file /opt/microcapsule-docker/.env -f /opt/microcapsule-docker/compose.yaml logs --tail=100 platform runtime-agent
```

- `runtime_unavailable` / 健康暂不可用：检查 runtime-agent、Docker Engine、磁盘和 Socket 组权限；确认两个服务使用同一安装实例和密钥，不开放代理 TCP 或把 Docker Socket 加到平台。
- `preparation_failed`：核对 Python 3.12 amd64 wheel 完整性、依赖版本与只读/目录权限。准备容器断网，不会临时下载缺失依赖。
- `image_policy_conflict` / 身份冲突：核对可信 OCI 归档和安装实例；不要手工改数据库容器 ID 或摘要。上传回滚后标签不符时重新上传已备份旧包。
- 未报告健康检查：OCI 镜像可能未定义健康检查；运行可达性不等于业务可用，需执行实际业务查询。
- 网关 503：核对应用是否运行、代理身份校验、独立网关 origin、8081 防火墙及内部网络；不直接暴露应用端口绕过权限。
- 预检拒绝权限、版本、旧数据库或已有事务：保留文件，修复明确原因后复用原命令；中断恢复用 `--resume`。不要清空数据库或密钥求“重装”。

上线前在干净 Ubuntu 24.04 amd64 上断网完成：系统依赖安装、三镜像加载、首次改密、Python 和 OCI 上传、权限分级、启停/重启、平台恢复、资源限制、网关验证、备份/恢复、迁移及失败恢复。记录当前内部网络对外部 MySQL 的限制，网络方案未交付前不得宣称外部数据库验收通过。

## 11. 运行代理安全边界

平台不挂载 Docker Socket。代理独占本地 Docker API，通过仅两个服务可访问的 Unix Socket 接受 HMAC、时间窗、随机请求 ID 防重放和字段白名单校验的固定协议。它只管理带 `managed=true`、当前安装实例和指定应用标签的对象；应用路径、容器名、镜像别名、命令、挂载、网络和资源选项由策略约束。应用为非 root、只读根、独立 tmpfs、去除 capabilities、禁止提权并有 CPU/内存/PID/日志限制。

Docker Socket 仍是宿主高权限接口，**运行代理属于高敏感可信组件**，不能把此拆分宣称为消除 Docker 提权风险。平台被攻破仍可能通过合法协议操纵本实例应用；应保护平台管理员、代理密钥、发行包和主机。共享应用网络不等于应用间隔离，本版本不提供多节点、高可用或细粒度出站白名单。
