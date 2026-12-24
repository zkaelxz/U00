"""The If-None-Match 304 for answers that carry an ETag, which Starlette's FileResponse sets but never answers 304 for itself."""
from fastapi import Request
from fastapi.responses import Response


def _etag_matches(header: str, etag: str) -> bool:
    for tag in header.split(","):
        tag = tag.strip()
        if tag == "*" or tag.removeprefix("W/") == etag:
            return True
    return False


def or_not_modified(request: Request, resp: Response, cache_control: str) -> Response:
    """`resp`, or a bodiless 304 when the browser already holds this version of it."""
    inm = request.headers.get("if-none-match")
    if inm and _etag_matches(inm, resp.headers["etag"]):
        # Only a file has a Last-Modified.
        dated = {"Last-Modified": resp.headers["last-modified"]} if "last-modified" in resp.headers else {}
        return Response(status_code=304, headers={
            "ETag": resp.headers["etag"], **dated,
            "Cache-Control": cache_control, "X-Content-Type-Options": "nosniff"})
    return resp
