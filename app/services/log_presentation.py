"""API-safe log projection; historical/raw diagnostics stay on the server.

Arbitrary exception strings cannot be reliably scrubbed with path/secret regexes.
Only bounded event categories, timestamps and severity cross this boundary.
File text has no authenticated event provenance, even in an audit-named file.
This also covers audit-shaped application output and old multiline tracebacks.
"""
import json
import re

_TIMESTAMP = re.compile(r'^\[(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?)\]')
_SEVERITY = re.compile(r'\b(DEBUG|INFO|WARNING|ERROR|CRITICAL)\b')


def public_log_line(line):
    timestamp = _TIMESTAMP.match(line)
    severity = _SEVERITY.search(line[:80])
    prefix = (timestamp[0] + ' ') if timestamp else ''
    level = severity[1] if severity else 'INFO'
    categories = (
        ('应用恢复成功', 'app_recovered'), ('应用恢复失败', 'app_recovery_failed'),
        ('Unhandled request failed', 'request_failed'),
        ('数据库初始化完成', 'database_ready'), ('平台启动中', 'platform_starting'),
        ('平台已关闭', 'platform_stopped'),
    )
    event = next((code for marker, code in categories if marker in line), None)
    if event is None:
        event = 'private_diagnostic' if level in {'ERROR', 'CRITICAL'} else 'platform_event'
    return prefix + level + ' ' + event


def public_log_text(content):
    return '\n'.join(public_log_line(line) for line in content.splitlines())


_LOGIN_AUDIT = re.compile(
    r' AUDIT user=(?P<user>[a-zA-Z0-9_]{3,32}|<invalid>) '
    r'ip=(?P<ip>[0-9A-Fa-f:.]{2,45}) action=login '
    r'(?:(?:result=success role=(?:admin|developer|user))|'
    r'(?:result=failed reason=(?:login_access_rules|ip_rate_limited|account_locked|wrong_credentials)))'
)
_ACCESS_AUDIT = re.compile(
    r' AUDIT user=(?P<user>[a-zA-Z0-9_]{3,32}) action=access_app '
    r'app_id=(?P<app>[A-Za-z0-9][A-Za-z0-9_-]{0,63}) '
    r'method=(?:GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)'
)


def admin_audit_line(line):
    """Expose bounded login fields only when reading the platform audit file."""
    from ipaddress import ip_address

    timestamp = _TIMESTAMP.match(line)
    login = _LOGIN_AUDIT.fullmatch(line[timestamp.end():]) if timestamp else None
    if login is None:
        return public_log_line(line)
    try:
        ip = str(ip_address(login["ip"]))
    except ValueError:
        return public_log_line(line)
    outcome = "成功" if "result=success" in login[0] else "失败"
    return f"{timestamp[0]} 登录{outcome} | 账号: {login['user']} | 来源 IP: {ip}"


def admin_audit_text(content):
    return '\n'.join(admin_audit_line(line) for line in content.splitlines())


_APP_AUDIT_ACTIONS = {
    'start': '启动应用', 'stop': '停止应用', 'restart': '重启应用',
    'delete': '删除应用', 'runtime_status': '查看运行状态',
    'runtime_prepare': '准备运行环境', 'image_import': '导入镜像',
    'upload': '上传应用', 'upload_rollback': '回滚应用',
    'app_access_update': '修改应用授权', 'container_create': '创建容器',
    'container_stop': '停止容器', 'container_remove': '移除容器',
    'runtime_recover': '恢复运行环境', 'runtime_operation': '运行环境操作',
}
_APP_AUDIT_RESULTS = {'success': '成功', 'failure': '失败', 'denied': '已拒绝'}
_APP_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}|')


def admin_audit_record(line):
    """Project bounded audit fields for the management dashboard."""
    from ipaddress import ip_address

    timestamp = _TIMESTAMP.match(line)
    record = {'time': timestamp[1] if timestamp else '—', 'account': '未记录',
              'ip': '未记录', 'app': '—', 'action': '其他审计事件',
              'result': '未记录', 'actor_id': None, 'app_id': None}
    if not timestamp:
        return record
    body = line[timestamp.end():]
    login = _LOGIN_AUDIT.fullmatch(body)
    if login:
        try:
            record.update(account=login['user'], ip=str(ip_address(login['ip'])),
                          action='账号登录', result='成功' if 'result=success' in body else '失败')
        except ValueError:
            pass
        return record
    access = _ACCESS_AUDIT.fullmatch(body)
    if access:
        record.update(account=access['user'], app_id=access['app'],
                      action='访问应用', result='已授权')
        return record
    if not body.startswith(' AUDIT {'):
        return record
    try:
        event = json.loads(body[len(' AUDIT '):])
    except (ValueError, TypeError):
        return record
    if not isinstance(event, dict):
        return record
    actor = event.get('actor')
    result = event.get('result')
    app_id = event.get('app')
    if (type(actor) is not int or not 0 <= actor <= 2147483647
            or type(app_id) is not str or not _APP_ID.fullmatch(app_id)
            or type(result) is not str or result not in _APP_AUDIT_RESULTS):
        return record
    action = event.get('action')
    if set(event) == {'actor', 'app', 'action', 'result'} and type(action) is str and action in _APP_AUDIT_ACTIONS:
        record.update(app_id=app_id or None, action=_APP_AUDIT_ACTIONS[action], result=_APP_AUDIT_RESULTS[result],
                      actor_id=actor, account='系统任务' if actor == 0 else '用户 #' + str(actor))
    elif set(event) == {'actor', 'target_user', 'app', 'permission', 'result'}:
        target = event['target_user']
        if (type(target) is int and 0 <= target <= 2147483647
                and type(event['permission']) is str and event['permission'] in ('none', 'access', 'manage')):
            record.update(app_id=app_id or None, action='修改应用授权', result=_APP_AUDIT_RESULTS[result],
                          actor_id=actor, account='系统任务' if actor == 0 else '用户 #' + str(actor))
    return record
