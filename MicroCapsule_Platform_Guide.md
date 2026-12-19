> PostgreSQL 19 新装版请优先阅读[安装、验收和备份说明](docs/postgresql19.md)。以下 SQLite 配置仅适用于原版。

# 微舱（MicroCapsule）平台二次开发与部署指南

>
> 上传页支持 Python / OCI 选择；Python 为默认格式，OCI ZIP 仅含根目录 `config.json` 和 `image.tar`，上限 100 MiB。所有者和管理者可见规范化运行后端、容器健康及 12 位身份摘要；访问账号只见应用可用性。OCI 不经过 Python AST 扫描，升级前请备份应用数据。当前 Docker 内部网络不支持外部数据库访问。

> 版本：1.1.0 | 目标读者：平台开发者、系统管理员、运维人员

---

## 一、系统架构

### 1.1 整体架构

微舱（MicroCapsule）是一个基于 **FastAPI** 的微应用自动化托管平台，采用反向代理架构：

```
┌──────────────────────────────────────────────────────────┐
│                      用户浏览器                            │
└──────────────┬───────────────────────────────────────────┘
               │ HTTP/HTTPS
               ▼
┌──────────────────────────────────────────────────────────┐
│                  MicroCapsule 主平台                       │
│  ┌────────────────────────────────────────────────────┐  │
│  │              FastAPI（uvicorn）                      │  │
│  │  ┌────────┐ ┌────────┐ ┌──────┐ ┌──────────────┐  │  │
│  │  │ 认证API │ │ 应用API │ │ 管理 │ │ 反向代理路由  │  │  │
│  │  └────────┘ └────────┘ └──────┘ │ /app/{id}/*  │  │  │
│  │                                  └──────┬───────┘  │  │
│  └─────────────────────────────────────────┼──────────┘  │
└────────────────────────────────────────────┼──────────────┘
                                              │ 本地转发
        ┌──────────┬──────────┬───────┬───────┼───────┬──────────────┐
        ▼          ▼          ▼       ▼       ▼       ▼              ▼
   ┌────────┐ ┌────────┐ ┌────────┐ ┌────────┐ ┌────────┐ ┌──────────┐
   │ 微应用1 │ │ 微应用2 │ │ 微应用3 │ │ 微应用4 │ │ 微应用5 │ │ ... 更多 │
   │ :5000   │ │ :5001   │ │ :5002   │ │ :5003   │ │ :5004   │ │          │
   └────────┘ └────────┘ └────────┘ └────────┘ └────────┘ └──────────┘
```

### 1.2 核心技术栈

| 组件 | 技术 | 说明 |
|------|------|------|
| Web 框架 | FastAPI (0.109+) | 异步高性能框架 |
| ASGI 服务器 | Uvicorn (0.27+) | 生产级 ASGI 服务 |
| ORM | SQLAlchemy 2.0 | 异步/同步双模式 ORM |
| 数据库 | SQLite / MySQL / Oracle | 可平滑切换 |
| 认证 | JWT (python-jose) + bcrypt | 无状态令牌认证 |
| 前端 | 原生 JavaScript SPA | 无外部依赖 |
| 沙箱 | 子进程 + venv | 进程级隔离 |
| 迁移 | Alembic | 数据库版本控制 |

### 1.3 目录结构

```
MicroCapsule/
├── app/                          # 平台主程序
│   ├── main.py                   # FastAPI 入口（生命周期、路由、反向代理）
│   ├── config.py                 # 配置管理（config.ini + 自动生成 secret_key）
│   ├── database.py               # 数据库引擎与会话管理
│   ├── log_utils.py              # 日志工具（每日轮转、审计日志）
│   ├── api/                      # REST API 路由
│   │   ├── auth.py               # 用户认证（注册/登录/改密）
│   │   ├── apps.py               # 微应用管理 CRUD
│   │   ├── admin.py              # 系统管理（用户、日志、升级）
│   │   └── tasks.py              # 定时任务管理
│   ├── models/                   # SQLAlchemy 数据模型
│   │   ├── user.py               # 用户模型（bcrypt + RBAC）
│   │   ├── app.py                # 微应用 + 运行日志模型
│   │   ├── task.py               # 定时任务模型
│   │   └── upgrade.py            # 平台升级包模型
│   ├── services/                 # 业务逻辑服务层
│   │   ├── auth.py               # JWT 认证 + 权限矩阵
│   │   ├── sandbox.py            # 沙箱执行引擎
│   │   ├── scanner.py            # AST 静态安全扫描
│   │   └── scheduler.py          # 定时任务调度器
│   └── middleware/
│       └── error_handler.py      # 全局异常、安全过滤、请求日志
├── static/                       # 前端静态资源
│   └── js/
│       └── app.js                # SPA 前端应用
├── templates/
│   └── index.html                # SPA 入口页面
├── apps/                         # 已部署的微应用（运行时）
├── wheels/                       # 离线 Python 依赖
├── alembic/                      # 数据库迁移脚本
├── config.ini                    # 平台配置
├── build_dist.py                 # 分发包打包脚本
├── DEPLOY.md                     # 原有部署说明
├── DEPLOY.html                   # 原有部署说明（HTML）
└── data/                         # 运行数据目录（自动创建）
```

### 1.4 请求生命周期

```
浏览器 → FastAPI → 中间件链（Security → ErrorHandler → RequestLog）
         ├── /api/*        → API 路由（认证 + 权限校验）
         ├── /app/{id}/*   → 反向代理到微应用
         ├── /static/*     → 静态文件服务
         └── /*            → SPA 前端 或 catch_all 路由
```

---

## 二、开发环境搭建

### 2.1 环境要求

| 项目 | 要求 |
|------|------|
| Python | >= 3.10 |
| pip | >= 21.0 |
| OpenSSL | >= 1.1.1（bcrypt/cryptography 编译所需） |
| 磁盘 | 10 GB（含微应用） |
| 内存 | 4 GB（推荐 8 GB） |
| 操作系统 | Linux / macOS / Windows |

### 2.2 安装步骤

```bash
# 1. 克隆项目
cd MicroCapsule

# 2. 创建虚拟环境
python3 -m venv venv
source venv/bin/activate  # Linux/macOS
# venv\Scripts\activate   # Windows

# 3. 安装依赖
pip install -r requirements.txt

# 4. 创建配置
cp config.ini.example config.ini

# 5. 启动开发服务器（热重载模式）
uvicorn app.main:app --host 0.0.0.0 --port 8080 --reload
```

### 2.3 配置说明

配置文件 `config.ini`：

```ini
[database]
connection = sqlite:///./data/platform.db

[platform]
apps_dir = ./apps
uploads_dir = ./uploads
logs_dir = ./logs
data_dir = ./data
default_max_memory_mb = 2048
default_max_cpu_time_s = 300

[security]
static_scan_enabled = true

[server]
host = 0.0.0.0
port = 8080
secret_key =                    # 留空自动生成 64 位随机 hex 密钥
```

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `connection` | SQLite | 数据库连接字符串 |
| `apps_dir` | `./apps` | 微应用部署目录 |
| `uploads_dir` | `./uploads` | ZIP 上传暂存目录 |
| `logs_dir` | `./logs` | 日志输出目录 |
| `data_dir` | `./data` | 运行时数据目录 |
| `static_scan_enabled` | `true` | 上传时是否进行 AST 静态扫描 |
| `secret_key` | 自动生成 | JWT 签名密钥，空值首次启动自动生成 |

> **注意**：`secret_key` 首次启动自动生成并写回 `config.ini`，请勿篡改，丢失后所有 JWT 令牌将失效。

### 2.4 验证开发环境

```bash
# 健康检查
curl http://localhost:8080/
# 预期返回 SPA 页面或 JSON 信息

# 查看实时日志
tail -f logs/platform.*.log
```

### 2.5 首次启动行为

平台首次启动时自动执行以下操作：

1. 创建数据目录（`data/`、`logs/`、`uploads/`、`apps/`）
2. 初始化数据库（自动建表）
3. 创建默认管理员账号 `admin / admin123`
4. 生成随机 `secret_key` 并写入 `config.ini`
5. 启动定时任务调度器（30 秒轮询）
6. 自动恢复之前运行中的微应用

> ⚠️ 首次登录后请立即修改默认管理员密码！

---

## 三、生产部署

### 3.1 生产启动

```bash
# 方式一：直接启动（建议使用进程管理器守护）
uvicorn app.main:app --host 0.0.0.0 --port 8080 --workers 2

# 方式二：使用 nohup
nohup uvicorn app.main:app --host 0.0.0.0 --port 8080 --workers 2 > app.log 2>&1 &
```

### 3.2 Supervisor 配置示例

```ini
[program:microcapsule]
command=/opt/microcapsule/venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8080 --workers 2
directory=/opt/microcapsule
user=www-data
autostart=true
autorestart=true
stdout_logfile=/opt/microcapsule/logs/supervisor_stdout.log
stderr_logfile=/opt/microcapsule/logs/supervisor_stderr.log
environment=PATH="/opt/microcapsule/venv/bin:%(ENV_PATH)s"
```

### 3.3 打包分发部署

```bash
# 开发机：打包
cd MicroCapsule
python build_dist.py
# 输出: ../platform_dist.tar.gz

# 目标服务器：解压部署
tar xzf platform_dist.tar.gz -C /opt/microcapsule
cd /opt/microcapsule/backend
python3 -m venv venv
source venv/bin/activate
pip install --no-index --find-links=./wheels -r requirements.txt
cp config.ini.example config.ini
# 编辑配置...
uvicorn app.main:app --host 0.0.0.0 --port 8080 --workers 2
```

### 3.4 CentOS 7 特别说明

CentOS 7 使用 glibc 2.17，部分较新的 manylinux wheels 不兼容。

```bash
# 使用预编译 Python 3.10
tar xzf python310_prebuilt.tar.gz -C /opt/python310
export PATH=/opt/python310/bin:$PATH
export LD_LIBRARY_PATH=/opt/python310/lib:$LD_LIBRARY_PATH

# 验证
python3 -c "import ssl, bcrypt, cryptography; print('OK')"

# 安装依赖
pip install --no-index --find-links=./wheels -r requirements.txt

# 启动
/opt/python310/bin/uvicorn app.main:app --host 0.0.0.0 --port 8080 --workers 2
```

---

## 四、数据库

### 4.1 数据库切换

平台支持三种数据库，通过 `config.ini` 中的 `connection` 字符串切换：

```ini
# SQLite（默认，无需额外配置）
connection = sqlite:///./data/platform.db

# MySQL
connection = mysql+pymysql://user:password@host:3306/microcapsule

# Oracle
connection = oracle+oracledb://user:password@host:1521/service_name
```

> 切换数据库后需安装对应的 Python 驱动程序，并将 `.whl` 放入 `wheels/` 目录以便离线安装。

### 4.2 数据表结构

| 表名 | 模型类 | 说明 |
|------|--------|------|
| `users` | `User` | 用户账号与角色 |
| `micro_apps` | `MicroApp` | 微应用注册表 |
| `app_logs` | `AppLog` | 微应用运行日志 |
| `app_upload_records` | `AppUploadRecord` | 上传历史记录 |
| `scheduled_tasks` | `ScheduledTask` | 定时任务 |
| `platform_upgrades` | `PlatformUpgrade` | 平台升级记录 |

### 4.3 自动迁移

**SQLite**（默认）：`init_db()` 自动调用 `Base.metadata.create_all()`，新列通过 `_auto_migrate_columns()` 自动补加。

**MySQL / Oracle**：使用 Alembic 进行版本迁移：

```bash
alembic upgrade head                          # 升级到最新版本
alembic revision --autogenerate -m "描述"      # 生成迁移脚本
```

---

## 五、API 参考

### 5.1 认证 API

| 方法 | 路径 | 说明 | 权限 |
|------|------|------|------|
| POST | `/api/auth/login` | 用户登录 | 开放 |
| POST | `/api/auth/register` | 用户注册（仅 user 角色） | 开放 |
| GET | `/api/auth/me` | 获取当前用户信息 | 登录 |
| POST | `/api/auth/change-password` | 修改密码 | 登录 |

**登录请求示例：**

```bash
curl -X POST http://localhost:8080/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username": "admin", "password": "admin123"}'
```

**登录响应：**

```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIs...",
  "token_type": "bearer",
  "user": { "id": 1, "username": "admin", "role": "admin" },
  "require_password_change": true
}
```

### 5.2 微应用管理 API

| 方法 | 路径 | 说明 | 权限 |
|------|------|------|------|
| GET | `/api/apps` | 当前用户可见应用列表 | 登录且已改密，按应用授权过滤 |
| GET | `/api/apps/resources` | 即时 CPU/RSS | 同上，仅可见应用 |
| GET | `/api/apps/{app_id}/detail` | 应用详情 | 应用管理权限 |
| POST | `/api/apps/{app_id}/launch` | 一次性访问凭据 | 应用访问权限且正在运行 |
| POST | `/api/apps/upload` | 上传 ZIP 包 | developer/admin；替换须所有者或 admin |
| POST | `/api/apps/{app_id}/start` | 启动 | 应用管理权限 |
| POST | `/api/apps/{app_id}/stop` | 停止 | 应用管理权限 |
| POST | `/api/apps/{app_id}/restart` | 重启 | 应用管理权限 |
| DELETE | `/api/apps/{app_id}` | 删除 | 开发者所有者或 admin |
| GET | `/api/apps/{app_id}/logs` | 运行日志 | 应用管理权限 |
| GET | `/api/apps/{app_id}/status` | 公开可用性/管理者运行详情 | 应用访问权限 |
| GET/PUT | `/api/apps/{app_id}/env` | 读取/更新环境变量 | 应用管理权限 |
| GET/PUT | `/api/apps/{app_id}/config` | 读取/更新运行配置 | 应用管理权限 |
| POST | `/api/apps/{app_id}/scan` | Python 静态代码扫描 | 应用管理权限 |
| GET | `/api/apps/upload/history` | 上传记录 | 登录；非 admin 仅自己的记录 |

### 5.3 系统管理 API（admin 专属）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/admin/users` | 用户列表 |
| POST | `/api/admin/users` | 创建用户 |
| GET | `/api/admin/users/{user_id}` | 用户详情 |
| GET/PUT | `/api/admin/users/{user_id}/app-permissions` | 查看/批量更新用户应用授权 |
| PUT | `/api/admin/users/{user_id}` | 修改用户 |
| DELETE | `/api/admin/users/{user_id}` | 删除用户 |
| POST | `/api/admin/users/{user_id}/reset-password` | 重置密码 |
| GET | `/api/admin/logs` | 平台日志 |
| GET | `/api/admin/stats` | 系统统计 |
| GET | `/api/admin/audit-logs` | 审计日志 |
| POST | `/api/admin/restart` | 重启服务 |
| POST | `/api/admin/upgrade/upload` | 上传升级包 |
| POST | `/api/admin/upgrade/backup` | 手动备份 |
| GET | `/api/admin/upgrade/list` | 升级包历史 |
| GET | `/api/admin/upgrade/rollback/versions` | 可回滚版本列表 |
| POST | `/api/admin/upgrade/rollback` | 回滚到快照 |

### 5.4 定时任务 API

| 方法 | 路径 | 说明 | 权限 |
|------|------|------|------|
| GET | `/api/tasks` | 任务列表 | developer+ |
| POST | `/api/tasks` | 创建任务 | developer+ |
| PUT | `/api/tasks/{task_id}` | 更新任务 | developer+ |
| DELETE | `/api/tasks/{task_id}` | 删除任务 | developer+ |
| POST | `/api/tasks/{task_id}/toggle` | 启用/禁用 | developer+ |

---

## 六、认证与授权

### 接口管理入口与授权

一级「接口管理」对管理员、开发者以及已有有效接口授权的账号显示。开发者和获授权账号仅能查看自己拥有或获授权的接口；管理员可在此新增或更新账号授权，设置数据范围和有效期。管理员在「系统管理 → 接口授权与审计」查看现有授权、撤销授权及最近接口审计。非管理员不能读取完整授权目录或修改授权。接口应用接入方式见 [接口管理说明](docs/managed-api-registration.md)。

「报表中心」只显示声明支持报表生成的微应用。生成请求异步执行，记录列表支持分页；完成文件默认保留七天，每天清理一次。管理员在「系统管理 → 报表权限」为账号配置应用报表权限。

### 6.1 JWT 令牌

- 算法：HS256
- 有效期：24 小时
- 存储：客户端 `localStorage`（`token` 键）
- 传递方式：`Authorization: Bearer <token>` 或 URL 参数 `?token=<token>` 或 Cookie

令牌验证链路：

```
请求 → bearer_scheme（提取 token）
     → jwt.decode（验证签名+有效期）
     → db.query(User)（用户是否存在）
     → require_password_changed（是否已改密码）
     → 路由处理器
```

### 应用级授权与即时资源（当前行为）

生产部署采用 systemd + 代码部署。本节的应用级授权约束与下方角色矩阵共同生效：可进入市场不代表可查看所有应用。自注册普通用户默认无授权，只看到空市场；已有显式授权保持不变。

管理员在「用户管理 → 应用权限」集中维护 `none / access / manage`。对应接口为 `GET/PUT /api/admin/users/{user_id}/app-permissions`，更新体例如：

```json
{"revision":"<GET 响应中的 64 位十六进制 revision>","permissions":[{"app_id":"demo","permission":"access"}]}
```

编辑器只提交已改动的应用。服务端在事务内校验目录版本，并在版本冲突时返回 409。编辑器会重新加载，由管理员核对后再次保存。每批最多 256 项，请求体上限为 64 KiB。无效目标、重复 ID 或锁定的固有权限会使整批失败。管理员和开发者所有者的固有管理权限不可在此降级。每次成功写入都会作废目标用户与应用尚未兑换的访问凭据。旧的应用授权写入接口也只允许平台管理员，所有者与委派管理账号不能转授权限。

| 有效应用权限 | 市场、可用性、资源、访问凭据 | 详情、日志、配置、启停/重启 | 上传/替换、删除 | 授权写入 |
| --- | --- | --- | --- | --- |
| none | 不可见/拒绝 | 拒绝 | 拒绝 | 拒绝 |
| access | 允许 | 拒绝 | 拒绝 | 拒绝 |
| manage（显式授权） | 允许 | 允许 | 拒绝 | 拒绝 |
| 开发者所有者 | 允许 | 允许 | 允许 | 拒绝 |
| admin | 全部允许 | 允许 | 允许 | 允许 |

市场卡片按权限显示访问或管理操作。access 响应不包含 PID、端口、运行后端、容器身份、故障详情、宿主路径或原始异常。管理员授权目录只投影应用标识、名称、所有者及权限，不返回运行配置。

`GET /api/apps/resources` 先按当前用户权限过滤数据库应用，再采样，响应为 `{"items":{"demo":{"state":"running","cpu_percent":null,"memory_mb":12.5,"sampled_at":"UTC 时间"}}}`。仪表盘约每 5 秒轮询，退出账号或离开仪表盘停止；一次只保留一个资源请求。代码部署的 Linux 采样验证 cgroup 归属及进程身份后聚合受管进程树；CPU 是相邻有效样本的差分，按宿主 CPU 总容量归一化，首样本显示 `CPU —`。RSS 求和可能重复计算共享页，不等同于 cgroup 总内存。

`stopped` 显示「未运行」。运行中无法可靠采样时返回 `unavailable`，与内存值无效时一样显示「获取失败」。Docker/OCI 资源目前不可用，Docker stats 需要后续受签名保护的 runtime-agent 实现，本次跳过；停止态仍可返回 `stopped`。采样不保存长期历史。macOS 的模拟 proc 测试不能代替 Linux 受管进程树实机验收。

### 6.2 RBAC 权限矩阵

角色入口定义在 `app/services/auth.py`，应用级检查在 `app/services/app_access.py`；操作还必须满足对应应用的授权：

| 权限 | user | developer | admin |
|------|------|-----------|-------|
| 浏览应用市场 | 仅显式授权应用 | 自有及显式授权应用 | 全部应用 |
| 查看日志 | 需显式 manage | 自有或显式 manage | ✓ |
| 上传应用 | ✗ | ✓ | ✓ |
| 启动/停止 | 需显式 manage | 自有或显式 manage | ✓ |
| 上传替换/删除 | ✗ | 仅自有 | ✓ |
| 系统管理 | ✗ | ✗ | ✓ |

### 6.3 密码安全

- 哈希算法：bcrypt（自动加盐）
- 最小长度：6 位
- 初次登录：强制修改密码
- 密码修改：旧令牌立即失效，需刷新令牌
- 管理员重置：生成 16 位随机密码，仅显示一次
- 无操作超时：15 分钟自动登出

---

## 七、平台升级机制

### 7.1 升级流程

```
管理员上传升级包（.tar.gz/.zip）
  → 自动备份即将覆盖的文件到 data/upgrades/backup_{version}_{timestamp}/
  → 解压覆盖项目文件（含路径穿越防护）
  → 创建完整项目快照（用于回滚）
  → 可选重启服务
```

### 7.2 快照与回滚

- 每次升级自动创建项目快照（`snapshot_{version}_{timestamp}.tar.gz`）
- 最多保留 9 个快照，旧快照自动清理
- 管理员可从任意快照恢复
- 支持手动备份（`POST /api/admin/upgrade/backup`）
- 回滚前会自动反向备份当前文件

### 7.3 升级注意事项

1. 备份数据库（SQLite 直接复制 `.db` 文件）
2. 保留 `config.ini`（内含 `secret_key` 和数据库配置）
3. 升级后需重启服务（`POST /api/admin/restart`）
4. 旧微应用自动继续运行，无需重新部署

---

## 八、日志系统

### 8.1 日志分类

| 日志类型 | 数据库表 | 文件恢复副本 | 内容 |
|----------|-----------|---------------|------|
| 平台日志 | `platform_logs`（`kind=platform`） | `platform.YYYY-MM-DD.log` | 平台运行状态 |
| 审计日志 | `platform_logs`（`kind=audit`） | `audit.YYYY-MM-DD.log` | 用户登录、应用操作审计 |
| 应用日志 | `app_logs` | `{app_id}.YYYY-MM-DD.log` | 微应用 stdout/stderr |

### 8.2 日志轮转

- 按天分文件：`{name}.YYYY-MM-DD.log`
- 保留期限：15 天
- 跨天自动切换：`DailyRotatingFileHandler` 每次 emit 时检测日期
- 管理页面从数据库读取平台与审计日志。升级前的文件日志可先复制到独立目录，再以服务账号运行 `python tools/import_platform_logs.py --directory <快照目录>` 导入；重复运行不会重复入库。
- 数据库暂时不可用时，文件日志保留恢复副本；恢复数据库后可从该副本导入。数据库历史记录按保留期分批清理。

### 8.3 审计日志

审计日志记录所有安全敏感操作，不可关闭：

```
[2026-07-14T15:30:00] AUDIT user=admin ip=192.168.1.100 action=login result=success role=admin
[2026-07-14T15:31:00] AUDIT user=admin ip=192.168.1.100 action=access_app app_id=my-app path=/ method=GET
```

---

## 九、安全

### 9.1 安全中间件

`SecurityMiddleware` 自动拦截以下探测路径（返回 404，不记录 INFO 日志）：

- `.php`、`.asp`、`.jsp` 等脚本后缀
- `wp-admin`、`wp-login`（WordPress 扫描）
- `.env`、`phpmyadmin`、`adminer` 等敏感路径
- `actuator/health`、`struts` 等框架探测
- 不在允许方法列表的 HTTP 方法（返回 405）

### 9.2 AST 静态扫描

上传微应用时自动执行 AST 扫描，风险分四级：

| 等级 | 检测项 | 行为 |
|------|--------|------|
| HIGH | `os.system`、`os.popen`、`eval`、`exec`、`rm -rf /`、`chmod 777`、块设备写入 | **阻断上传** |
| MEDIUM | `subprocess.*`、`compile`、`__import__` | 告警 |
| LOW | `shutil.rmtree`、`os.remove`、`os.unlink`、`os.rmdir` | 告警 |
| INFO | `import os`、`import subprocess`、`import shutil` | 提示 |

扫描器实现在 `app/services/scanner.py`，基于 Python AST 模块 + 正则模式匹配。

### 9.3 沙箱隔离

微应用运行在进程级隔离环境中：

- **独立 venv**：每个微应用有自己的 Python 虚拟环境
- **独立端口**：平台自动分配空闲端口（从 5000 起始）
- **OOM 保护**：通过 `max_memory_mb` 限制内存
- **PID 管理**：自动启停，SIGTERM → SIGKILL 两阶段终止
- **文件隔离**：微应用仅能访问自己的 `{app_id}` 目录
- **日志隔离**：各应用日志写入独立文件

---

## 十、二次开发

### 10.1 添加新的 API 路由

在 `app/api/` 目录下创建新的路由模块：

```python
# app/api/example.py
from fastapi import APIRouter, Depends
from app.services.auth import get_current_user
from app.models.user import User

router = APIRouter(prefix="/api/example", tags=["示例"])

@router.get("/hello")
def hello(user: User = Depends(get_current_user)):
    return {"message": f"Hello, {user.username}!"}
```

在 `app/main.py` 中注册：

```python
from app.api.example import router as example_router
app.include_router(example_router)
```

### 10.2 添加新的数据模型

在 `app/models/` 目录下创建新的模型：

```python
# app/models/example.py
from sqlalchemy import String, Integer, DateTime
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base, utcnow

class ExampleModel(Base):
    __tablename__ = "examples"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
```

然后在 `app/database.py` 的 `init_db()` 中确保模型被导入（已有 `import app.models.user` 等模式），`create_all()` 会自动建表。

### 10.3 添加新的业务服务

在 `app/services/` 目录下创建服务模块，遵循现有的模式：

```python
# app/services/example_service.py
import logging
logger = logging.getLogger("microcapsule.example")

class ExampleService:
    def __init__(self, db_session):
        self.db = db_session

    def do_something(self):
        pass
```

### 10.4 修改前端

前端 SPA 位于 `static/js/app.js`，使用原生 JavaScript，无外部依赖。主要架构：

- **状态管理**：全局 `state` 对象（token、user、currentPage）
- **API 客户端**：`api(method, path, data)` 通用 JSON 请求函数；`apiUpload(path, file, onProgress)` 文件上传函数
- **页面切换**：`navigate(page, params)` 路由函数
- **页面渲染**：按需加载的 `loadXxx()` 函数
- **Token 传递**：`Authorization: Bearer` 头
- **导航控制**：`updateNav()` 按角色显示/隐藏菜单项
- **安全登出**：15 分钟无操作自动跳转登录页

### 10.5 反向代理机制

平台通过 `/app/{app_id}/{path}` 前缀将请求反向代理到微应用内部端口。代理实现在 `app/main.py` 的 `proxy_micro_app()` 函数中：

```python
@app.api_route("/app/{app_id}/{path:path}", methods=["GET","POST","PUT","DELETE","PATCH","HEAD","OPTIONS"])
async def proxy_micro_app(app_id: str, path: str, request: Request):
```

**URL 重写规则：**

1. HTML 属性中 `href="/xxx"` → `href="/app/{app_id}/xxx"`
2. HTML 属性中 `src="/xxx"` → `src="/app/{app_id}/xxx"`
3. HTML 属性中 `action="/xxx"` → `action="/app/{app_id}/xxx"`
4. 注入 `<base href="/app/{app_id}/">` 标签

**catch_all 路由：**

仅对 `api/` 和 `static/` 开头的路径做基于 Referer 的反向代理，其余路径返回 SPA 入口页面。

### 10.6 URL 兼容性要求

> ⚠️ **关键限制**：代理的 URL 重写仅覆盖 HTML 标签属性（`href`、`src`、`action`），**不覆盖 `<script>` 块内的 JavaScript 字符串**。`<base>` 标签对以 `/` 开头的绝对路径也不生效。

**微应用前端应遵循以下规则：**

| URL 写法 | 直连时 | 通过代理时 | 结论 |
|----------|--------|-----------|------|
| `/police/upload` | ✓ | ✗ 绕过代理 | **不要使用** |
| `police/upload` | ✓ | ✓ `<base>` 正确解析 | **推荐使用** |
| `/app/{id}/police/upload` | ✗ 不存在 | ✓ | 仅代理场景可用 |

---

## 十一、常见问题

| 问题 | 原因 | 解决 |
|------|------|------|
| `Address already in use` | 端口被占用 | `lsof -i :8080` 查占用进程，修改 `config.ini` 端口 |
| 微应用访问不到 | 未运行或端口错误 | 检查 `GET /api/apps/{app_id}/status` |
| `libcrypto.so` 找不到 | OpenSSL 路径未设置 | `export LD_LIBRARY_PATH=/opt/python310/lib:$LD_LIBRARY_PATH` |
| JWT 令牌失效 | 密码已修改或密钥变更 | 重新登录获取新令牌 |
| 上传 ZIP 被拒绝 | 静态扫描发现 HIGH 风险 | 修改代码消除高危调用 |
| 微应用上传文件报 JSON 错误 | JS 中使用了绝对路径 URL | 改为相对路径（去掉前导 `/`）|
| 忘记管理员密码 | — | 运行 `app/database.py` 中的重置脚本 |
| `libffi.so` 报错 | CentOS 7 缺少 libffi | `yum install -y libffi-devel` |
| 升级包上传后未生效 | 项目目录不可写 | `sudo chown -R $(whoami) <project_root>` |

---

## 十二、代码风格与贡献指南

### 12.1 Python

- 遵循 PEP 8
- 类型注解：使用 SQLAlchemy 2.0 `Mapped` 和 `mapped_column` 风格
- 日志：使用 `logging.getLogger(__name__)`，统一前缀 `microcapsule.*`
- 异常：自定义异常继承自 `SandboxError` 等基类

### 12.2 JavaScript

- 无外部依赖，使用原生 ES5/ES6
- DOM 引用缓存到 `DOM` 对象
- API 调用统一走 `api()` / `apiUpload()` 函数
- 事件委托使用 `data-action` 属性模式

### 12.3 数据库迁移

- 新增模型：在 `app/models/` 创建，在 `database.py` 的 `init_db()` 中确保 import
- 新增字段：SQLite 使用自动 migration（`_auto_migrate_columns`），MySQL/Oracle 使用 Alembic

---

## 十三、版本历史

| 版本 | 日期 | 变更 |
|------|------|------|
| 1.1.0 | — | 新增升级管理、审计日志、自动迁移列、平台升级包管理 |
| 1.0.0 | — | 初始版本：核心微应用托管功能 |

---

*文档生成日期：2026-07-29*
*微舱（MicroCapsule）— 面向企业内网隔离环境的微应用自动化托管与调度平台*

## 十四、登录会话安全与恢复

平台采用数据库持久化的独立设备会话。用户可以查看当前设备、退出其他设备或撤销单个非当前会话；管理员可以在用户管理页查看并强制退出指定用户的会话。用户修改密码时，平台在同一事务中撤销全部旧会话并创建唯一的新当前会话；管理员重置或修改他人密码时撤销该用户全部会话，不自动创建替代会话。

默认安全值如下：账号失败 5 次锁定 15 分钟；同一 IP 每 60 秒最多 10 次登录；会话绝对期限 12 小时；空闲期限 30 分钟；活动写入间隔 60 秒。管理页的“登录与会话安全”控制台通过 `GET/PUT /api/admin/security-policy` 管理账号、IP、会话和记录保留共九项策略。服务端拒绝未知字段、越界值及不满足“活动间隔 < 空闲期限 < 绝对期限”的组合。

策略持久化到 `config.ini` 的 `[security]`。写入采用同目录临时文件和原子替换；失败时磁盘与运行时设置都回滚。配置损坏或越界会拒绝启动，这是安全失败关闭行为。运维恢复时应先备份配置，修正数值和文件权限，再重启 `microcapsule.service`，登录管理页核对策略。账号误锁可等待锁定期结束；紧急处置应由管理员强制退出相关会话，必要时重置密码，并检查不包含密码或令牌的审计日志。维护线程按保留期和批次删除历史会话及限流记录，不删除仍有效会话。
