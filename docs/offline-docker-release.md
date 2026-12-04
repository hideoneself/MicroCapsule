# Docker 离线候选包构建与校验

目标为 Ubuntu 24.04 amd64。此工具只接受可信构建机准备的完整输入，不联网、不调用 Docker、不安装系统包。构建成功代表字节验证通过；干净 Ubuntu 联网与断网实机验收全部通过后才可批准发布。当前状态见 `docs/repairs/2026-11-03-docker-validation-report.md`。SHA-256 不证明发布者身份，须通过可信渠道核对外层清单。

```sh
sh docker/build-offline-docker-release.sh --version 1.1.0 \
  --inputs /absolute/path/to/prebuilt-inputs \
  --reader /absolute/path/to/mysql-reader-1.2.0.zip \
  --output-dir offline-release
# 等价入口：python3 build_dist.py --docker-offline（后接上述相同参数）
sh docker/verify-offline-docker-release.sh \
  offline-release/MicroCapsule-docker-offline-ubuntu24.04-amd64-1.1.0.tar.gz
```

输出旁有同 basename 的 `.sha256`。输入缺失、摘要/架构错误或依赖闭包不完整时拒绝构建；不会生成空镜像或空 deb。已有同名产物不会覆盖。三镜像 Docker-save 外层 tar 会按名称、固定权限、uid/gid/mtime=0 重打包，镜像配置和层内容保持原字节；最终 gzip 的 mtime=0。相同输入产生相同输出；不同构建机的 Docker 层时间戳和软件包内容仍可能不同。

输入目录必须恰好包含：

```text
images/image-digests.json
images/platform.tar
images/runtime-agent.tar
images/python-runner.tar
packages/packages.json
packages/<清单中所有 deb>
```

`images/image-digests.json` 示例（摘要必须由实际产物生成，不可复制示例）：

```json
{
  "schema": 1, "version": "1.1.0", "os": "linux", "architecture": "amd64",
  "images": {
    "platform": {"file":"platform.tar", "reference":"microcapsule/platform:1.1.0", "image_id":"sha256:<实际配置摘要>", "sha256":"<实际归档摘要>", "base_image":"python:3.12.12-slim-bookworm@sha256:<可信基础镜像摘要>"},
    "runtime-agent": {"file":"runtime-agent.tar", "reference":"microcapsule/runtime-agent:1.1.0", "image_id":"sha256:<实际配置摘要>", "sha256":"<实际归档摘要>", "base_image":"python:3.12.12-slim-bookworm@sha256:<可信基础镜像摘要>"},
    "python-runner": {"file":"python-runner.tar", "reference":"microcapsule/python-runner:3.12-1.1.0", "image_id":"sha256:<实际配置摘要>", "sha256":"<实际归档摘要>", "base_image":"python:3.12.12-slim-bookworm@sha256:<可信基础镜像摘要>"}
  }
}
```

在联网 Ubuntu 构建机先从可信 registry 查得该 linux/amd64 基础镜像摘要。复制 Dockerfile 到临时构建目录，把每个 `FROM python:3.12.12-slim-bookworm` 替换为该版本加 `@sha256:...`，然后按部署指南的构建命令构建 `--platform linux/amd64`。记录实际 `docker image inspect --format '{{.Id}} {{.Os}} {{.Architecture}}' <完整版本引用>` 与 `sha256sum <归档>`，逐个 `docker save --output inputs/images/<组件>.tar <完整版本引用>`。清单中的基础摘要是构建者的来源记录，离线归档不能独立证明其构建历史。验证器会重新计算配置 ID 与每一层 diff ID，拒绝其他架构和额外 tag。仅支持单镜像 Docker-save 归档；包含外部 URL 的层描述被拒绝。

`packages/packages.json` 含 `schema:1`、`ubuntu:"24.04"`、`architecture:"amd64"`、`baseline:[]`、`packages:[]`。两个数组每项均含实际 `package`、`version`、`architecture`；packages 另含 `file`（仅 basename）与 `sha256`。必须交付 `docker-ce`、`docker-ce-cli`、`containerd.io`、`docker-buildx-plugin`、`docker-compose-plugin` 及干净快照缺少的全部 Depends/Pre-Depends。Engine/CLI 版本必须含 `ubuntu.24.04` 与 `noble`。baseline 只能记录验收用干净 Ubuntu 快照上实际安装的软件，不可用构建机现有环境冒充；快照不同必须重新捕获。每个 deb 的 ar/control 元数据、真实字节 SHA、架构、固定版本及依赖版本条件都会复核。支持 gzip/xz/zstd 的 deb；控制归档和数据归档均完整解压到临时流并验证 tar 终止、成员路径、重复项及类型，从不将包文件解压到宿主文件系统。控制归档禁止链接；数据归档保留不越过包根目录的正常 Linux 符号链接，以及指向同包普通文件的硬链接，拒绝链接祖先路径冲突、设备与 FIFO。每个 control 压缩/展开上限 16 MiB，每个 data 上限 4 GiB，xz/zstd 解码器内存上限 128 MiB。zstd 使用系统 libzstd；其他构建宿主可使用已安装的 zstd CLI（同样限制内存和展开大小），缺少解码器会拒绝。两种后端解码前均独立检查恰好一个普通 zstd frame 的头、块与 checksum 边界；禁止额外普通帧、skippable frame 或任何尾随字节，不能以“解码后 tar 相同”代替原始压缩流校验。遇到虚拟 Provides 或无法表达的依赖语法会拒绝，须用具体可满足依赖的包集合。

在与干净目标快照一致的联网 Ubuntu 克隆中，先配置经过签名验证的 Docker noble apt 源，记录 `dpkg-query -W -f='${Package}\t${Version}\t${Architecture}\n'` 为 baseline；运行 `sudo apt-get --download-only install docker-ce=<固定版本> docker-ce-cli=<固定版本> containerd.io=<固定版本> docker-buildx-plugin=<固定版本> docker-compose-plugin=<固定版本>`。复制本次下载的完整 `/var/cache/apt/archives/*.deb`，用 `dpkg-deb -f <deb> Package Version Architecture` 生成清单并记录每个 SHA。不要把账户配置、apt 密钥、日志、数据库放入 inputs。该静态闭包核对不能替代目标机 `apt-get --no-download` 实装；apt 的 Conflicts/Breaks、维护脚本、内核和 Docker 服务只能实机验证。

Reader ZIP 必须是最新的 `mysql-reader-1.2.0.zip` 及相邻 `.sha256`，内部版本也须匹配。Reader ZIP 只接受该发行应用使用的 ASCII 路径与 stored/deflate 压缩，禁止大小写别名、隐式目录大小写冲突、Unicode/空字符路径、Windows 保留名、文件/目录前缀冲突及类型/斜线标记不一致；main.py 和 config.json 必须为普通文件。每个成员依据原始本地文件头和中央目录校验：文件名、压缩方法、标志、大小与 CRC 必须一致，本地文件区间必须从偏移 0 开始连续且不重叠，不得延伸入中央目录。禁止 data descriptor、加密、未知标志、ZIP64 与 extra 字段。stored 必须压缩/原始大小相等；deflate 以有界 raw-zlib 独立解码到真实流 EOF，完整消费全部压缩字节且无 unused/unconsumed/trailing 字节；压缩输入耗尽后继续以最多 1 MiB 且受剩余大小配额限制的空输入解码调用排空 zlib 缓冲输出；只有没有进展且未达到 EOF 才判为截断，绝不使用代表无界输出的 max_length=0。独立计数实际输出并计算全部输出的 CRC，与元数据比较。不会使用 ZipExtFile 按声明大小截断的 EOF 作为完整性依据。ZIP 压缩包上限 100 MiB、展开合计 512 MiB、单文件 100 MiB、10,000 个成员、中央目录 4 MiB，初始化 ZipFile 前先检查中央目录界限。输入目录、发行包和 Reader ZIP 禁止链接、重复/绝对/穿越路径、特殊文件、凭据及运行数据库。镜像最外层也禁止链接；镜像层中的正常 Linux 文件系统链接保留在层字节内，从不在构建宿主机解压。平台镜像仅允许设计中 `/srv/microcapsule/config.ini` 指向持久配置的符号链接，不能包含实际 config.ini。字节扫描会检查 SQLite 魔数、私钥标记、固定敏感路径与镜像 Env/Labels 中的凭据；这不是任意隐藏秘密或恶意代码的完整检测，输入来源必须可信。

将候选包复制到干净 Ubuntu，先用可信验证器校验，再解压到 root 拥有且不可被组/其他用户写入的 `/opt/microcapsule-release-1.1.0`。可用系统 Python 3 在没有 Docker 时验证。安装所有 deb 时仅允许本地缓存，不允许网络下载：

```sh
cd /opt/microcapsule-release-1.1.0
sha256sum -c SHA256SUMS
sudo apt-get --no-download install ./packages/*.deb
docker version
docker compose version
sudo docker load --input images/platform.tar
sudo docker load --input images/runtime-agent.tar
sudo docker load --input images/python-runner.tar
sudo sh docker/install-docker.sh --check
sudo sh docker/install-docker.sh
```

`docker/compose.yaml` 是安装器验证的原始拓扑。根目录 `compose.yaml` 供只读检查使用；其源码 build context 不用于断网构建。安装器生成受保护的实际 Compose/.env，加载并核对本地镜像 ID，启动时禁止拉取。不要在源模板上直接 `compose up`。本包仅包含镜像运行交付与配置说明，平台源码已在镜像内。

MySQL reader 的外部数据库连通性仍受现有 `microcapsule-apps internal:true` 限制；当前适配器也不接受 `network_mode=none`。不能把这两个已有设计差异标为通过。验收时把一次性数据库容器显式连接到该内部网络进行只读查询；外部 MySQL/完全断网应用是待解决的验收项，详见验证报告。
