"""Bound upload bytes while receiving, before multipart parsing spools files."""
from fastapi import HTTPException
from starlette.formparsers import MultiPartException
from starlette.responses import JSONResponse

MAX_REQUEST_BYTES = 20 * 1024 * 1024  # Two 8 MB originals plus multipart metadata.


class RequestBodyLimitMiddleware:
    def __init__(self, app, max_bytes=MAX_REQUEST_BYTES, route_limits=None):
        self.app = app
        self.max_bytes = max_bytes
        self.route_limits = route_limits or {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") not in {"POST", "PUT", "PATCH"}:
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        limit = self.route_limits.get(scope.get("path"), self.max_bytes)
        detail = f"请求总大小不能超过 {limit // (1024 * 1024)} MB" if limit >= 1024 * 1024 else f"请求总大小不能超过 {limit} bytes"
        async def reject():
            response = JSONResponse({"error": {"code": "PAYLOAD_TOO_LARGE", "message": detail},
                "requestId": scope.get("state", {}).get("request_id")}, status_code=413)
            return await response(scope, receive, send)
        length = headers.get(b"content-length", b"")
        if length.isdigit() and int(length) > limit:
            return await reject()
        received = 0
        exceeded = False
        async def limited_receive():
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True
                    # Starlette only closes partially spooled files for this exception.
                    if headers.get(b"content-type", b"").split(b";", 1)[0].strip().lower() == b"multipart/form-data":
                        raise MultiPartException(detail)
                    raise HTTPException(413, detail)
            return message
        async def limited_send(message):
            if exceeded:
                if message["type"] == "http.response.start":
                    await reject()
                return
            await send(message)
        await self.app(scope, limited_receive, limited_send)
