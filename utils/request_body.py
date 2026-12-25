"""Reading what somebody sends to the web server without trusting its size."""

from fastapi import HTTPException, Request


async def read_body(request: Request, limit: int) -> bytes:
    """The body of a request, refused as soon as it is known to be longer than ``limit``.

    Starlette's own ``request.body()`` keeps all of it in memory first, whoever sends it.
    """
    declared = request.headers.get("content-length", "")
    if declared.isdecimal() and int(declared) > limit:
        raise HTTPException(status_code=413, detail="Request is too large")
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > limit:
            raise HTTPException(status_code=413, detail="Request is too large")
    return bytes(body)
