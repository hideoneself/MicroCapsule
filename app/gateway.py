"""Microapp-only HTTP gateway. Never mount platform routes or static files here."""
import asyncio
import logging
import re
import urllib.parse
from http.cookies import SimpleCookie
from contextlib import nullcontext

import requests
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, RedirectResponse, Response
from app.config import settings
from app.database import SessionLocal
from app.models.app import MicroApp
from app.api.common import strip_internal_cookie
from app.services.auth import create_app_access_token
from app.services.app_access import consume_ticket, make_session, session_user, user_info as describe_user, SESSION_SECONDS

gateway = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
audit_logger = logging.getLogger('microcapsule.audit')
APP_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
HOP_BY_HOP_HEADERS = frozenset({
    'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
    'te', 'trailer', 'transfer-encoding', 'upgrade',
})


def hop_by_hop_headers(headers):
    # Iterate all fields: ASGI can retain multiple Connection header lines.
    nominated = {token.strip().lower()
                 for name, value in headers.items() if name.lower() == 'connection'
                 for token in value.split(',') if token.strip()}
    return HOP_BY_HOP_HEADERS | nominated


def cookie_name(app_id):
    return 'mc_app_' + app_id


def apply_upstream_cookies(response, upstream, app_id, request):
    """Preserve app sessions but never permit overwriting gateway/platform cookies."""
    if settings.frontend_sandbox or 'set-cookie' in hop_by_hop_headers(upstream.headers):
        return
    raw_headers = getattr(getattr(upstream, 'raw', None), 'headers', None)
    values = raw_headers.getlist('Set-Cookie') if raw_headers is not None and hasattr(raw_headers, 'getlist') else []
    if not isinstance(values, list):
        values = []
    if not values and upstream.headers.get('set-cookie'):
        values = [upstream.headers['set-cookie']]
    for value in values:
        parsed = SimpleCookie()
        try:
            parsed.load(value)
        except Exception:
            continue
        for name, morsel in parsed.items():
            if name.lower() == 'microcapsule_token' or name.lower().startswith('mc_app_'):
                continue
            # App cookies cannot target the platform or a different application.
            morsel['path'] = f'/app/{app_id}/'
            morsel['domain'] = ''
            morsel['samesite'] = 'Lax'
            if request.url.scheme == 'https':
                morsel['secure'] = True
            response.headers.append('set-cookie', morsel.OutputString())


@gateway.middleware('http')
async def gateway_boundary(request, call_next):
    # This listener intentionally has no platform APIs. Host validation also keeps
    # reverse proxies from accidentally exposing it on the platform origin.
    from urllib.parse import urlsplit
    expected = urlsplit(settings.app_gateway_origin) if settings.app_gateway_origin else None
    if expected:
        valid = request.url.netloc.lower() == expected.netloc.lower()
    else:
        valid = request.url.port == settings.app_gateway_port
    if not valid:
        return JSONResponse({'detail': '微应用网关地址不匹配'}, status_code=421)
    response = await call_next(request)
    response.headers.setdefault('Referrer-Policy', 'same-origin')
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Cross-Origin-Opener-Policy'] = 'same-origin'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@gateway.get('/healthz')
async def health():
    return {'status': 'ok', 'service': 'microapp-gateway'}


@gateway.get('/app/{app_id}/_launch')
async def launch(app_id: str, ticket: str, request: Request):
    if not APP_ID.fullmatch(app_id):
        raise HTTPException(404, '微应用不存在')
    with SessionLocal() as db:
        user = consume_ticket(db, ticket, app_id)
        response = RedirectResponse(f'/app/{app_id}/', status_code=303, headers={'Referrer-Policy': 'no-referrer'})
        response.set_cookie(cookie_name(app_id), make_session(user, app_id), path='/',
                            max_age=SESSION_SECONDS, httponly=True, secure=request.url.scheme == 'https', samesite='lax')
        response.delete_cookie('microcapsule_token', path='/')
        return response


def verified_docker_origin(app_id, container_id, runtime_host, internal_port, port):
    """Resolve only an exact, currently owned agent target; never trust DB DNS."""
    from app.services.runtime_agent_client import RuntimeAgentClient, RuntimeAgentError
    try:
        client = RuntimeAgentClient(settings.docker_agent_socket, settings.docker_agent_secret)
        state = client.status(app_id)
        target = state.target
        if (state.error or not state.exists or not state.running or state.healthy is False
                or target is None or target.container_id != container_id
                or target.host != runtime_host or target.port != internal_port
                or target.port != port):
            raise RuntimeAgentError('runtime_not_ready')
        return f'http://{target.host}:{target.port}'
    except RuntimeAgentError:
        raise HTTPException(503, '微应用运行状态无法验证') from None


@gateway.api_route('/app/{app_id}/{path:path}', methods=['GET','POST','PUT','DELETE','PATCH','HEAD','OPTIONS'])
async def proxy_micro_app(app_id: str, path: str, request: Request):
    if not APP_ID.fullmatch(app_id):
        raise HTTPException(404, '微应用不存在')
    db = SessionLocal()
    try:
        user = session_user(db, request.cookies.get(cookie_name(app_id), ''), app_id)
        user_info = describe_user(user)
        app = db.query(MicroApp).filter_by(app_id=app_id).first()
        if app.status != 'running' or app.port <= 0:
            raise HTTPException(503, '微应用未运行')
        # Record deliberate navigation and writes, not every CSS/JS/image request.
        if not path or path == '/' or request.method not in ('GET', 'HEAD', 'OPTIONS'):
            audit_logger.info('user=%s action=access_app app_id=%s method=%s', user.username, app_id, request.method)
        # 构造目标 URL（过滤掉内部使用的 token 参数）
        clean_params = [(k, v) for k, v in request.query_params.multi_items() if k not in ("token", "ticket")]
        # ASGI path is decoded: quote delimiters so they cannot become a
        # query/fragment or alter authority in the outgoing request.
        suffix = '/' + urllib.parse.quote(path, safe="/:@!$&'()*+,;=-._~")
        if clean_params:
            suffix += "?" + urllib.parse.urlencode(clean_params)
        docker = settings.docker_enabled and app.runtime_type in ('python', 'oci')
        runtime_address = (app_id, app.container_id, app.runtime_host, app.container_port, app.port)
        loopback_origin = f'http://127.0.0.1:{app.port}'

        # 转发请求体
        body = await request.body()

        # ASGI has decoded transfer framing. Requests must frame the buffered
        # bytes itself; neither hop-by-hop fields nor stale lengths survive.
        hop_headers = hop_by_hop_headers(request.headers)
        excluded_headers = hop_headers | {'host', 'content-length', 'cookie',
                                          'authorization', 'referer', 'origin'}
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() not in excluded_headers}
        # 剔除平台内部 cookie：microcapsule_token 是用户平台令牌，
        # 不允许透传给微应用（应用自己的 cookie 保留）。
        filtered_cookie = strip_internal_cookie(request.headers.get("cookie", ""))
        if filtered_cookie and 'cookie' not in hop_headers:
            headers["Cookie"] = filtered_cookie
        # Only a short-lived token scoped to this app leaves the platform.
        scoped_token = create_app_access_token(user_info, app_id)
        headers["Authorization"] = f"Bearer {scoped_token}"
        headers["X-Forwarded-For"] = request.client.host if request.client else "127.0.0.1"
        headers["X-Forwarded-Host"] = request.headers.get("host", "localhost")
        headers["X-Forwarded-Prefix"] = f"/app/{app_id}"

        loop = asyncio.get_event_loop()
        # 不跟随重定向：避免平台服务器被诱导访问外部/内网地址（SSRF），
        # 重定向交由浏览器在客户端处理。
        def forward():
            from app.services.operations import app_operation_lock
            # Verification is point-in-time. Snapshot the verified inputs under
            # the lifecycle lock, but never hold it while an app sends a response.
            with app_operation_lock(app_id) if docker else nullcontext():
                origin = verified_docker_origin(*runtime_address) if docker else loopback_origin
                request_options = dict(method=request.method, url=origin + suffix,
                                       headers=dict(headers, Host=urllib.parse.urlsplit(origin).netloc),
                                       data=body, timeout=30, allow_redirects=False)
            return requests.request(**request_options)
        resp = await loop.run_in_executor(None, forward)

        # 构建响应头（只透传安全头，其余由 FastAPI 自动处理）
        safe_headers = {}
        response_hop_headers = hop_by_hop_headers(resp.headers)
        for name in ("content-type", "content-disposition", "cache-control", "pragma", "expires",
                      "x-frame-options", "x-content-type-options", "x-xss-protection",
                      "location", "refresh", "set-cookie"):
            if name in resp.headers and name not in response_hop_headers:
                safe_headers[name] = resp.headers[name]

        from app.services.operations import frontend_headers
        safe_headers.update(frontend_headers(settings.frontend_sandbox))
        safe_headers = {name.lower(): value for name, value in safe_headers.items()}
        safe_headers.pop('set-cookie', None)
        # Gateway authentication cookies and upstream cookies are separate.
        # Upstream response cookies are handled below with a constrained path.
        safe_headers['cache-control'] = 'no-store'
        safe_headers['referrer-policy'] = 'same-origin'
        safe_headers['cross-origin-opener-policy'] = 'same-origin'
        safe_headers['x-content-type-options'] = 'nosniff'
        safe_headers.setdefault('content-security-policy', "frame-ancestors 'none'; worker-src 'none'; object-src 'none'")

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
            apply_upstream_cookies(resp_obj, resp, app_id, request)
            return resp_obj

        resp_obj = Response(
            content=resp.content,
            status_code=resp.status_code,
            headers=safe_headers,
        )
        apply_upstream_cookies(resp_obj, resp, app_id, request)
        return resp_obj

    except HTTPException:
        raise
    except requests.exceptions.RequestException:
        return JSONResponse(status_code=502, content={'detail': '无法连接微应用，请检查应用运行状态'})
    finally:
        db.close()


@gateway.api_route('/{full_path:path}', methods=['GET','POST','PUT','DELETE','PATCH','HEAD','OPTIONS'])
async def fallback(request: Request, full_path: str):
    # Compatibility for existing apps using absolute /api or /static URLs.
    # Referer chooses a route only; the target app's session and ACL are checked.
    referer = urllib.parse.urlsplit(request.headers.get('referer', ''))
    if referer.netloc == request.url.netloc:
        match = re.match(r'^/app/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/', referer.path)
        if match:
            return await proxy_micro_app(match.group(1), full_path, request)
    return JSONResponse({'detail': '请从平台打开微应用'}, status_code=404)
