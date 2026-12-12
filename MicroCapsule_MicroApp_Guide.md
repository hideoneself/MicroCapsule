# 微舱（MicroCapsule）微应用开发指南

> 版本：1.1.0 | 目标读者：微应用开发者

---

## 一、概述

微舱平台的微应用是通过 ZIP 包上传、在进程级沙箱中独立运行的 Web 应用。平台通过反向代理将用户请求转发到微应用的内部端口，实现对用户透明的统一访问入口。

### 核心概念

- **沙箱隔离**：每个微应用运行在独立的 Python 虚拟环境和子进程中
- **反向代理**：平台通过 `/app/{app_id}/` 前缀代理微应用的 Web 页面
- **自动端口分配**：平台自动为每个微应用分配空闲端口（从 5000 起始）
- **生命周期管理**：平台负责微应用的启动、停止、重启和监控

### 架构交互

```
用户访问: http://host:8080/app/{app_id}/
               │
               ▼
     MicroCapsule 反向代理
               │
               ▼ 转发到
     微应用内部端口 :5000+
               │
               ▼
  Flask/FastAPI 等 Web 框架
               │
               ▼
      业务逻辑 → 数据库
```

---

## 二、微应用结构

### 2.1 ZIP 包目录结构

```
my-app.zip
├── main.py               # [必需] 入口文件，必须包含 run() 函数
├── config.json           # [必需] 应用元数据与资源配置
├── requirements.txt      # [可选] Python 依赖清单
├── packages/             # [可选] 离线 .whl 依赖池
├── templates/            # [可选] Jinja2/Flask 模板
├── static/               # [可选] 静态资源
└── ...                   # 其他业务模块
```

### 2.2 必需文件

| 文件 | 必须 | 说明 |
|------|------|------|
| `main.py` | 是 | 包含 `run()` 入口函数，平台沙箱通过调用此函数启动微应用 |
| `config.json` | 是 | 应用元数据，用于注册和资源分配 |

---

## 三、config.json 规范

### 3.1 基本格式

```json
{
  "app_id": "my-app",
  "name": "我的应用",
  "version": "1.0.0",
  "description": "应用功能描述",
  "max_memory_mb": 2048,
  "author": "开发者名称"
}
```

### 3.2 字段说明

| 字段 | 类型 | 必需 | 默认值 | 说明 |
|------|------|------|--------|------|
| `app_id` | string | 是 | — | 唯一标识符，只能包含字母、数字和连字符 |
| `name` | string | 是 | — | 应用显示名称 |
| `version` | string | 否 | `1.0.0` | 语义化版本号 |
| `description` | string | 否 | `""` | 应用功能描述 |
| `report_enabled` | bool | 否 | `false` | 声明常驻应用支持报表中心生成 Excel；应用需提供受平台令牌保护的 `/report.xlsx` 接口 |
| `max_memory_mb` | int | 否 | 2048 | 内存限制（MB） |
| `author` | string | 否 | `""` | 开发者/团队名称 |

> **注意**：`app_id` 一旦注册不可修改，如需覆盖旧版本请使用相同的 `app_id`。

---

## 四、main.py 入口规范

### 4.1 基本结构

```python
"""
my-app - 微应用入口
"""
import os
import logging

logger = logging.getLogger(__name__)


def run():
    """平台沙箱调用的入口函数"""
    # 从环境变量获取端口和主机地址（平台自动注入）
    port = int(os.environ.get("APP_PORT", 5000))
    host = os.environ.get("APP_HOST", "0.0.0.0")

    # 初始化业务模块
    # ...

    # 启动 Web 服务
    from flask import Flask
    app = Flask(__name__)
    # 注册路由...
    app.run(host=host, port=port)
```

### 4.2 `run()` 函数规范

| 要求 | 说明 |
|------|------|
| 函数名 | 必须命名为 `run` |
| 参数 | 无参数（所有运行时信息通过环境变量传递） |
| 行为 | 阻塞式运行（函数返回后微应用进程即退出） |
| 导入策略 | 推荐延迟导入（在函数内部 import），以加速平台校验 |

### 4.3 Web 框架选择

微应用可以使用任何 Python Web 框架，最常见的选项：

| 框架 | 推荐用途 | 最小示例 |
|------|----------|---------|
| Flask | 通用 Web 应用 | `Flask(__name__).run(port=port)` |
| FastAPI | 高性能 API | `uvicorn.run(app, port=port)` |
| Streamlit | 数据应用 | `streamlit.run(app, port=port)` |

> **注意**：使用 FastAPI 时需确保 `uvicorn` 在 `requirements.txt` 中。

### 4.4 完整示例

```python
# main.py
import os
import logging
from pathlib import Path

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def create_app():
    """应用工厂"""
    from flask import Flask, render_template, jsonify, request

    app = Flask(__name__)
    base_dir = Path(__file__).parent.resolve()
    app.config['UPLOAD_FOLDER'] = str(base_dir / 'uploads')

    @app.route('/')
    def index():
        return render_template('index.html')

    @app.route('/api/health')
    def health():
        return jsonify({'status': 'ok'})

    @app.route('/api/echo', methods=['POST'])
    def echo():
        data = request.get_json()
        return jsonify({'received': data})

    return app


def run():
    port = int(os.environ.get("APP_PORT", 5000))
    host = os.environ.get("APP_HOST", "0.0.0.0")
    app = create_app()
    logger.info(f"启动应用，端口: {port}")
    app.run(host=host, port=port, debug=False, threaded=True)


if __name__ == "__main__":
    run()
```

---

## 五、ZIP 打包要求

### 5.1 打包命令

```bash
# Linux/macOS
cd my-app/
zip -r ../my-app.zip .

# 确保 main.py 和 config.json 在 ZIP 包根目录
unzip -l my-app.zip
# my-app.zip/
#   main.py
#   config.json
#   requirements.txt
#   templates/...
#   static/...
```

### 5.2 校验规则

平台上传时会自动校验：

1. **必须包含** `main.py`（含 `run()` 函数）
2. **必须包含** `config.json`（合法 JSON 格式）
3. **路径安全校验**：自动处理 Windows/Unix 路径分隔符混用
4. **路径穿越防护**：过滤 `..` 和绝对路径条目
5. **AST 静态扫描**：检测高风险代码（见第八章）
6. **`requirements.txt` 处理**：如存在则自动安装依赖

### 5.3 依赖管理

**在线环境：**

```txt
# requirements.txt
flask>=2.3.0
pandas>=2.0.0
openpyxl>=3.1.0
requests>=2.31.0
```

**离线环境：**

将 `.whl` 文件放入 `packages/` 目录，平台会自动使用 `--no-index --find-links=./packages` 安装。

```bash
# 下载依赖包
pip download -r requirements.txt -d packages/
```

---

## 六、反向代理与 URL 处理

### 6.1 代理机制

当用户通过平台访问微应用时：

```
https://host:8080/app/{app_id}/police/upload
       │                    └── path 部分
       ▼
MicroCapsule 反向代理
       │
       ▼ 转发到
http://127.0.0.1:{port}/police/upload
       │
       ▼
Flask 路由处理 @police_bp.route('/upload')
```

### 6.2 URL 重写规则

平台对微应用的 HTML 响应自动执行以下重写：

| HTML 属性 | 改写前 | 改写后 |
|-----------|--------|--------|
| `<a href="/about">` | `/about` | `/app/{app_id}/about` |
| `<link href="/style.css">` | `/style.css` | `/app/{app_id}/style.css` |
| `<script src="/app.js">` | `/app.js` | `/app/{app_id}/app.js` |
| `<form action="/submit">` | `/submit` | `/app/{app_id}/submit` |
| `<base>` | 注入 | `<base href="/app/{app_id}/">` |

### 6.3 ⚠️ 关键：JavaScript 中的 URL

**重要限制**：代理只重写 HTML 标签属性中的 URL，**不覆盖 `<script>` 标签内 JavaScript 代码中的 URL 字符串**。

| JavaScript 写法 | 通过代理时 | 结果 |
|----------------|-----------|------|
| `fetch('/api/data')` | 请求发到平台根 `/api/data`，绕过代理 | **错误** |
| `fetch('api/data')` | `<base>` 标签解析为 `/app/{id}/api/data` | **正确** |
| `fetch('./api/data')` | `<base>` 标签解析为 `/app/{id}/api/data` | **正确** |

### 6.4 最佳实践：URL 编写规则

| 场景 | 推荐写法 | 不推荐写法 |
|------|---------|-----------|
| API 请求 | `fetch('api/endpoint')` | `fetch('/api/endpoint')` |
| 资源引用 | `<script src="static/app.js">` | `<script src="/static/app.js">` |
| 页面跳转 | `window.location.href = 'other-page'` | `window.location.href = '/other-page'` |
| 表单提交 | `<form action="submit">` | `<form action="/submit">` |
| 超链接 | `<a href="page">` | `<a href="/page">` |

**核心原则**：避免在 URL 前加 `/`，统一使用相对路径（无前导斜杠）。

### 6.5 动态 JavaScript URL 示例

```javascript
// ❌ 错误：绝对路径绕过代理
fetch('/police/upload', { method: 'POST', body: formData })

// ✅ 正确：相对路径，<base> 标签会正确解析
fetch('police/upload', { method: 'POST', body: formData })

// ✅ 正确：拼接基础路径
var base = document.querySelector('base')?.getAttribute('href') || '';
fetch(base + 'police/upload', ...)
```

### 6.6 平台 catch_all 路由

对于通过 Referer 头可识别来源但未被代理前缀捕获的请求，平台 catch_all 路由提供有限的后备支持：

```python
@app.api_route("/{full_path:path}", ...)
async def catch_all(full_path: str, request: Request):
    # 仅对 api/ 和 static/ 路径做 Referer 代理转发
    if full_path.startswith("api/") or full_path.startswith("static/"):
        referer → 提取 app_id → proxy_micro_app
    # 其余路径返回 SPA 入口页面
```

> 此机制仅为兜底方案，不应依赖。微应用应始终使用相对路径。

---

## 七、运行时环境

### 7.1 环境变量

平台在启动微应用进程时注入以下环境变量：

| 变量名 | 说明 | 默认值 |
|--------|------|--------|
| `APP_PORT` | 平台分配的访问端口 | 5000 |
| `APP_HOST` | 监听地址 | 0.0.0.0 |
| `PATH` | 系统 PATH | 继承平台进程 |

### 7.2 运行时配置文件

平台在启动前向微应用目录写入以下文件：

**`runtime_config.json`**：来自平台 UI 的运行时配置（API Key、数据库连接等）：

```json
{
  "api_key": "sk-xxx",
  "db": {
    "host": "localhost",
    "port": 3306
  }
}
```

**`.env`**：环境变量文件，内容来自平台 UI 的运行时环境变量字段。

微应用可在 `run()` 中读取这些文件：

```python
import json
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()

def run():
    # 读取运行时配置
    runtime_cfg = BASE_DIR / "runtime_config.json"
    if runtime_cfg.exists():
        config = json.loads(runtime_cfg.read_text())
        api_key = config.get("api_key", "")
```

### 7.3 日志

微应用的 `stdout` 和 `stderr` 会被平台自动捕获并写入：

- **文件日志**：`logs/{app_id}.YYYY-MM-DD.log`（实时写入）
- **数据库日志**：`app_logs` 表（每 1 秒批量刷写一次）

```python
# 微应用中使用 print 或 logging，平台会自动捕获
print("这条日志会被平台记录")
logging.info("这条日志也会被平台记录")
```

---

## 八、静态代码扫描

### 8.1 扫描规则

上传 ZIP 包时，平台自动执行 AST 静态安全扫描：

| 等级 | 检测项 | 行为 |
|------|--------|------|
| HIGH | `os.system`、`os.popen`、`eval`、`exec` | **阻断上传** |
| HIGH | `rm -rf /`、`chmod 777`、块设备写入 | **阻断上传** |
| MEDIUM | `subprocess.call/Popen/run`、`compile`、`__import__` | 告警 |
| LOW | `shutil.rmtree`、`os.remove/unlink/rmdir`、`shutil.move` | 告警 |
| INFO | `import os`、`import subprocess`、`import shutil` | 提示 |

### 8.2 规避风险

如果需要使用被扫描的功能，建议：

1. **文件操作**：在配置文件中预定义路径，避免硬编码危险操作
2. **子进程**：尽量使用标准库替代方案
3. **动态执行**：避免使用 `eval`/`exec`，改用安全的解析器

### 8.3 手动扫描

可通过 API 对已部署的应用执行扫描：

```bash
curl -X POST http://localhost:8080/api/apps/{app_id}/scan \
  -H "Authorization: Bearer <token>"
```

---

## 九、最佳实践

### 9.1 项目结构建议

```
my-app/
├── main.py              # 入口（包含 run() 函数和应用工厂）
├── config.json          # 应用元数据
├── requirements.txt     # 依赖清单
├── blueprints/          # Flask 蓝图模块
│   ├── __init__.py
│   └── views.py
├── templates/           # HTML 模板
├── static/              # 静态资源
│   ├── css/
│   ├── js/
│   └── images/
├── utils/               # 工具函数
│   ├── __init__.py
│   └── helpers.py
└── packages/            # 离线依赖包
```

### 9.2 开发流程

```
1. 本地开发测试 → 2. 打包 ZIP → 3. 上传到平台 → 4. 启动测试 → 5. 迭代
```

本地开发时直接运行 `main.py`，通过平台时使用 `run()` 函数：

```bash
# 本地开发
python main.py

# 通过平台部署
# 上传 my-app.zip → 平台自动调用 run()
```

### 9.3 路由设计建议

为所有路由添加统一前缀（Flask Blueprint 的 `url_prefix`），避免路由冲突：

```python
# 推荐：使用 Blueprint 组织路由
bp = Blueprint('myapp', __name__, url_prefix='/myapp')

@bp.route('/')
def index(): ...

@bp.route('/upload', methods=['POST'])
def upload(): ...
```

### 9.4 前端 JavaScript 注意事项

```javascript
// ✅ 使用相对路径
fetch('api/upload', { method: 'POST', body: formData })
fetch('api/status/' + taskId)

// ✅ 或从 <base> 标签获取前缀
var base = document.querySelector('base')?.getAttribute('href') || '';
fetch(base + 'api/upload', ...)

// ✅ 动态生成的链接也使用相对路径
downloadLink.href = 'download/' + filename;

// ❌ 不要使用绝对路径
// fetch('/api/upload', ...)
```

### 9.5 文件上传处理

```python
# 确保 UPLOAD_FOLDER 存在
import os
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
UPLOAD_DIR = BASE_DIR / 'uploads'
os.makedirs(UPLOAD_DIR, exist_ok=True)
```

前端：

```javascript
var formData = new FormData();
formData.append('file', file);
fetch('upload', { method: 'POST', body: formData })  // 相对路径！
    .then(r => r.json())
    .then(data => { ... })
    .catch(err => { alert('上传失败: ' + err.message); });
```

### 9.6 错误处理

```javascript
fetch('api/data')
    .then(function(r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
    })
    .then(function(data) {
        // 处理数据
    })
    .catch(function(err) {
        console.error('请求失败:', err);
        // 显示用户友好的错误信息
    });
```

### 9.7 跨微应用兼容

一个设计良好的微应用应同时支持两种运行模式：

| 运行模式 | 访问地址 | URL 基准 |
|----------|---------|---------|
| 本地开发 | `http://localhost:5000/` | 页面路径 |
| 平台部署 | `http://host:8080/app/{app_id}/` | `<base>` 标签 |

两种模式下均使用相对路径（无前导 `/`）即可兼容。

---

## 十、示例：警情查询分析工具

### 10.1 应用概述

`police-query-tool` 是一个示例微应用，提供 Excel 电话批量查询警情记录的功能。

**ZIP 包结构：**

```
police-query-tool.zip
├── main.py                 # 入口 (run() 函数)
├── config.json             # 元数据
├── app.py                  # Flask 应用工厂
├── blueprints/
│   ├── police.py           # 警情查询蓝图（url_prefix='/police'）
│   └── chat.py             # LLM 聊天蓝图
├── templates/
│   ├── police/index.html
│   └── chat/index.html
├── static/
│   └── js/script.js
└── analyzer.py             # 业务逻辑
```

**config.json：**

```json
{
  "app_id": "police-query-tool",
  "name": "警情查询分析工具",
  "version": "1.0.0",
  "description": "Excel电话批量查询警情记录",
  "max_memory_mb": 1024
}
```

**main.py：**

```python
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.resolve()))
from os import environ
from app import app

def run():
    port = int(environ.get("APP_PORT", 5000))
    host = environ.get("APP_HOST", "0.0.0.0")
    app.run(host=host, port=port, debug=False, threaded=True)
```

### 10.2 常见问题排查

| 现象 | 原因 | 修复 |
|------|------|------|
| 上传文件提示 `Unexpected token '<'` | JS 中使用绝对路径 URL（如 `/police/upload`） | 改为相对路径 `police/upload` |
| 页面样式丢失 | CSS 引用用了绝对路径 | 使用相对路径或确认 `<base>` 标签工作正常 |
| 图片不显示 | 图片 URL 为绝对路径 | 改为相对路径 |
| API 请求返回 404 | 请求路径未通过代理 | 检查是否为相对路径 |

---

## 十一、调试与排错

### 11.1 查看微应用日志

```bash
# 通过 API 查看
curl http://localhost:8080/api/apps/{app_id}/logs \
  -H "Authorization: Bearer <token>"

# 直接查看日志文件
tail -f logs/{app_id}.*.log
```

### 11.2 检查应用状态

```bash
curl http://localhost:8080/api/apps/{app_id}/status \
  -H "Authorization: Bearer <token>"
# 返回: {"app_id": "my-app", "status": "running", "pid": 12345}
```

### 11.3 验证代理 URL 解析

在浏览器控制台中执行：

```javascript
// 检查 <base> 标签
document.querySelector('base')?.getAttribute('href')

// 验证相对 URL 解析
new URL('api/upload', document.baseURI).href
// 预期: http://host:8080/app/{app_id}/api/upload
```

### 11.4 常见上传错误

| 错误 | 原因 | 解决 |
|------|------|------|
| "缺少必需的 main.py" | ZIP 中无 main.py | 确保 main.py 在 ZIP 根目录 |
| "缺少必需的 config.json" | ZIP 中无 config.json | 确保 config.json 在 ZIP 根目录 |
| "静态扫描发现高危风险" | 代码包含高危调用 | 修改代码后重新打包 |
| "仅支持 .zip 格式" | 文件不是 ZIP | 使用 ZIP 格式打包 |

---

## 十二、附录

### 12.1 最小微应用模板

创建一个最简单的微应用：

**`main.py`：**
```python
import os
from flask import Flask, jsonify

app = Flask(__name__)

@app.route('/')
def index():
    return jsonify({"message": "Hello from MicroCapsule!"})

def run():
    port = int(os.environ.get("APP_PORT", 5000))
    app.run(host="0.0.0.0", port=port)
```

**`config.json`：**
```json
{
  "app_id": "hello-world",
  "name": "Hello World",
  "version": "1.0.0",
  "description": "最小微应用示例"
}
```

**打包：**
```bash
zip hello-world.zip main.py config.json
```

### 12.2 推荐的 requirements.txt

```txt
# Web 框架
flask>=2.3.0,<3.0

# 数据处理
pandas>=2.0.0
openpyxl>=3.1.0  # Excel 读写

# 网络请求
requests>=2.31.0

# 数据库
sqlalchemy>=2.0.0
```

### 12.3 环境变量速查

| 变量 | 在代码中获取 | 示例值 |
|------|------------|--------|
| `APP_PORT` | `os.environ.get("APP_PORT", 5000)` | `5001` |
| `APP_HOST` | `os.environ.get("APP_HOST", "0.0.0.0")` | `0.0.0.0` |

---

*文档生成日期：2026-07-29*
*微舱（MicroCapsule）— 面向企业内网隔离环境的微应用自动化托管与调度平台*
