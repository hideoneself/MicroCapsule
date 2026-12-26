import logging
import ipaddress
import subprocess
import uuid
from fastapi import APIRouter, Depends, HTTPException, Request
from app.api.admin import require_permission, require_password_changed
from app.config import settings
from app.database import SessionLocal
from app.models.app import MicroApp
from app.models.nas import Nas
from app.services.nas import (cipher, failure_reason, lock, operate, record_status,
                              storage_dir, system_dependencies)
from app.services.nas_policy import mounted, validate
from app.services.docker_python_runtime import uses_docker_python
from app.services.operations import app_operation_lock

router = APIRouter(prefix='/api/admin/storage',dependencies=[Depends(require_password_changed)])
admin = require_permission('system_admin')
audit = logging.getLogger('microcapsule.audit')
_LAN_NETWORKS = tuple(ipaddress.ip_network(cidr) for cidr in (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8',
))


def _private_http_request(request: Request) -> bool:
    """Allow direct HTTP management only between private IP addresses."""
    try:
        client = ipaddress.ip_address(request.client.host)
        destination = ipaddress.ip_address(request.url.hostname)
    except (AttributeError, TypeError, ValueError):
        return False
    return all(isinstance(address, ipaddress.IPv4Address) and
               any(address in network for network in _LAN_NETWORKS)
               for address in (client, destination))


@router.get('')
def listing(user=Depends(admin)):
    if user.role != "admin":
        raise HTTPException(403,"仅限管理员")
    if settings.docker_enabled:
        raise HTTPException(409,"Docker 模式暂不支持 NAS 管理")
    with SessionLocal() as db:
        apps = [a.app_id for a in db.query(MicroApp).filter_by(runtime_type='python')
                if not uses_docker_python(a)]
        items = []
        for row in db.query(Nas):
            d = row.status()
            try:
                d['mounted'] = mounted(d)
            except ValueError:
                d['mounted'] = False
            items.append(d)
        return dict(apps=apps,items=items,missing_components=system_dependencies())


@router.post('')
def change(body: dict, request: Request, user=Depends(admin)):
    if user.role != "admin" or settings.docker_enabled:
        raise HTTPException(403,"当前账号或部署模式不支持此操作")
    action = body.get('action')
    if not isinstance(action, str) or action not in ('save','mount','unmount','delete','check'):
        raise HTTPException(400,'未知操作')
    result = 'failure'
    key = '-'
    saved = False
    try:
        if not isinstance(body.get("app_id"), str):
            raise HTTPException(400,"无效应用")
        with app_operation_lock(body["app_id"]), lock, SessionLocal() as db:
            app = db.query(MicroApp).filter_by(app_id=body.get('app_id')).first()
            if not app:
                raise HTTPException(404,'应用不存在')
            row = db.query(Nas).filter_by(app_id=app.app_id).first()
            if action != 'check' and app.status not in ('stopped','error'):
                raise HTTPException(409,'请先停止应用')
            if action == 'save':
                if app.runtime_type != 'python' or uses_docker_python(app):
                    raise HTTPException(400,'仅支持 Bubblewrap Python 应用')
                if row and (row.enabled or mounted(row.public())):
                    raise HTTPException(409,'请先卸载再修改')
                if not row:
                    row = Nas(key=uuid.uuid4().hex,app_id=app.app_id)
                    db.add(row)
                if body.get('protocol') == 'smb' and request.url.scheme != 'https' and not _private_http_request(request):
                    raise HTTPException(403, 'SMB 凭据只能通过 HTTPS 或私有地址局域网直连设置')
                row.protocol = body['protocol']
                row.host = body['host']
                row.share = body['share']
                row.username = body.get('username','') if row.protocol=='smb' else ''
                pw = body.get('password','') if row.protocol=='smb' else ''
                row.readonly = body.get('readonly') is True
                validate(dict(row.public(),password=pw))
                row.secret = cipher().encrypt(pw.encode()).decode() if pw else ''
                row.enabled = False
                db.commit()
                saved = True
            if not row:
                raise HTTPException(404,'未配置存储')
            key = row.key
            message = '配置已保存并挂载' if action == 'save' else '操作完成'
            if action in ('save','mount'):
                was_mounted = mounted(row.public())
                row.enabled = True
                db.commit()
                try:
                    operate(row,'mount')
                    storage_dir(row)
                    record_status(db,row,recovered=bool(row.last_error) or not was_mounted)
                except Exception as error:
                    row.enabled = False
                    db.commit()
                    record_status(db,row,error=failure_reason(row,error))
                    if not was_mounted:
                        operate(row,"unmount")
                    raise
            elif action in ('delete','unmount'):
                row.enabled = False
                db.commit()
                operate(row,'unmount')
                if action == 'delete':
                    db.delete(row)
                    db.commit()
                else:
                    record_status(db,row)
            elif action == 'check':
                path = storage_dir(row)
                usage = subprocess.check_output(['/usr/bin/df','-B1','--output=size,avail',str(path)],
                                                timeout=6,text=True)
                total,free = map(int,usage.splitlines()[-1].split())
                message = f'总容量 {total/2**30:.1f} GiB，可用 {free/2**30:.1f} GiB'
            result = 'success'
            return {'message':message}
    except HTTPException:
        raise
    except (KeyError,TypeError,ValueError):
        if action == 'save' and saved:
            raise HTTPException(400,'配置已保存，但自动挂载失败；请检查共享路径、凭据及专属目录权限后重试挂载')
        raise HTTPException(400,'检查地址、共享路径、凭据及专属目录权限')
    except Exception:
        if action == 'save' and saved:
            raise HTTPException(503,'配置已保存，但自动挂载失败；请检查 NAS 网络、系统组件和授权后重试挂载')
        raise HTTPException(503,'操作失败，请检查系统组件、NAS 网络和授权')
    finally:
        audit.info('actor=%s action=nas_%s key=%s result=%s',user.id,action,key,result)
