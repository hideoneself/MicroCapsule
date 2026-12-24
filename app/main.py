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
from html import escape

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, Response, JSONResponse
from contextlib import asynccontextmanager
from app.log_utils import DailyRotatingFileHandler
from app.log_utils import get_audit_logger
from app.services.database_logs import install_database_handlers
from app.services.app_presentation import public_runtime_error
from app.services.app_audit import audit_app
from app.services.release_metadata import load_release_metadata

from app.config import settings, validate_deployment_contract, validate_prepared_database
from app.database import init_db, engine
from app.api.auth import router as auth_router
from app.api.apps import router as apps_router
from app.api.admin import router as admin_router
from app.api.managed_api import router as managed_api_router
from app.api.tasks import router as tasks_router
from app.api.reports import router as reports_router
from app.middleware.error_handler import ErrorHandlerMiddleware, RequestLogMiddleware, SecurityMiddleware


# ---- 日志配置 ----

def _setup_logging():
    """配置日志：每日文件，保留15天"""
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

if not validate_deployment_contract(
    docker_enabled=settings.docker_enabled, database_connection=settings.database_connection
):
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


DEPLOYMENT_PROTOCOL = 1


def _initialize_database():
    if validate_deployment_contract(
        docker_enabled=settings.docker_enabled, database_connection=settings.database_connection
    ):
        validate_prepared_database()
    else:
        init_db()


# ---- 生命周期 ----

@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用启动/关闭生命周期"""
    # Validate the complete prepared schema before logging, audit setup, or DB initialization.
    _initialize_database()
    if os.environ.get('MICROCAPSULE_DEPLOYMENT_CANDIDATE') == '1':
        # Health-only candidates do not start logging, app recovery, or schedules.
        yield
        return
    if os.environ.get('MICROCAPSULE_SCHEMA_PREPARED') == '1':
        _setup_logging()
    get_audit_logger(
        settings.logs_dir,
        max_bytes=settings.log_max_bytes,
        backup_days=settings.log_backup_days,
    )
    install_database_handlers()
    logger.info("=== 微舱（MicroCapsule）平台启动中 ===")
    logger.info("持久化配置已就绪")
    logger.info("按日审计日志已就绪")

    logger.info("数据库初始化完成")

    _cleanup_old_logs()
    _ensure_initial_admin()
    from app.services.operations import STOPPING
    STOPPING.clear()
    import threading
    from app.services.nas import recover
    recovery = threading.Thread(target=recover, args=(_start_all_apps, STOPPING), daemon=True, name='nas-recovery')
    recovery.start()

    from app.api.reports import interrupt_reports
    interrupt_reports()
    from app.services.task_history import interrupt_stale_runs
    from app.services.scheduler import start_scheduler
    interrupt_stale_runs()
    start_scheduler()
    from app.services import maintenance
    maintenance.start()

    yield

    logger.info("=== 微舱平台已关闭 ===")
    from app.services.scheduler import stop_scheduler
    stop_scheduler()
    STOPPING.set()
    maintenance.stop()
    recovery.join(timeout=2)
    _stop_all_apps()


def _stop_all_apps():
    """平台退出/重启时停止所有受管运行时，避免孤儿进程占用端口"""
    from sqlalchemy.orm import sessionmaker
    from app.models.app import MicroApp
    from app.services.app_lifecycle import stop_app_runtime
    import threading

    Session = sessionmaker(bind=engine)
    db = Session()
    try:
        apps = db.query(MicroApp).all()
        app_ids = [
            a.app_id for a in apps
            if a.status == "running"
            or (a.runtime_type == "oci" and bool(a.container_id))
        ]
    except Exception:
        logger.error("应用停止失败 code=runtime_persistence_failed")
        audit_app(0, '', 'stop', 'failure')
        return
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
            if app and (
                app.status == "running"
                or (app.runtime_type == "oci" and bool(app.container_id))
            ):
                stop_app_runtime(app, session, preserve_for_restart=app.status == "running")
                logger.info("应用已停止")
                audit_app(0, app_id, 'stop', 'success')
        except Exception as e:
            logger.error("应用停止失败 code=%s", public_runtime_error(e))
            audit_app(0, app_id, 'stop', 'failure')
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
    import json
    from sqlalchemy.orm import sessionmaker
    from app.models.user import User
    from app.services.auth import validate_password, validate_username

    Session = sessionmaker(bind=engine)
    db = Session()
    try:
        admin = db.query(User).filter(User.role == "admin").first()
        setup_path = os.path.join(settings.data_dir, "initial-admin-setup.json")
        if not admin:
            requested = None
            if os.path.exists(setup_path):
                with open(setup_path, "r", encoding="utf-8") as setup_file:
                    requested = json.load(setup_file)
                if (not isinstance(requested, dict) or set(requested) != {"username", "password"}
                        or not isinstance(requested["username"], str)
                        or not isinstance(requested["password"], str)
                        or validate_username(requested["username"])
                        or validate_password(requested["password"])):
                    raise ValueError("Invalid initial administrator setup")
                if db.query(User).filter(User.username == requested["username"]).first():
                    raise ValueError("Initial administrator username already exists")
            admin = User(
                username=requested["username"] if requested else "admin",
                role="admin",
                display_name="系统管理员",
                password_changed=bool(requested),
            )
            import secrets
            initial_password = requested["password"] if requested else secrets.token_urlsafe(24)
            admin.set_password(initial_password)
            if not requested:
                password_path = os.path.join(settings.data_dir, "initial-admin-password.txt")
                fd = os.open(password_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as password_file:
                    os.fchmod(password_file.fileno(), 0o600)
                    password_file.write(initial_password + "\n")
            db.add(admin)
            db.commit()
            if requested:
                os.unlink(setup_path)
                logger.info("已按安装向导配置创建管理员账号")
            else:
                logger.warning("已创建管理员 admin，初始密码已写入受保护凭据文件；首次登录必须修改密码")
        else:
            if os.path.exists(setup_path):
                os.unlink(setup_path)
            logger.info("管理员用户已存在")
    finally:
        db.close()


def _start_all_apps():
    """顺序恢复上次运行的微应用；由后台线程调用，不阻塞平台就绪。"""
    from sqlalchemy.orm import sessionmaker
    from app.models.app import MicroApp
    from app.services.app_lifecycle import recover_app_runtime
    from app.services.sandbox import SandboxError
    import threading

    Session = sessionmaker(bind=engine)

    app_list = []
    db = Session()
    try:
        apps = db.query(MicroApp).all()
        if not apps:
            logger.info("没有已注册的微应用，跳过自动启动")
            return

        app_list = [
            app.app_id
            for app in apps
            if app.status == "running" or app.resume_on_start
        ]
    except Exception:
        logger.error("应用恢复失败 code=runtime_persistence_failed")
        audit_app(0, '', 'runtime_recover', 'failure')
        return
    finally:
        db.close()

    if not app_list:
        return

    logger.info(f"开始顺序启动 {len(app_list)} 个微应用...")

    results = []
    results_lock = threading.Lock()

    def _start_one(app_id):
        session = Session()
        try:
            app = session.query(MicroApp).filter(MicroApp.app_id == app_id).first()
            if not app:
                logger.warning("恢复目标不存在，跳过")
                audit_app(0, app_id, 'runtime_recover', 'failure')
                return
            logger.info("正在恢复应用")
            recover_app_runtime(app, session)
            logger.info("应用恢复成功")
            audit_app(0, app_id, 'runtime_recover', 'success')
            with results_lock:
                results.append((app_id, True, ""))
        except SandboxError as e:
            logger.error("应用恢复失败 code=%s", public_runtime_error(e))
            audit_app(0, app_id, 'runtime_recover', 'failure')
            try:
                app = session.query(MicroApp).filter(MicroApp.app_id == app_id).first()
                if app:
                    app.status = "error"
                    session.commit()
            except Exception:
                pass
            with results_lock:
                results.append((app_id, False, public_runtime_error(e)))
        except Exception as e:
            logger.error("应用恢复失败 code=%s", public_runtime_error(e))
            audit_app(0, app_id, 'runtime_recover', 'failure')
            try:
                app = session.query(MicroApp).filter(MicroApp.app_id == app_id).first()
                if app:
                    app.status = "error"
                    session.commit()
            except Exception:
                pass
            with results_lock:
                results.append((app_id, False, public_runtime_error(e)))
        finally:
            session.close()

    from app.services.operations import STOPPING
    for app_data in app_list:
        if STOPPING.is_set():
            break
        _start_one(app_data)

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


class DeploymentCandidateMiddleware:
    """Only health requests can reach a transaction candidate's listeners."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if os.environ.get('MICROCAPSULE_DEPLOYMENT_CANDIDATE') == '1':
            if scope['type'] == 'websocket':
                await send({'type': 'websocket.close', 'code': 1008})
                return
            if scope['type'] == 'http' and (scope.get('method'), scope.get('path')) != ('GET', '/healthz'):
                await JSONResponse({'detail': 'Deployment validation in progress'}, status_code=503)(scope, receive, send)
                return
        await self.app(scope, receive, send)


# ---- 中间件 ----

@app.middleware("http")
async def platform_asset_cache(request: Request, call_next):
    response = await call_next(request)
    if (
        request.method in ("GET", "HEAD")
        and request.url.path in ("/static/js/app.js", "/static/css/style.css")
        and response.status_code in (200, 304)
    ):
        versions = request.query_params.getlist("v")
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable"
            if versions == [release.asset_version]
            else "no-cache"
        )
    return response

# add_middleware 是后添加者在外层；Security 最后添加使其最外层，
# 被拦截的扫描路径不会进入 RequestLog（与"不记录 INFO 日志"的注释一致）。
app.add_middleware(RequestLogMiddleware)
app.add_middleware(ErrorHandlerMiddleware)
app.add_middleware(SecurityMiddleware)
app.add_middleware(DeploymentCandidateMiddleware)
from app.gateway import gateway
gateway.add_middleware(DeploymentCandidateMiddleware)


# ---- API 路由 ----

app.include_router(auth_router)
app.include_router(apps_router)
app.include_router(admin_router)
from app.api.nas import router as nas_router
app.include_router(nas_router)
app.include_router(managed_api_router)
app.include_router(tasks_router)
app.include_router(reports_router)


# ---- 静态文件 ----

static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")


# ---- 前端 SPA 入口 ----

templates_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates")
index_html = os.path.join(templates_dir, "index.html")
release = load_release_metadata(settings.project_root)


def _render_frontend():
    version_label = "未标记版本" if release.version == "unknown" else f"v{release.version}"
    with open(index_html, encoding="utf-8") as source:
        html = source.read().replace("__ASSET_VERSION__", release.asset_version)
    html = html.replace("__PLATFORM_VERSION__", escape(version_label))
    html = html.replace("__REGISTER_HIDDEN__", "" if settings.registration_enabled else " hidden")
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/")
async def serve_frontend():
    if os.path.exists(index_html):
        return _render_frontend()
    return {"message": "微舱（MicroCapsule）API 服务运行中", "version": release.version}


@app.get("/api/system/version")
async def system_version():
    return JSONResponse({
        "version": release.version,
        "commit": release.commit,
        "asset_version": release.asset_version,
        "key_id": release.key_id,
        "installed_at": release.installed_at,
    }, headers={"Cache-Control": "no-cache"})


@app.get("/healthz")
async def healthz():
    """健康检查：供负载均衡/systemd 探活，无需认证"""
    from sqlalchemy import text
    try:
        if os.environ.get('MICROCAPSULE_DEPLOYMENT_CANDIDATE') == '1':
            validate_prepared_database()
        else:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        from app.services import maintenance, scheduler
        return {
            "status": "ok", "database": "ok",
            "scheduler_ready": scheduler.is_running(),
            "maintenance_ready": maintenance.is_running(),
        }
    except Exception:
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "database": "error"},
        )


# 微应用内容只由独立源网关提供；旧入口永不返回上游 HTML。
@app.api_route('/app/{app_id}/{path:path}', methods=['GET','POST','PUT','DELETE','PATCH','HEAD','OPTIONS'])
async def proxy_micro_app(app_id: str, path: str, request: Request):
    response = JSONResponse(status_code=410, content={'detail': '微应用访问入口已更新，请登录平台后点击“访问”'})
    response.delete_cookie('microcapsule_token', path='/')
    return response


@app.api_route('/{full_path:path}', methods=['GET','POST','PUT','DELETE','PATCH','HEAD','OPTIONS'])
async def catch_all(request: Request, full_path: str):
    if full_path.startswith(('api/', 'static/', 'app/')):
        return JSONResponse(status_code=404, content={'detail': 'Not Found'})
    if os.path.exists(index_html):
        return _render_frontend()
    return JSONResponse(status_code=404, content={'detail': 'Not Found'})
