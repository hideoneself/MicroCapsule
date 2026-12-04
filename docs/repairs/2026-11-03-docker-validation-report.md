# Docker 离线发行验证报告

日期：2026-11-13。目标 Ubuntu 24.04 amd64。**状态：候选包工具已实现；现有业务机只读联网兼容性预检通过，但发行未批准。没有生成生产发行归档。**

构建/验证宿主实际为 `Darwin arm64`，`docker`、`podman` 和 `dpkg-deb` 均不存在，没有可用 Ubuntu/Docker 测试主机。真实三镜像及 Ubuntu Docker deb 输入缺失。所有测试镜像/deb 都是临时目录中的合成 fixture，测试结束即删除，不能用于安装或冒充发布。

## 本地可验证结果

- 首轮 TDD：`python3 -m unittest discover -s tests -p test_docker_release.py -v`：14 方法，29 个预期断言失败（入口不存在）；`/private/tmp/task10-red.log`。
- 首轮 GREEN：14 通过，6.981 秒；`/private/tmp/task10-green2.log`。
- 第二轮 TDD：增加尾随 tar 数据、配置大小写歧义、镜像归档链接/重复/穿越、Reader ZIP 链接/重复、Debian epoch/tilde 基线依赖测试；19 方法中 3 个预期失败（尾随数据和大小写歧义尚未拦截）；`/private/tmp/task10-hardening-red.log`。
- 第二轮 GREEN：19 通过，9.561 秒；`/private/tmp/task10-hardening-green.log`。覆盖真实 CLI、标准 Debian ar/control 与 Docker-save 合成字节、确定性输出、空目录验证、外层/递归校验、三镜像配置及层摘要、linux/amd64、固定引用、基础摘要、deb 版本/架构/依赖闭包、最新 Reader、凭据/SQLite/链接/危险路径、输入缺失与不覆盖旧输出。
- 实际 `../microapps/dist/mysql-reader-1.2.0.zip`：相邻 SHA-256 和内部 31 个成员检查通过；未上传到真实平台。
- 最终工作树复验：19 通过，9.587 秒，`/private/tmp/task10-final.log`；干净 Git index 导出复验：19 通过，9.575 秒，`/private/tmp/task10-index-final.log`。
- 所有 `docker/*.sh` 通过 `sh -n`；3 个涉及 Python 文件通过编译；`node --check static/js/app.js`、两个既有 JS 行为回归、工作树/暂存区 whitespace 检查通过。无 Docker，因此未运行 Compose CLI。
- 完整既有回归由控制器另行运行并记录。此报告不把未运行的测试计为通过。

## 现有业务机只读联网兼容性预检（2026-11-13）

经用户明确授权，仅对 `192.0.2.10` 执行不停机、无数据写入的只读检查。未上传文件、未启动或创建容器/镜像、未停止或重启服务、未修改配置、未连接数据库执行 SQL。该主机正在运行现有 systemd 版微舱和 MySQL Reader，因此本节只证明宿主前置条件与当前业务健康，**不等同于 Docker 安装、迁移、回滚或离线发行验收**。

- 宿主：Ubuntu 24.04 LTS noble、amd64/x86_64、内核 6.8.0、cgroup v2、AppArmor enabled。
- Docker Engine：client/server 29.1.3、API 1.52、linux/amd64、overlayfs、systemd cgroup；Docker Compose 2.40.3。Docker、containerd、microcapsule 三个服务均 active，`NRestarts=0`。
- 当前 Docker 没有容器和镜像；默认 bridge 为 `172.17.0.0/16`。本次未拉取镜像或运行测试容器。
- 当前平台 `/health` 返回 HTTP 200；随包只读 healthcheck 返回 0。平台 systemd 服务 active/enabled，主进程约 119 MiB，检查当日 warning-or-higher 日志计数为 0。
- 资源：4 vCPU、约 3.8 GiB 内存（检查时约 3.0 GiB available）、2 GiB swap；根卷 48 GiB，约 33 GiB 可用、inode 使用 8%。满足兼容性预检，但不代表三镜像和离线 deb 的实际容量已验收。
- Python 3.12.3、bubblewrap 0.9.0、zstd 已安装；安装目录由 `micro:micro` 管理，`config.ini` 为 0600，平台数据/日志目录权限符合现有 systemd 安装预期。
- 内部 MySQL `192.0.2.10:3306` TCP 可达；未使用账号登录、未执行查询或写入。
- 端口冲突：现有业务占用 8080、8081 和 Reader 的 5000。默认 Docker Compose 不能在该业务机上直接启动，否则会与现有平台冲突。
- 外网预检：访问 Docker noble Release 与 Docker Registry 均失败（HTTP 连接结果 `000`）。因此不能依赖该主机在线拉取镜像或 Docker 离线依赖；正式部署须使用在可信联网构建机生成并校验的完整离线包。
- 防火墙工具 `ufw` 未安装；本次未修改 nftables/iptables。正式切换前须另行核对宿主防火墙和上游网络 ACL。

结论：宿主内核、架构和 Docker 基础能力兼容；现有业务健康。但端口占用、无外网和生产数据使其不适合作为干净/断网/失败注入测试机。联网功能验收、Compose 启动、UID 10001/10002 边界、备份恢复和迁移回滚仍保持 Pending/Blocked。

## 明确的 Pending / Blocked 验收项

| 项目 | 状态 | 原因 / 所需证据 |
| --- | --- | --- |
| 三个真实 amd64 镜像构建与 `compose config` | Blocked | 无 Docker；须记录构建命令、真实配置 ID、基础 digest 与退出码 |
| noble Docker Engine/CLI/containerd/Buildx/Compose deb 集与依赖 | Blocked | 无实际离线 deb；须有相同干净快照 baseline、真实 control、SHA 与 apt 实装日志 |
| 生产候选归档、外层 SHA 与从空目录重新校验 | Blocked | 未有真实输入；当前仅临时合成 fixture 验证 |
| 联网 Ubuntu 登录/Reader/权限/重启/恢复 | Pending | 没有 Ubuntu 主机与真实服务证据 |
| 干净 Ubuntu 断网安装及全部功能复验 | Pending | 必须使用清洁快照、禁用外网、保留网络阻断与安装证据 |
| 只暴露 8080/8081、无 Docker Socket/平台数据越界、资源限制 | Pending | 静态/单元测试不能代替 `docker inspect` 与实机探测 |
| SQLite 一致备份/恢复、systemd 迁移与注入失败回滚 | Pending | 仅可在复制安装和一次性数据上演练 |
| Linux 独立 UID 10001/10002 真实读写边界 | Pending | macOS 无法提供 Linux UID 容器环境 |
| 桌面/移动端/键盘可访问性 | Pending | Task 9 未获得浏览器实测证据 |
| 外部 MySQL 与 `network_mode=none` | Blocked | 当前网络 `internal:true` 不保证外部 MySQL；适配器拒绝 none，均为已知实现/设计差异 |

合成 fixture 的镜像/包摘要只是测试数据。本报告未记录任何虚构生产摘要或成功的 Ubuntu 退出码。清单和 SHA 仅证明字节一致；输入来源及基础镜像来源须另经可信构建流程确认。静态 deb Depends/Pre-Depends 检查不执行 apt 的 Conflicts/Breaks、maintainer scripts 或内核/daemon 验证。

## 联网构建机检查表

1. 在隔离、联网 Ubuntu 24.04 amd64 克隆中确认 `cat /etc/os-release; dpkg --print-architecture; uname -m`，预期 noble/amd64/x86_64。不要把输出中的主机名、账号、数据库凭据加入公开报告。
2. 使用可信 Docker noble apt 源与完整版本号准备三个镜像和全部 deb。按 `docs/offline-docker-release.md` 的输入 schema 创建 `inputs/`。基础镜像 `python:3.12.12-slim-bookworm@sha256:<真实摘要>` 必须从可信 registry 解析，复制 Dockerfile 后替换 FROM，再运行：

```sh
# 在只含受审查代码的 HEAD 导出目录执行，FROM 已替换为实际 digest。
docker build --platform linux/amd64 -f docker/platform.Dockerfile -t microcapsule/platform:1.1.0 .
docker build --platform linux/amd64 -f docker/runtime-agent.Dockerfile -t microcapsule/runtime-agent:1.1.0 .
docker build --platform linux/amd64 -f docker/python-runner.Dockerfile -t microcapsule/python-runner:3.12-1.1.0 docker
mkdir -p inputs/images inputs/packages
docker save -o inputs/images/platform.tar microcapsule/platform:1.1.0
docker save -o inputs/images/runtime-agent.tar microcapsule/runtime-agent:1.1.0
docker save -o inputs/images/python-runner.tar microcapsule/python-runner:3.12-1.1.0
docker image inspect --format '{{.Id}} {{.Os}} {{.Architecture}}' microcapsule/platform:1.1.0 microcapsule/runtime-agent:1.1.0 microcapsule/python-runner:3.12-1.1.0
sha256sum inputs/images/*.tar
```

3. 在与断网目标一致的干净 Ubuntu 克隆上捕获 `dpkg-query -W -f='${Package}\t${Version}\t${Architecture}\n'` 作为 baseline。通过 apt 仅下载固定版本的 Engine/CLI/containerd/Buildx/Compose 以及完整缺失依赖；每个 deb 用 `dpkg-deb -f <实际文件> Package Version Architecture` 和 `sha256sum` 填写清单。不要把示例占位符作为版本或摘要。缓存中不能混入其他发行版/架构包。
4. 有真实输入后，从 backend 执行；记录每条退出码与实际摘要：

```sh
sh docker/build-offline-docker-release.sh --inputs inputs --reader ../microapps/dist/mysql-reader-1.2.0.zip --version 1.1.0 --output-dir offline-release
sh docker/verify-offline-docker-release.sh offline-release/MicroCapsule-docker-offline-ubuntu24.04-amd64-1.1.0.tar.gz
(cd offline-release && sha256sum -c MicroCapsule-docker-offline-ubuntu24.04-amd64-1.1.0.tar.gz.sha256)
```

## 干净 Ubuntu 安装与功能复验命令

在联网克隆先完成一次全流程，再恢复干净快照并在虚拟机/宿主防火墙阻断所有外网（保留控制台及内部测试网），执行同一检查表。不能在已装 Docker 的构建机上冒充干净断网安装。用可信校验脚本先验证归档，不从未经验证的归档执行代码。保存快照标识、网络阻断规则、命令退出码、脱敏终端日志。

```sh
# 以下全部在 Ubuntu 24.04 amd64 控制台执行；候选包已复制到当前目录。
sha256sum -c MicroCapsule-docker-offline-ubuntu24.04-amd64-1.1.0.tar.gz.sha256
sh /path/to/trusted/backend/docker/verify-offline-docker-release.sh MicroCapsule-docker-offline-ubuntu24.04-amd64-1.1.0.tar.gz
sudo install -d -m 0755 /opt/microcapsule-release-1.1.0
sudo tar --no-same-owner -xzf MicroCapsule-docker-offline-ubuntu24.04-amd64-1.1.0.tar.gz -C /opt/microcapsule-release-1.1.0
sudo chown -R root:root /opt/microcapsule-release-1.1.0
sudo chmod -R go-w /opt/microcapsule-release-1.1.0
cd /opt/microcapsule-release-1.1.0
sha256sum -c SHA256SUMS
sudo apt-get --no-download install ./packages/*.deb
docker version
docker compose version
sudo docker load --input images/platform.tar
sudo docker load --input images/runtime-agent.tar
sudo docker load --input images/python-runner.tar
docker image inspect --format '{{.Id}} {{.Os}} {{.Architecture}}' microcapsule/platform:1.1.0 microcapsule/runtime-agent:1.1.0 microcapsule/python-runner:3.12-1.1.0
# 逐一与 images/image-digests.json 的 image_id/architecture 核对，不能只看 load 文本。
DOCKER_GID="$(stat -c '%g' /var/run/docker.sock)" docker compose -f docker/compose.yaml config -q
sudo sh docker/install-docker.sh --check
sudo sh docker/install-docker.sh
curl --fail http://127.0.0.1:8080/healthz
curl --fail http://127.0.0.1:8081/healthz
docker ps --format '{{.Names}} {{.Ports}}'
sudo ss -lntp
sudo python3 -m unittest discover -s /path/to/backend/tests -p test_oci_upload_permissions.py -v
```

通过 8080 登录并在首次登录后修改密码（只在目标控制台读取初始凭据，不复制进报告）。上传 `examples/mysql-reader-1.2.0.zip`，通过管理界面配置一次性只读数据库账号。数据库测试镜像须单独预先固定摘要并离线保存；它不是平台三镜像的一部分。把测试数据库容器显式接入 `microcapsule-apps` 内部网络，不开放宿主端口；用 Reader 执行只读分页/字段查询并验证写入被拒。每一步保存脱敏截图/断言：访问账号不能管理；委派管理账号能启停但不能上传升级/删除转授权；所有者与管理员操作符合既有规则。检查普通响应/日志没有完整容器 ID、内部路径、凭据。

```sh
# 平台已经安装后使用安装器生成的受保护配置重启，不能用源码模板代替。
sudo docker compose --project-name microcapsule --env-file /opt/microcapsule-docker/.env -f /opt/microcapsule-docker/compose.yaml restart
curl --fail http://127.0.0.1:8080/healthz
curl --fail http://127.0.0.1:8081/healthz
sudo sh docker/backup-docker.sh --check
sudo sh docker/backup-docker.sh
# 从备份命令输出选择实际新归档后，先检查再恢复。
sudo sh docker/restore-docker.sh /opt/microcapsule-docker/backups/<实际归档>.tar.gz --check
sudo sh docker/restore-docker.sh /opt/microcapsule-docker/backups/<实际归档>.tar.gz --confirm
```

恢复前后比较测试用户/授权/Reader 查询结果和 SQLite quick_check，不只检查健康端点。用 `docker inspect` 确认动态容器三 ownership 标签、非 root、ReadonlyRootfs、CapDrop、no-new-privileges、CPU/Memory/Pids、无 PublishedPorts、仅自己应用目录、无 Docker Socket/平台数据库挂载；确认应用重启后保留相同业务状态并由标签验证恢复。

在另一个可丢弃快照中复制旧 systemd 安装到 `/opt/microcapsule`，先 `sudo sh docker/migrate-to-docker.sh --check` 再 `sudo sh docker/migrate-to-docker.sh`。验证授权/数据/运行状态不变。恢复该快照，在测试副本注入健康检查失败后再迁移，确认非零退出、旧 systemd 已重新启用、数据库及目录恢复且新容器停止；保留恢复日志与反向备份。不要在真实在用安装上做失败注入。

所有 Pending/Blocked 项均须取得实际 Ubuntu 证据才能更新为 Passed。当前候选包元数据固定声明 `acceptance=pending-ubuntu24.04-amd64`，字节验证器不能自行证明运行验收完成。


## 修复轮次 1：离线嵌套归档完整性

修复首次评审的两个 Important 问题：Debian data.tar.* 不再跳读，所有 gzip/xz/zstd 控制与数据成员均受限解压并完整检查 raw tar；Reader ZIP 入口须为普通文件，拒绝路径/类型/大小写/Unicode 冲突，逐个成员完整读取以完成 CRC 检查。均不执行包内脚本或把包数据解压到宿主路径。

新增回归使用真实 CLI 并重算真实字节的外层 SHA、递归清单、包/Reader SHA，确保校验器因内容错误拒绝，而非先遇到旧摘要。包含评审复现的无效 Debian 数据、目录 main.py、文件/子路径冲突、1 MiB 后的 stored 与 deflate 损坏；另测 gzip/xz 截断/尾随/校验损坏、tar 截断/尾随/重复/设备/FIFO/不安全链接、zstd、展开配额及中央目录配额。使用 3 MiB 正常包成员验证跨解码块处理。

初始修复 RED：26 个方法中 39 个预期失败，`/private/tmp/task10-fix1-red.log`。补充路径 RED：2 个方法中 3 个预期失败，`/private/tmp/task10-fix1-additional-red.log`。Reader LZMA 格式的受限支持回归先产生 1 个预期失败，`/private/tmp/task10-fix1-zip-method-red.log`。修复后，实际 Reader 1.2.0 的 31 个成员仍通过完整读取检查。最终工作树复验 30 个测试全部通过，29.694 秒，`/private/tmp/task10-fix1-final3.log`；干净导出结果在 implementer report 中记录。

系统 libzstd API 按本机安装的 zstd.h 公开流式接口调用，并直接用真实动态库验证正常/损坏帧；非 Linux 宿主可使用本机 zstd CLI。xz/zstd 解码内存上限 128 MiB，数据临时流最多 4 GiB、控制流最多 16 MiB；Reader 仅允许 stored/deflate，避免其他解码器绕开内存限制。软件包的实际 apt 安装、来源验证及所有 Ubuntu 运行验收状态仍未改变；仍没有生产发行归档。


## 修复轮次 2：压缩流边界与伪造 ZIP 大小

修复残余 Important 问题 R1/R2。zstd 的 libzstd 与 CLI 后端现在共用受限的单帧结构预检，独立检查普通帧 magic、头部/窗口、每个 block 和可选 checksum 的字节边界，最后位置必须精确等于 ar 成员终点。额外普通帧、空帧、skippable 帧和尾随数据均拒绝，不因 CLI 丢弃不可见帧而接受隐藏内容。格式依据 [Zstandard 官方格式说明](https://github.com/facebook/zstd/blob/dev/doc/zstd_compression_format.md)，运行时不联网。

Reader 不再用 ZipExtFile 声明大小驱动的读取来证明完整性。先核对本地/中央文件名、方法、标志、CRC 与压缩/原始长度，再检查所有本地区间连续、无重叠且不进入中央目录。明确拒绝 descriptor、加密/未知标志、extra 和 ZIP64。stored 检查压缩/原始长度相等并读取所有原始字节；deflate 用最多 1 MiB 输出块的 raw-zlib 独立解码，要求实际 EOF、压缩输入精确耗尽，无 unused/unconsumed/trailing 字节；实际输出长度和全部 CRC 独立计算，应用真实展开配额。

新增六个回归方法先产生 19 个预期失败（`/private/tmp/task10-fix2-red.log`）。真实 build/verify CLI 均覆盖带非空隐藏内容的 zstd skippable 帧、第二普通/空帧、stored/deflate 同时伪造本地与中央大小为 4 并写入前缀 CRC、deflate 截断 EOF/尾随/第二流、101 MiB 实际输出伪装为 4 字节，以及非法本地偏移、区间重叠、标志/字段不一致和未引用字节。每次仍重算真实 SHA 与清单，且回归先证明原 ZipFile 读取只得到伪造的 pass 前缀。工作树最终 37 个方法通过（42.438 秒，`/private/tmp/task10-fix2-final2.log`），包括单 segment frame 的三种 content-size 字段长度与四种 dictionary-ID 长度的 12 个正常编码变体；干净导出结果见 implementer report。

实际 Ubuntu、apt/Docker/Compose、离线安装及生产归档状态未改变；所有待验收项仍为 Pending/Blocked，没有生产归档。


## 修复轮次 3：合法 deflate 边界输出

修复 Important 回归 R3：raw-deflate 输入耗尽且 unconsumed_tail 为空时，zlib 仍可缓冲输出或结束位。现在继续进行受剩余声明/展开配额限制的空输入解码（每次最多 1 MiB，至少保留一字节的越界探测，不使用 max_length=0），累计输出/CRC 并要求真实 EOF。没有输出进展且未达到 EOF 才判截断。输出超过声明或配额、真实截断、unused/unconsumed/trailing 数据仍拒绝，不通过放松完整性条件接受正常文件。

新增两个方法首先产生 1 个预期失败（`/private/tmp/task10-fix3-red.log`）：正常 level-1 ZIP，常规 main.py，assets/padding.txt 为 `(abcd 重复)[:1 MiB+1]`，本地/中央大小与 CRC 全部真实。正例同时覆盖邻近 +2/+3/+7/+31/+127/+128/+129 字节与压缩级别 1/6/9，均先由独立 ZipFile 完整读取得到正确数据，再走 build 和 standalone verify。负例截断该边界流一或两字节，并将大资源伪造成 1 MiB 的前缀 CRC/大小，确认排空过程仍拒绝缺失 EOF 和额外输出。既有 101 MiB 隐藏展开、尾随和第二流负例保留。

工作树最终 39 个方法全部通过，45.675 秒，`/private/tmp/task10-fix3-final.log`；干净导出验证见 implementer report。没有生产归档；实际 Ubuntu 与所有运行验收 Pending/Blocked 状态不变。
