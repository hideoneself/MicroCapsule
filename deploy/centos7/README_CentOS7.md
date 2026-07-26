# 微舱（MicroCapsule）CentOS 7 内网离线部署指南

本目录提供在 **CentOS 7 内网（无外网）环境**部署微舱平台的全部脚本与说明。

平台技术栈为 FastAPI + Pydantic 2，需要 Python 3.10+，而 CentOS 7 自带 Python 3.6。本方案使用**预编译的 Python 3.10 包**直接部署，无需在目标机编译，避开源码编译的各种未知报错。

---

## 一、目录内容

| 文件 | 用途 | 在哪台机器运行 |
|---|---|---|
| `install_centos7.sh` | **主安装脚本**：部署 Python、装依赖、配 systemd/防火墙 | 目标机（内网离线） |
| `fetch_offline_deps.sh` | 备料：拉取 CentOS 7 兼容的离线 wheel | 联网机器（任意系统） |
| `check_offline_deps.py` | 预检：出库前校验 wheel 能否在 CentOS 7 安装 | 联网机器 / 目标机 |
| `prepare_offline_env_centos7.sh` | 自制 Python 3.10 预编译包（**已有包则不需要**） | 联网的 CentOS 7 构建机 |
| `microcapsule.service` | systemd 单元参考模板 | — |

---

## 二、关于预编译 Python 包

包名 `python310_prebuilt.tar.gz`，放在 `backend/` 目录下即可被安装脚本自动识别。

已实测确认的特征：

- **Python 3.10.16**，x86_64，**glibc 最低要求 2.17**——与 CentOS 7 精确匹配。
- 顶层为 `python/` 与 `ssl/` 两个目录。**自带 OpenSSL 1.1.1w**（CentOS 7 只有 1.0.2，而 Python 3.10 的 ssl 模块要求 1.1.1+，所以必须自带）。
- 静态 libpython（无 `.so`），**运行时不需要设置 `LD_LIBRARY_PATH`**。
- `venv` 与 `ensurepip` 可用（内置 pip 23.0.1），**离线即可创建虚拟环境**——这是微应用沙箱能正常工作的前提。

> ⚠ **必须解压到 `/opt/microcapsule-build`，不可改路径。**
> 编译期前缀被写死在两处：pip 脚本的 shebang（`#!/opt/microcapsule-build/python/bin/python3.10`）和 `_ssl.so` 的 RUNPATH（`/opt/microcapsule-build/ssl/lib`）。换路径会导致 pip 与 ssl 失效。`install_centos7.sh` 已按固定路径处理，无需手工干预。

### 依赖的系统库

预编译 Python 的扩展模块依赖以下 CentOS 7 自带库，安装脚本会自动预检并尝试 `yum install`：

`libffi`(libffi.so.6)、`readline`(libreadline.so.6)、`ncurses-libs`(libncursesw/libtinfo/libpanelw.so.5)、`bzip2-libs`、`xz-libs`、`sqlite`、`gdbm`、`expat`、`zlib`、`libuuid`

内网无 yum 源时，可从 CentOS 7 安装光盘的 `Packages/` 目录取对应 rpm 手工安装。

> 注：`sqlite3` 模块链接的是**系统** `libsqlite3.so.0`，在 CentOS 7 上是 3.7.17。平台使用的 WAL 模式自 SQLite 3.7.0 起支持，因此可正常工作。

---

## 三、⚠ 内网离线的关键前提：wheel 必须 CentOS 7 兼容

这是最容易在现场翻车的地方，务必重视。

CentOS 7 的 glibc 是 2.17。近年 PyPI 上不少包只发布 `manylinux_2_24 / 2_28 / 2_34` 标签的 wheel，**这些在 CentOS 7 上装不上**。而内网是离线的，现场无法临时补包。

**当前包内已实测发现的问题**（请务必修复后再出库）：

| 位置 | 包 | 现有 wheel | 问题 | 处理 |
|---|---|---|---|---|
| `wheels/` | **greenlet 3.5.3** | `manylinux_2_24/2_28` | **阻断**。SQLAlchemy 在 x86_64 上强制依赖它，装不上则平台依赖整体失败 | 换 `greenlet<3.2`（3.1.1 有 manylinux2014 wheel） |
| `apps/new-chat-orc/packages/` | **cryptography 49.0.0** | 仅 `manylinux_2_34` | **阻断**。oracledb 强制依赖 | 换 `manylinux2014` 版本 |
| `apps/new-chat-orc/packages/` | **pandas 2.3.3** | `manylinux_2_24/2_28` | **阻断** | 换 `pandas<2.3`（2.2.x 有 manylinux2014 wheel） |
| `wheels/` | bcrypt / cryptography 的 `manylinux_2_34` 副本 | — | 冗余（同包已有 2014 版本），不影响安装 | 可删以减小体积 |

修复办法——在**任意一台联网机器**上（不必是 CentOS 7）执行：

```bash
bash deploy/centos7/fetch_offline_deps.sh
```

该脚本用 pip 的平台标签参数强制只下载 CentOS 7 能装的 wheel，并自动带上版本约束文件：

```bash
pip download -r requirements.txt -d wheels \
    -c deploy/centos7/constraints-centos7.txt \
    --only-binary=:all: \
    --python-version 310 --implementation cp --abi cp310 \
    --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 \
    --platform manylinux2010_x86_64 --platform manylinux1_x86_64
```

其中 `--only-binary=:all:` 既是使用 `--platform` 的前提，也确保不会拉到需要现场编译的源码包（内网没有编译环境）。

### 版本约束文件 `constraints-centos7.txt`

用来钉住"已知会踩坑"的包，免去逐个试错。目前预置：

```
greenlet>=3.0,<3.2      # SQLAlchemy 强制依赖；3.5.x 起仅发布 glibc>=2.24 的 wheel
pandas>=2.0,<2.3        # 2.3.x 起同样；2.2.x 仍有 manylinux2014 wheel
numpy<2.3               # 配合 pandas 2.2.x；2.3 起不再支持 Python 3.10
```

用的是**版本范围**而不是精确 pin：配合 `--only-binary` 与 `--platform`，pip 会在范围内自动挑出有 CentOS 7 兼容 wheel 的最新版本。

采用 constraints 而非直接改 `requirements.txt`，是因为 greenlet 属于 SQLAlchemy 的**传递依赖**——写进 requirements 会把它变成平台的直接依赖，语义不对；constraints 只限定版本、不新增依赖。

若将来又有别的包因新版抬高 glibc 要求而下载失败，按报错在该文件里补一条上界即可，不必改动任何 `requirements.txt`。

**出库前请务必跑一次预检：**

```bash
python3 deploy/centos7/check_offline_deps.py
```

它会同时扫描 `wheels/` 和所有 `apps/*/packages/`，区分「冗余文件」与「阻断项」，退出码非 0 即代表不可用于 CentOS 7。`install_centos7.sh` 在安装前也会自动跑一次，不通过就中止，避免装到一半失败。

---

## 四、部署流程

```
┌─ 联网机器（任意系统）─────────────┐      ┌─ 目标机（CentOS 7 内网离线）──────┐
│ 1. fetch_offline_deps.sh          │      │ 3. 解压平台包                      │
│    拉 CentOS7 兼容 wheel          │ 拷贝 │ 4. install_centos7.sh              │
│ 2. check_offline_deps.py 预检     │ ───▶ │    预检系统库 → 部署 Python →      │
│ 2. python build_dist.py 打包      │      │    建 venv 离线装依赖 →            │
│                                   │      │    systemd + firewalld → 启动      │
└───────────────────────────────────┘      └────────────────────────────────────┘
```

### 目标机操作

```bash
# 解压平台包
mkdir -p /opt/microcapsule && tar xzf platform_dist.tar.gz -C /opt/microcapsule

# 把预编译 Python 包放进 backend/
cp python310_prebuilt.tar.gz /opt/microcapsule/backend/

# 一键安装
cd /opt/microcapsule/backend
sudo bash deploy/centos7/install_centos7.sh
```

安装脚本依次完成：系统库预检 → 部署预编译 Python（含自检）→ 离线依赖兼容性预检 → 拷贝代码（保留已有 `config.ini`）→ 建 venv 离线装依赖（含导入自检）→ 建服务用户/权限/SELinux 上下文 → 装 systemd → 开 firewalld → 启动并校验。

完成后访问 `http://<服务器IP>:8080`，默认账号 `admin / admin123`（**首次登录立即改密**）。

可用环境变量：`INSTALL_DIR`、`PY_TARBALL`、`SERVICE_USER`、`PORT`、`SKIP_DEP_CHECK=1`。

---

## 五、微应用（插件）的离线安装

平台对微应用插件本来就是全离线设计的，无需外网：

- 每个微应用 ZIP 内自带 `requirements.txt` 与 `packages/*.whl`。
- 沙箱启动应用时用 `pip install --no-index --find-links packages/` 安装，**完全不访问网络**。
- 每个应用独立 venv，由预编译 Python 的内置 `ensurepip` 创建，同样离线可用。

因此内网使用时，只需保证**打包微应用时把依赖 wheel 放进 `packages/`，且这些 wheel 是 CentOS 7 兼容的**。为某个微应用备料：

```bash
# 在联网机器上，只拉微应用插件的依赖
bash deploy/centos7/fetch_offline_deps.sh --apps
```

上传前用 `check_offline_deps.py` 复检一次，可以避免应用上传后启动时才报依赖错误。

---

## 六、防火墙与 SELinux

- **firewalld**：安装脚本自动 `firewall-cmd --add-port=8080/tcp`。用 iptables 的请手动放行。微应用会占用 5000 起的端口，按需一并放行。
- **SELinux**：Enforcing 下监听 8080（非特权端口）与自身目录读写均不受限；脚本会对安装目录和 `/opt/microcapsule-build` 执行 `restorecon -R`。若改用 80/443 等特权端口，需另行配置（`semanage port` 或置于反向代理之后）。

---

## 七、日志

- 平台日志 `logs/platform.log` **按日切分**，历史文件形如 `platform.log.2026-07-25`，仅保留最近 `log_retention_days` 天（默认 30，见 `config.ini`）。
- 微应用日志按日保存为 `logs/<app_id>.<YYYY-MM-DD>.log`。
- 超期日志由平台每日自动清理，启动时也会清理一次。

---

## 八、平台升级 / 回滚

- 管理员登录后进入「**平台升级**」页面，上传新版 `platform_dist.tar.gz`，暂存校验通过后点「应用升级」。
- 采用「暂存 + 一键脚本重启」：备份当前版本 → 覆盖代码（保留 `config.ini`、`data/`、用户微应用）→ 离线装依赖 → 迁移 → `systemctl restart microcapsule`。
- 页面无法自动触发时（如权限不足），按提示在服务器执行：
  ```bash
  sudo BACKEND_DIR=/opt/microcapsule/backend bash deploy/upgrade_apply.sh
  ```
- 回滚：升级页选择历史备份点「回滚」，或手动执行 `deploy/upgrade_rollback.sh`（`BACKUP=<备份文件>`）。回滚仅还原代码与配置，不回退数据库结构。

> 升级包同样要满足上面第三节的 wheel 兼容性要求，否则升级时的依赖安装会失败。

---

## 九、常用运维命令

```bash
systemctl status microcapsule           # 服务状态
systemctl restart microcapsule          # 重启
journalctl -u microcapsule -f           # 实时日志
tail -f /opt/microcapsule/backend/logs/platform.log

# 依赖兼容性自查
python3 /opt/microcapsule/backend/deploy/centos7/check_offline_deps.py

# 卸载（保留数据）
sudo bash deploy/centos7/uninstall_centos7.sh
# 彻底卸载
sudo bash deploy/centos7/uninstall_centos7.sh --purge
```
