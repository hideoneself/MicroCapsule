"""API-safe log projection; historical/raw diagnostics stay on the server.

Arbitrary exception strings cannot be reliably scrubbed with path/secret regexes.
Only bounded event categories, timestamps and severity cross this boundary.
File text has no authenticated event provenance, even in an audit-named file.
This also covers audit-shaped application output and old multiline tracebacks.
"""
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
