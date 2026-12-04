"""
全局错误处理中间件

统一捕获未处理的异常，返回结构化的 JSON 错误响应。
"""
import re
import logging

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("microcapsule")


class ErrorHandlerMiddleware(BaseHTTPMiddleware):
    """全局异常捕获中间件"""

    async def dispatch(self, request: Request, call_next):
        try:
            response = await call_next(request)
            return response
        except Exception as exc:
            # Arbitrary exception strings/tracebacks may contain credentials and
            # bind paths; never write them into the API-delivered platform log.
            logger.error("Unhandled request failed method=%s", request.method)

            return JSONResponse(
                status_code=500,
                content={
                    "detail": "服务器内部错误",
                    "path": request.url.path,
                },
            )


class SecurityMiddleware(BaseHTTPMiddleware):
    """扫描器拦截：直接拒绝探测路径，不记录 INFO 日志"""

    _scanner_pattern = re.compile(
        r"(\.php$|\.asp$|\.aspx$|\.cgi$|\.jsp$|wp-admin|wp-login|\.env$|vendor/phpunit|adminer|phpmyadmin|actuator/health|geoserver|struts|invoker/|cgi-bin|_ignition|debug/default|jmx-console|web-console)",
        re.IGNORECASE,
    )

    async def dispatch(self, request, call_next):
        if self._scanner_pattern.search(request.url.path):
            from starlette.responses import Response
            return Response(status_code=404, content=b"")
        if request.method not in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
            from starlette.responses import Response
            return Response(status_code=405, content=b"")
        response = await call_next(request)
        # 安全响应头（不影响前端内联脚本，只加强纵深）
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response


class RequestLogMiddleware(BaseHTTPMiddleware):
    """请求访问日志中间件"""

    async def dispatch(self, request: Request, call_next):
        logger.info(f"--> {request.method} {request.url.path}")
        response = await call_next(request)
        logger.info(f"<-- {response.status_code} {request.method} {request.url.path}")
        return response
