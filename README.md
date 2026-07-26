# 微舱 MicroCapsule

面向**企业内网隔离环境**的微应用自动化托管与调度平台。

管理员通过 Web 界面上传符合规范的微应用 ZIP 包，平台自动完成静态安全扫描、解压部署、创建独立虚拟环境、离线安装依赖、分配端口并拉起子进程，同时提供生命周期管理、定时调度、日志查看与平台自升级能力。全流程**不依赖外网**。

---

## 特性

- **进程级沙箱托管** —— 每个微应用独立 venv、独立子进程、独立端口，互不干扰；支持内存配额与 stdout/stderr 实时日志捕获。
- **全离线部署** —— 平台与微应用的依赖均通过本地 wheel（`--no-index --find-links`）安装，适用于无外网的内网环境。
- **上传即扫描** —— 微应用上传时执行 AST 静态安全扫描，发现高危调用直接拒绝入库。
- **RBAC 权限模型** —— user / developer / admin 三级角色，开发者仅能操作自有应用；JWT 认证，首次登录强制改密。
- **定时调度** —— 以 cron 风格配置微应用的定时启动计划。
- **平台自升级** —— Web 页面上传新版平台包，采用「暂存 + 一键脚本重启」模式：自动备份 → 覆盖代码 → 离线装依赖 → 迁移 → 重启，失败可一键回滚。
- **日志按日切分** —— 平台与各微应用日志按天保存，超过保留期（默认 30 天）自动清理。
- **数据库可平滑演进** —— 通过连接串在 SQLite / MySQL / Oracle 间切换，默认 SQLite。

---

## 技术栈

FastAPI 0.109 · SQLAlchemy 2.0 · Alembic · Uvicorn · python-jose(JWT) · bcrypt
前端为无框架依赖的原生 SPA（单个 `app.js`）。

**运行环境要求：Python 3.10+**

---

## 目录结构

```
backend/
├── app/
│   ├── main.py              应用入口与生命周期
│   ├── config.py            配置加载（config.ini）
│   ├── database.py          引擎/会话/时区工具
│   ├── version.py           版本号（读取 VERSION 文件）
│   ├── api/                 auth / apps / admin / tasks / upgrade 路由
│   ├── models/              User / MicroApp / AppLog / ScheduledTask
│   ├── services/            sandbox 沙箱引擎、scanner 静态扫描、
│   │                        scheduler 调度器、log_manager 日志管理、auth 认证
│   └── middleware/          错误处理 / 请求日志 / 安全头
├── deploy/
│   ├── upgrade_apply.sh     平台一键升级
│   ├── upgrade_rollback.sh  平台回滚
│   └── centos7/             CentOS 7 离线部署全套脚本与文档
├── static/ · templates/     前端资源
├── alembic/                 数据库迁移
├── config.ini.example       配置模板
└── requirements.txt
```

> 运行时目录（`apps/`、`data/`、`logs/`、`uploads/`）与离线依赖（`wheels/`）不在版本控制内，由部署流程生成。

---

## 快速开始（开发环境）

```bash
git clone <你的仓库地址>
cd backend

python3.10 -m venv venv
source venv/bin/activate            # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp config.ini.example config.ini    # secret_key 留空，首次启动自动生成

uvicorn app.main:app --host 0.0.0.0 --port 8080
```

访问 `http://localhost:8080`，默认管理员 `admin / admin123`，**首次登录会强制要求修改密码**。

---

## 内网离线部署

### CentOS 7

CentOS 7 自带 Python 3.6，无法运行本项目。完整方案（含预编译 Python 3.10、依赖备料、systemd/防火墙/SELinux 配置）见：

**[`deploy/centos7/README_CentOS7.md`](deploy/centos7/README_CentOS7.md)**

```bash
# 联网机器：备料（强制拉取 CentOS 7 兼容的 wheel）
bash deploy/centos7/fetch_offline_deps.sh

# 出库前校验
python3 deploy/centos7/check_offline_deps.py

# 目标机（内网离线）
sudo bash deploy/centos7/install_centos7.sh
```

### ⚠ 离线依赖的 glibc 兼容性

这是内网部署最容易翻车的地方。CentOS 7 的 glibc 是 2.17，而近年 PyPI 上不少包只发布 `manylinux_2_24 / 2_28 / 2_34` 标签的 wheel，**在 CentOS 7 上装不上**；离线环境又无法临时补包。

因此本项目提供：

- `deploy/centos7/fetch_offline_deps.sh` —— 用 pip 平台标签强制只下载 CentOS 7 可安装的 wheel，可在任意联网机器上运行。
- `deploy/centos7/constraints-centos7.txt` —— 钉住已知会踩坑的包版本（如 `greenlet<3.2`、`pandas<2.3`）。
- `deploy/centos7/check_offline_deps.py` —— 出库前预检，扫描 `wheels/` 与各微应用 `packages/`，区分冗余文件与真正的阻断项，退出码非 0 即不可用于 CentOS 7。安装脚本也会自动调用它，不通过即中止。

### Ubuntu 22.04

依赖自带 Python 3.10，直接建 venv 离线安装即可，参考 `build_dist.py` 生成分发包。

---

## 微应用规范

微应用以 ZIP 包上传，包内需包含：

| 文件 | 必需 | 说明 |
|---|---|---|
| `main.py` | 是 | 入口，从环境变量 `APP_PORT` / `APP_HOST` 读取监听地址 |
| `config.json` | 是 | 元数据：`app_id`、`name`、`version`、`description`、`max_memory_mb` |
| `requirements.txt` | 否 | 第三方依赖声明 |
| `packages/*.whl` | 否 | 离线依赖（内网环境必需） |

平台为每个微应用创建独立 venv，并以 `--no-index --find-links packages/` 离线安装依赖，**全程不访问网络**。

> 内网使用时请确保 `packages/` 内的 wheel 同样满足目标系统的 glibc 要求，可用上文的 `check_offline_deps.py` 校验。

---

## 配置说明

配置位于 `config.ini`（从 `config.ini.example` 复制）：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `database.connection` | `sqlite:///./data/platform.db` | 支持 SQLite / MySQL / Oracle |
| `platform.log_retention_days` | `30` | 日志保留天数，超期自动删除 |
| `platform.upgrade_dir` | `./data/upgrades` | 升级包暂存与备份目录 |
| `platform.default_max_memory_mb` | `2048` | 微应用默认内存上限 |
| `security.static_scan_enabled` | `true` | 上传时静态安全扫描 |
| `server.port` | `8080` | 监听端口 |
| `server.secret_key` | 空 | 留空则首次启动自动生成并写回 |

---

## 安全提示

- 默认管理员 `admin / admin123` 仅用于首次登录，平台会强制改密后才放行其他接口。
- `config.ini` 含自动生成的 `secret_key`，已在 `.gitignore` 中排除，请勿提交。
- 静态扫描只拦截高危模式，不能替代对上传代码的人工审核。

---

## 许可证

暂未指定。如需开源分发，请在仓库根目录添加 `LICENSE` 文件。
