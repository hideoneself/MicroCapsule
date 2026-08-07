"""
微舱（MicroCapsule）FastAPI 应用入口

启动命令：
    uvicorn app.main:app --host 0.0.0.0 --port 8080
"""
import logging
import os
import sys
import asyncio
import urllib.parse
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, Response, JSONResponse
from contextlib import asynccontextmanager
from app.log_utils import DailyRotatingFileHandler
from app.log_utils import get_audit_logger

from app.config import settings
from app.database import init_db, engine, Base
from app.api.auth import router as auth_router
from app.api.apps import router as apps_router
from app.api.admin import router as admin_router
from app.api.tasks import router as tasks_router
from app.middleware.error_handler import ErrorHandlerMiddleware, RequestLogMiddleware, SecurityMiddleware


# ---- 日志配置 ----

def _setup_logging():
    """配置日志：每日文件，保留30天"""
    handler = DailyRotatingFileHandler(
        log_dir=settings.logs_dir,
        basename="platform",
        backup_days=settings.log_backup_days,
        max_bytes=settings.log_max_bytes,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter(
        "[%(asctime)s] %(levelname)s %(name)s: %(message)s"
    ))
    logging.basicConfig(
        level=logging.INFO,
        handlers=[
            logging.StreamHandler(sys.stdout),
            handler,
        ],
    )

_setup_logging()
logger = logging.getLogger("microcapsule")
audit_logger = logging.getLogger("microcapsule.audit")


# ---- 旧日志清理 ----

def _cleanup_old_logs():
    """清理超过保留天数的日志文件（格式: {name}.YYYY-MM-DD[.N].log）"""
    import time
    cutoff = time.time() - settings.log_backup_days * 86400
    cleaned = 0
    for fname in os.listdir(settings.logs_dir):
        fpath = os.path.join(settings.logs_dir, fname)
        if not os.path.isfile(fpath):
            continue
        if fname.endswith(".log"):
            try:
                mtime = os.path.getmtime(fpath)
                if mtime < cutoff:
                    os.remove(fpath)
                    cleaned += 1
            except OSError:
                pass
    if cleaned:
        logger.info(f"日志清理完成: 已删除 {cleaned} 个过期日志文件")


# ---- 生命周期 ----

@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用启动/关闭生命周期"""
    logger.info("=== 微舱（MicroCapsule）平台启动中 ===")
    logger.info(f"数据库连接: {settings.database_connection}")
    logger.info(f"应用目录: {settings.apps_dir}")
    logger.info(f"上传目录: {settings.uploads_dir}")
    logger.info(f"日志目录: {settings.logs_dir}")

    get_audit_logger(
        settings.logs_dir,
        max_bytes=settings.log_max_bytes,
        backup_days=settings.log_backup_days,
    )
    logger.info(f"审计日志目录: {settings.logs_dir} (audit.*.log)")

    init_db()
    logger.info("数据库初始化完成")

    _cleanup_old_logs()
    _ensure_initial_admin()
    _start_all_apps()

    from app.services.scheduler import start_scheduler
    start_scheduler()

    yield

    logger.info("=== 微舱平台已关闭 ===")
    from app.services.scheduler import stop_scheduler
    stop_scheduler()
    _stop_all_apps()


def _stop_all_apps():
    """平台退出/重启时停止所有正在运行的微应用，避免孤儿进程占用端口"""
    from sqlalchemy.orm import sessionmaker
    from app.models.app import MicroApp
    from app.services.sandbox import MicroAppSandbox
    import threading

    Session = sessionmaker(bind=engine)
    db = Session()
    try:
        app_ids = [
            a.app_id
            for a in db.query(MicroApp).filter(MicroApp.status == "running").all()
        ]
    finally:
        db.close()

    if not app_ids:
        return

    logger.info(f"平台退出：停止 {len(app_ids)} 个微应用...")

    def _stop_one(app_id: str):
        session = Session()
        try:
            app = (
                session.query(MicroApp)
                .filter(MicroApp.app_id == app_id)
                .first()
            )
            if app and app.status == "running":
                MicroAppSandbox(app, session).stop()
                logger.info(f"微应用 {app_id} 已停止")
        except Exception as e:
            logger.error(f"停止微应用 {app_id} 失败: {e}")
        finally:
            session.close()

    threads = [
        threading.Thread(target=_stop_one, args=(app_id,), daemon=True)
        for app_id in app_ids
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    # join 超时后 daemon 线程随进程退出，仅记录警告
    logger.info("微应用停止流程结束")


def _ensure_initial_admin():
    """确保至少有一个管理员用户"""
    from sqlalchemy.orm import sessionmaker
    from app.models.user import User

    Session = sessionmaker(bind=engine)
    db = Session()
    try:
        admin = db.query(User).filter(User.username == "admin").first()
        if not admin:
            admin = User(
                username="admin",
                role="admin",
                display_name="系统管理员",
                password_changed=False,
            )
            admin.set_password("admin123")
            db.add(admin)
            db.commit()
            logger.warning("已创建默认管理员: admin / admin123 ⚠️ 请登录后立即修改密码！")
        else:
            logger.info("管理员用户已存在")
    finally:
        db.close()


def _start_all_apps():
    """并发启动所有已注册的微应用"""
    from sqlalchemy.orm import sessionmaker
    from app.models.app import MicroApp
    from app.services.sandbox import run_app_in_sandbox, SandboxError
    import threading

    Session = sessionmaker(bind=engine)

    app_list = []
    db = Session()
    try:
        apps = db.query(MicroApp).all()
        if not apps:
            logger.info("没有已注册的微应用，跳过自动启动")
            return

        was_running = []
        stale_count = 0
        for app in apps:
            if app.status == "running":
                was_running.append(app.app_id)
                app.status = "stopped"
                app.pid = -1
                stale_count += 1
        if stale_count > 0:
            db.commit()
            logger.info(f"已重置 {stale_count} 个旧运行状态的应用")

        app_list = [(app.app_id, app.version) for app in apps if app.app_id in was_running]
    finally:
        db.close()

    if not app_list:
        return

    logger.info(f"开始并发启动 {len(app_list)} 个微应用...")

    results = []
    results_lock = threading.Lock()

    def _start_one(app_data):
        app_id, app_version = app_data
        thread_name = threading.current_thread().name
        session = Session()
        try:
            app = session.query(MicroApp).filter(MicroApp.app_id == app_id).first()
            if not app:
                logger.warning(f"  [{thread_name}] 应用 {app_id} 不存在，跳过")
                return
            logger.info(f"  [{thread_name}] 启动 {app_id} v{app_version}...")
            pid = run_app_in_sandbox(app, session)
            logger.info(f"  [{thread_name}] 成功 {app_id} PID={pid} 端口={app.port}")
            with results_lock:
                results.append((app_id, True, ""))
        except SandboxError as e:
            logger.error(f"  [{thread_name}] 失败 {app_id}: {e}")
            try:
                app = session.query(MicroApp).filter(MicroApp.app_id == app_id).first()
                if app:
                    app.status = "error"
                    session.commit()
            except Exception:
                pass
            with results_lock:
                results.append((app_id, False, str(e)))
        except Exception as e:
            logger.error(f"  [{thread_name}] 异常 {app_id}: {e}")
            try:
                app = session.query(MicroApp).filter(MicroApp.app_id == app_id).first()
                if app:
                    app.status = "error"
                    session.commit()
            except Exception:
                pass
            with results_lock:
                results.append((app_id, False, str(e)))
        finally:
            session.close()

    threads = []
    for app_id, app_version in app_list:
        t = threading.Thread(
            target=_start_one,
            args=((app_id, app_version),),
            name=f"app-{app_id}",
            daemon=True,
        )
        threads.append(t)
        t.start()

    for t in threads:
        t.join(timeout=120)

    success = sum(1 for r in results if r[1])
    failed = len(results) - success
    if results:
        logger.info(f"微应用启动完成: {success} 成功, {failed} 失败")
    else:
        logger.info("微应用启动完成")


# ---- 应用实例 ----

app = FastAPI(
    title="微舱（MicroCapsule）离线微应用托管平台",
    description="面向企业内网隔离环境的微应用自动化托管与调度平台",
    version="1.1.0",
    lifespan=lifespan,
)


# ---- 中间件 ----
# add_middleware 是后添加者在外层；Security 最后添加使其最外层，
# 被拦截的扫描路径不会进入 RequestLog（与"不记录 INFO 日志"的注释一致）。
app.add_middleware(RequestLogMiddleware)
app.add_middleware(ErrorHandlerMiddleware)
app.add_middleware(SecurityMiddleware)


# ---- API 路由 ----

app.include_router(auth_router)
app.include_router(apps_router)
app.include_router(admin_router)
app.include_router(tasks_router)


# ---- 静态文件 ----

static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")


# ---- 前端 SPA 入口 ----

templates_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates")
index_html = os.path.join(templates_dir, "index.html")


@app.get("/")
async def serve_frontend():
    if os.path.exists(index_html):
        return FileResponse(index_html, media_type="text/html")
    return {"message": "微舱（MicroCapsule）API 服务运行中", "version": "1.1.0"}


@app.get("/healthz")
async def healthz():
    """健康检查：供负载均衡/systemd 探活，无需认证"""
    from sqlalchemy import text
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ok", "database": "ok"}
    except Exception:
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "database": "error"},
        )


# ---- 微应用反向代理 ----

@app.api_route("/app/{app_id}/{path:path}", methods=["GET","POST","PUT","DELETE","PATCH","HEAD","OPTIONS"])
async def proxy_micro_app(app_id: str, path: str, request: Request):
    """通过主平台代理访问微应用的 Web 界面 (http://host:8080/app/{app_id}/)"""
    from app.database import SessionLocal
    from app.models.app import MicroApp
    from app.services.auth import (
        get_current_user_no_error,
        get_user_info_from_token,
        create_app_access_token,
        get_client_ip,
    )
    from app.api.common import strip_internal_cookie
    import requests

    # 验证登录：支持 Authorization 头 或 URL 查询参数 ?token=xxx
    auth_header = request.headers.get("Authorization", "")
    token_param = request.query_params.get("token", "")
    token_cookie = request.cookies.get("microcapsule_token", "")
    client_ip = get_client_ip(request)

    if auth_header.startswith("Bearer "):
        bearer_token = auth_header
    elif token_param:
        bearer_token = f"Bearer {token_param}"
    elif token_cookie:
        bearer_token = f"Bearer {token_cookie}"
    else:
        audit_logger.info(
            f"user=anonymous ip={client_ip} "
            f"action=access_app app_id={app_id} path=/{path} method={request.method} "
            f"result=unauthorized"
        )
        return JSONResponse(status_code=401, content={"detail": "未登录"})

    # 提取原始 token 值，用于设置 auth cookie（子资源请求携带）
    raw_token = token_param or (auth_header[len("Bearer "):] if auth_header.startswith("Bearer ") else (token_cookie or ""))

    # 查询微应用
    db = SessionLocal()
    try:
        app = db.query(MicroApp).filter(MicroApp.app_id == app_id).first()
        if not app:
            return JSONResponse(status_code=404, content={"detail": "微应用不存在"})
        if app.status != "running" or app.port <= 0:
            return JSONResponse(status_code=503, content={"detail": "微应用未运行"})

        # 解析用户身份（支持 Authorization 头 / cookie / token 参数）
        user_info = get_current_user_no_error(request)
        if user_info is None and bearer_token.startswith("Bearer "):
            user_info = get_user_info_from_token(bearer_token[len("Bearer "):])
        username = user_info["username"] if user_info else "unknown"
        audit_logger.info(
            f"user={username} ip={client_ip} action=access_app "
            f"app_id={app_id} path=/{path} method={request.method}"
        )

        # 构造目标 URL（过滤掉内部使用的 token 参数）
        clean_params = [(k, v) for k, v in request.query_params.multi_items() if k != "token"]
        target = f"http://127.0.0.1:{app.port}/{path}"
        if clean_params:
            target += "?" + urllib.parse.urlencode(clean_params)

        # 转发请求体
        body = await request.body()

        # 转发请求头（去掉 host / content-length / connection）
        headers = {
            k: v for k, v in request.headers.items()
            if k.lower() not in ("host", "content-length", "connection")
        }
        # 剔除平台内部 cookie：microcapsule_token 是用户平台令牌，
        # 不允许透传给微应用（应用自己的 cookie 保留）。
        filtered_cookie = strip_internal_cookie(request.headers.get("cookie", ""))
        if filtered_cookie:
            headers["Cookie"] = filtered_cookie
        else:
            headers.pop("Cookie", None)
        if user_info:
            # 换发短期受限应用令牌（5 分钟、限定本应用、含用户身份与角色），
            # 不向微应用透传平台 JWT，防止应用冒充用户调用平台 API。
            scoped_token = create_app_access_token(user_info, app_id)
            headers["Authorization"] = f"Bearer {scoped_token}"
        elif auth_header.startswith("Bearer "):
            # 应用自有令牌原样透传（兼容微应用自己的鉴权体系）
            headers["Authorization"] = auth_header
        else:
            # 无有效平台身份且无自有令牌：不向应用透传任何 Authorization
            headers.pop("Authorization", None)
        headers["X-Forwarded-For"] = request.client.host if request.client else "127.0.0.1"
        headers["X-Forwarded-Host"] = request.headers.get("host", "localhost")
        headers["X-Forwarded-Prefix"] = f"/app/{app_id}"

        loop = asyncio.get_event_loop()
        # 不跟随重定向：避免平台服务器被诱导访问外部/内网地址（SSRF），
        # 重定向交由浏览器在客户端处理。
        resp = await loop.run_in_executor(None, lambda: requests.request(
            method=request.method,
            url=target,
            headers=headers,
            data=body,
            timeout=30,
            allow_redirects=False,
        ))

        # 构建响应头（只透传安全头，其余由 FastAPI 自动处理）
        safe_headers = {}
        for name in ("content-type", "content-disposition", "cache-control", "pragma", "expires",
                      "x-frame-options", "x-content-type-options", "x-xss-protection",
                      "location", "refresh", "set-cookie"):
            if name in resp.headers:
                safe_headers[name] = resp.headers[name]

        # 相对重定向改写为经平台代理访问的路径；绝对地址原样透传由浏览器处理
        location = safe_headers.get("location")
        if location and location.startswith("/") and not location.startswith(f"/app/{app_id}"):
            safe_headers["location"] = f"/app/{app_id}" + location

        # 改写 HTML 的资源路径，确保 CSS/JS 等资源通过代理访问
        content_type = resp.headers.get("content-type", "")
        if resp.status_code == 200 and content_type and content_type.startswith("text/html"):
            body_str = resp.content.decode("utf-8", errors="replace")
            proxy_prefix = f"/app/{app_id}"
            import re
            # 改写 href="/xxx" → href="/app/{app_id}/xxx"
            body_str = re.sub(
                r'(href|src|action)\s*=\s*"(/(?!app/|/|https?://|data:|#))',
                lambda m: f'{m.group(1)}="{proxy_prefix}{m.group(2)}',
                body_str
            )
            # 改写 href='/xxx' → href='/app/{app_id}/xxx'
            body_str = re.sub(
                r"(href|src|action)\s*=\s*'(/(?!app/|/|https?://|data:|#))",
                lambda m: f"{m.group(1)}='{proxy_prefix}{m.group(2)}",
                body_str
            )
            # 同时注入 <base> 标签以备框架使用
            base_tag = f'<base href="{proxy_prefix}/">'
            for marker in ("<head", "<HEAD", "<html", "<HTML", "<!DOCTYPE", "<!doctype"):
                idx = body_str.find(marker)
                if idx != -1:
                    tag_end = body_str.find(">", idx)
                    if tag_end != -1:
                        body_str = body_str[:tag_end+1] + base_tag + body_str[tag_end+1:]
                        break
            body_bytes = body_str.encode("utf-8")
            resp_obj = Response(
                content=body_bytes,
                status_code=resp.status_code,
                headers=safe_headers,
            )
            if raw_token and user_info:
                resp_obj.set_cookie(
                    key="microcapsule_token",
                    value=raw_token,
                    path="/",
                    httponly=True,
                    samesite="lax",
                )
            return resp_obj

        resp_obj = Response(
            content=resp.content,
            status_code=resp.status_code,
            headers=safe_headers,
        )
        if raw_token and user_info:
            resp_obj.set_cookie(
                key="microcapsule_token",
                value=raw_token,
                path="/",
                httponly=True,
                samesite="lax",
            )
        return resp_obj

    except requests.exceptions.ConnectionError:
        return JSONResponse(status_code=502, content={"detail": "无法连接到微应用，请确认应用已启动"})
    except Exception as e:
        return JSONResponse(status_code=500, content={"detail": f"代理请求失败: {str(e)}"})
    finally:
        db.close()
@app.api_route("/{full_path:path}", methods=["GET","POST","PUT","DELETE","PATCH","HEAD","OPTIONS"])
async def catch_all(request: Request, full_path: str):
    # 如果请求来自微应用页面，代理到对应微应用
    if full_path.startswith("api/") or full_path.startswith("static/"):
        referer = request.headers.get("referer", "")
        import re
        m = re.search(r"/app/([^/]+)/", referer)
        if m:
            return await proxy_micro_app(m.group(1), full_path, request)
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    if os.path.exists(index_html):
        return FileResponse(index_html, media_type="text/html")
    return JSONResponse(status_code=404, content={"detail": "Not Found"})
