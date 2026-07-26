"""
微舱（MicroCapsule）FastAPI 应用入口

启动命令：
    uvicorn app.main:app --host 0.0.0.0 --port 8080
"""
import logging
import os
import sys
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from contextlib import asynccontextmanager

from app.config import settings
from app.version import __version__
from app.database import init_db, engine, Base
from app.api.auth import router as auth_router
from app.api.apps import router as apps_router
from app.api.admin import router as admin_router
from app.api.tasks import router as tasks_router
from app.api.upgrade import router as upgrade_router
from app.middleware.error_handler import ErrorHandlerMiddleware, RequestLogMiddleware, SecurityMiddleware
from app.services.log_manager import setup_logging, cleanup_old_logs


# ---- 日志配置 ----
# 平台日志按日切分，仅保留最近 N 天（超期自动删除）；详见 app/services/log_manager.py
setup_logging(settings.logs_dir, level=logging.INFO, retention_days=settings.log_retention_days)
logger = logging.getLogger("microcapsule")


# ---- 生命周期 ----

@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用启动/关闭生命周期"""
    logger.info("=== 微舱（MicroCapsule）平台启动中 ===")
    logger.info(f"平台版本: v{__version__}")
    logger.info(f"数据库连接: {settings.database_connection}")
    logger.info(f"应用目录: {settings.apps_dir}")
    logger.info(f"上传目录: {settings.uploads_dir}")
    logger.info(f"日志目录: {settings.logs_dir}")

    # 启动时先清理一次过期日志（>保留天数）
    try:
        removed = cleanup_old_logs(settings.logs_dir, settings.log_retention_days)
        if removed:
            logger.info(f"启动清理：删除 {len(removed)} 个过期日志文件（保留 {settings.log_retention_days} 天）")
    except Exception as e:
        logger.warning(f"启动清理过期日志失败: {e}")

    # 初始化数据库（首次运行建表）
    init_db()
    logger.info("数据库初始化完成")

    # 首次启动时创建默认管理员（如不存在）
    _ensure_initial_admin()

    # 自动启动所有已注册的微应用
    _start_all_apps()

    # 启动定时任务调度器
    from app.services.scheduler import start_scheduler
    start_scheduler()

    yield

    logger.info("=== 微舱平台已关闭 ===")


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
                password_changed=False,  # 标记需要修改默认密码
            )
            admin.set_password("admin123")
            db.add(admin)
            db.commit()
            logger.warning(
                "已创建默认管理员: admin / admin123 ⚠️ 请登录后立即修改密码！"
            )
        else:
            logger.info("管理员用户已存在")
    finally:
        db.close()


def _start_all_apps():
    """并发启动所有已注册的微应用（平台启动时自动拉起，会先重置所有旧状态）"""
    from sqlalchemy.orm import sessionmaker
    from app.models.app import MicroApp
    from app.services.sandbox import run_app_in_sandbox, SandboxError
    import threading

    Session = sessionmaker(bind=engine)

    # 先查询并提取数据，再关闭会话（避免 DetachedInstanceError）
    app_list = []
    db = Session()
    try:
        apps = db.query(MicroApp).all()
        if not apps:
            logger.info("没有已注册的微应用，跳过自动启动")
            return

        # 记录重启前正在运行的应用，平台重启后子进程已终止，先重置状态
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

        # 仅提取之前正在运行的应用，停止的应用维持停止状态
        app_list = [(app.app_id, app.version) for app in apps if app.app_id in was_running]
    finally:
        db.close()

    if not app_list:
        return

    logger.info(f"开始并发启动 {len(app_list)} 个微应用...")

    results = []
    results_lock = threading.Lock()

    def _start_one(app_data):
        """在独立线程中启动单个微应用"""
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

    # 每个应用一个独立线程并发启动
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

    # 等待所有线程完成
    for t in threads:
        t.join(timeout=120)

    # 汇总结果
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
    version=__version__,
    lifespan=lifespan,
)


# ---- 中间件 ----

app.add_middleware(SecurityMiddleware)
app.add_middleware(ErrorHandlerMiddleware)
app.add_middleware(RequestLogMiddleware)


# ---- API 路由 ----

app.include_router(auth_router)
app.include_router(apps_router)
app.include_router(admin_router)
app.include_router(tasks_router)
app.include_router(upgrade_router)


# ---- 静态文件 ----

static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")


# ---- 前端 SPA 入口 ----

templates_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates")
index_html = os.path.join(templates_dir, "index.html")


@app.get("/")
async def serve_frontend():
    """提供前端单页应用入口"""
    if os.path.exists(index_html):
        return FileResponse(index_html, media_type="text/html")
    return {
        "message": "微舱（MicroCapsule）API 服务运行中",
        "version": __version__,
    }


@app.api_route("/{full_path:path}", methods=["GET","POST","PUT","DELETE","PATCH","HEAD","OPTIONS"])
async def catch_all(request: Request, full_path: str):
    """SPA 模式：捕获所有非 API 路径，返回前端入口"""
    if full_path.startswith("api/") or full_path.startswith("static/"):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    if os.path.exists(index_html):
        return FileResponse(index_html, media_type="text/html")
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=404, content={"detail": "Not Found"})
