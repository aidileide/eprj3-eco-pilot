"""Studio 静态文件校验与大响应压缩。工程数据不进入静态缓存。"""

import hashlib
import re
from pathlib import Path

from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Receive, Scope, Send


def _accepts_gzip(headers: Headers) -> bool:
    # Starlette 默认只检查子串，需区分 gzip;q=0、大小写和非 gzip 的编码名。
    for line in headers.getlist("accept-encoding"):
        for item in line.split(","):
            match = re.fullmatch(r"gzip(?:\s*;\s*q\s*=\s*(0(?:\.\d{0,3})?|1(?:\.0{0,3})?))?",
                                 item.strip(), re.IGNORECASE)
            if match and float(match[1] or 1) > 0:
                return True
    return False


class StudioGZipMiddleware(GZipMiddleware):
    """只压缩图纸查看器、页面资源和工程概览，不接管 SSE、归档和模型接口。"""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (scope["type"] != "http" or scope["method"] != "GET" or
                not (path in {"/", "/api/project/overview", "/vendor/easyeda-viewer.html"}
                     or path.startswith("/studio/"))):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        gzip = _accepts_gzip(headers)
        if gzip != ("gzip" in headers.get("accept-encoding", "")):
            scope = dict(scope)
            MutableHeaders(scope=scope)["accept-encoding"] = "gzip" if gzip else "identity"
        await super().__call__(scope, receive, send)


def studio_asset_response(request: Request, path: Path, media_type: str) -> Response:
    """按文件内容验证浏览器缓存。弱校验标签允许 gzip 和原文共享同一版本。"""
    data = path.read_bytes()
    tag = '"' + hashlib.sha256(data).hexdigest() + '"'
    headers = {"Cache-Control": "no-cache", "ETag": "W/" + tag}
    for line in request.headers.getlist("if-none-match"):
        if any(value.strip().removeprefix("W/") in (tag, "*") for value in line.split(",")):
            return Response(status_code=304, headers={**headers, "Vary": "Accept-Encoding"})
    return Response(content=data, media_type=media_type, headers=headers)
