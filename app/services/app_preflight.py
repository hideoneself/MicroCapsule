"""Read-only, bounded checks shown to managers before starting an application."""
import json
from pathlib import Path

from app.config import settings
from app.models.nas import Nas
from app.services.nas import reachable, system_dependencies
from app.services.nas_policy import mounted
from app.services.operations import check_disk, check_memory
from app.services.sandbox import allocate_port


def check_app_start(app, db):
    checks = []

    def add(name, status, message):
        checks.append({'name': name, 'status': status, 'message': message})

    if app.runtime_type != 'python' or settings.docker_enabled:
        add('运行环境', 'info', '当前运行模式的依赖在启动时由对应运行时检查')
        return {'ready': None, 'checks': checks}

    root = Path(settings.apps_dir) / app.app_id
    if root.is_symlink() or not root.is_dir() or (root / 'main.py').is_symlink() or not (root / 'main.py').is_file():
        add('应用文件', 'error', '应用目录或 main.py 缺失，请重新上传应用')
    else:
        add('应用文件', 'ok', '入口文件已就位')

    requirements = root / 'requirements.txt'
    if requirements.is_symlink():
        add('离线依赖', 'error', 'requirements.txt 不能是符号链接')
    elif requirements.is_file() and requirements.stat().st_size > 65536:
        add('离线依赖', 'error', 'requirements.txt 过大，请检查安装包')
    elif requirements.is_file() and any(line.strip() and not line.lstrip().startswith('#')
                                        for line in requirements.read_text(errors='replace').splitlines()):
        wheel_dir = root / 'packages'
        if wheel_dir.is_dir() and not wheel_dir.is_symlink() and any(wheel_dir.glob('*.whl')):
            add('离线依赖', 'info', '已发现离线 Wheel，完整依赖解析会在启动时执行')
        else:
            add('离线依赖', 'error', 'requirements.txt 已声明依赖，但 packages/ 缺少离线 Wheel')
    else:
        add('离线依赖', 'ok', '未声明额外 Python 依赖')

    try:
        value = json.loads(app.runtime_config or '{}')
        if not isinstance(value, dict):
            raise ValueError
        add('运行配置', 'ok', 'JSON 配置格式正确')
    except (TypeError, ValueError):
        add('运行配置', 'error', 'JSON 运行配置无效，请在应用详情中修正')

    nas = db.query(Nas).filter_by(app_id=app.app_id).first()
    if nas is None:
        add('NAS 存储', 'info', '未配置 NAS，应用将使用本地存储')
    elif not nas.enabled:
        add('NAS 存储', 'error', 'NAS 未启用，请在存储管理中挂载')
    elif system_dependencies():
        add('NAS 存储', 'error', '服务器缺少 NAS 挂载组件或辅助服务')
    else:
        try:
            is_mounted = mounted(nas.public())
            if not is_mounted:
                add('NAS 存储', 'error', 'NAS 未挂载，请在存储管理中查看失败原因')
            elif not reachable(nas):
                add('NAS 存储', 'error', 'NAS 共享端口不可达，请检查网络和 NAS 服务')
            else:
                add('NAS 存储', 'ok', 'NAS 挂载和共享端口正常')
        except (OSError, ValueError):
            add('NAS 存储', 'error', 'NAS 挂载来源无效，请检查存储管理')

    if app.status == 'running':
        add('端口', 'ok', f'应用已使用端口 {app.port}')
    else:
        try:
            port = allocate_port(db, app.app_id)
            add('端口', 'ok', f'可分配端口 {port}；启动时将重新确认')
        except Exception:
            add('端口', 'error', '没有可分配的应用端口')

    try:
        check_memory(app.max_memory_mb or settings.default_max_memory_mb,
                     settings.platform_reserve_mb)
        check_disk(settings.apps_dir)
        add('系统资源', 'ok', '当前内存和磁盘空间满足启动要求')
    except (OSError, RuntimeError, ValueError):
        add('系统资源', 'error', '当前内存或磁盘空间不足')

    return {'ready': not any(item['status'] == 'error' for item in checks), 'checks': checks}
