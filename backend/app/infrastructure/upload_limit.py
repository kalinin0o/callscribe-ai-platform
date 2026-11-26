from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse


class UploadLimitMiddleware:
    """Bound multipart bodies before Starlette can spool an unbounded upload to disk."""
    def __init__(self, app, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        parts = scope.get("path", "").strip("/").split("/")
        if scope["type"] != "http" or scope.get("method") != "POST" or not (
            parts and parts[0] == "workspaces" and (
                (len(parts) == 3 and parts[2] == "files")
                or (len(parts) == 5 and parts[2] == "knowledge-bases" and parts[4] == "documents")
            )
        ):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        try:
            oversized = int(headers.get(b"content-length", b"0")) > self.max_bytes
        except ValueError:
            oversized = False
        if oversized:
            return await JSONResponse(status_code=413, content={"detail": "Превышен размер загрузки"})(scope, receive, send)
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > self.max_bytes:
                raise HTTPException(413, "Превышен размер загрузки")
            return message
        await self.app(scope, limited_receive, send)
