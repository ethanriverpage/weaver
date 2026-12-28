"""CardDAV over HTTP. Devices authenticate with per-device app passwords (Basic auth,
`carddav` scope); the WebDAV/CardDAV logic lives in `app.services.carddav`."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from app.api.deps import ServicesDep, require_carddav
from app.services.auth import Principal
from app.services.carddav import DavError, DavResult, error_body

router = APIRouter(tags=["carddav"], dependencies=[Depends(require_carddav)], include_in_schema=False)  # WebDAV methods aren't OpenAPI operations
CardDAVPrincipal = Annotated[Principal, Depends(require_carddav)]

READ_METHODS = ["OPTIONS", "GET", "HEAD", "PROPFIND", "REPORT"]
CARD_WRITES = ["PUT", "DELETE"]  # for devices whose app password allows writes
# Always 403: Weaver's address books and their properties are managed in the console.
WRITE_METHODS = ["MKCOL", "PROPPATCH", "MOVE", "COPY", "POST"]


def _to_response(result: DavResult) -> Response:
    return Response(content=result.body, status_code=result.status, headers=result.headers)


@router.api_route("/.well-known/carddav", methods=["GET", "PROPFIND", "OPTIONS"])
def well_known() -> Response:
    """RFC 6764 service discovery: point clients at the CardDAV root."""
    return Response(status_code=301, headers={"Location": "/carddav/"})


@router.api_route("/carddav", methods=READ_METHODS + CARD_WRITES + WRITE_METHODS)
@router.api_route("/carddav/{path:path}", methods=READ_METHODS + CARD_WRITES + WRITE_METHODS)
async def carddav(request: Request, svc: ServicesDep, principal: CardDAVPrincipal, path: str = "") -> Response:
    method = request.method
    user_agent = request.headers.get("user-agent")
    dav = svc.carddav
    try:
        if method == "OPTIONS":
            return _to_response(dav.options())
        if method in WRITE_METHODS:
            raise DavError(403, "Address books are managed in Weaver's console", precondition="{DAV:}need-privileges")
        if method == "PUT":
            body = await request.body()
            return _to_response(dav.put(path, principal, user_agent, body, if_match=request.headers.get("if-match"), if_none_match=request.headers.get("if-none-match"), content_type=request.headers.get("content-type")))
        if method == "DELETE":
            return _to_response(dav.delete(path, principal, user_agent, if_match=request.headers.get("if-match")))
        if method in ("GET", "HEAD"):
            return _to_response(dav.get(path, principal, user_agent, request.headers.get("if-none-match"), head=method == "HEAD"))
        body = await request.body()
        if method == "PROPFIND":
            return _to_response(dav.propfind(path, principal, user_agent, request.headers.get("depth"), body))
        return _to_response(dav.report(path, principal, user_agent, body))
    except DavError as exc:
        headers = {"Content-Type": "application/xml; charset=utf-8"}
        if exc.status == 405:
            headers["Allow"] = "OPTIONS, GET, HEAD, PROPFIND, REPORT, PUT, DELETE"
        return Response(content=error_body(exc.precondition, str(exc)), status_code=exc.status, headers=headers)
