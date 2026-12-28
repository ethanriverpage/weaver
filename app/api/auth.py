from __future__ import annotations

import html

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from app.api.deps import ReadPrincipal, ServicesDep
from app.schemas.api import SessionInfo, SignedOut, SignInMethods
from app.schemas.auth import LoginRequest
from app.services.auth import SESSION_COOKIE
from app.services.oidc import OIDCError, safe_next

router = APIRouter(prefix="/auth", tags=["auth"])


def _session_payload(svc: ServicesDep, username: str, scopes, csrf_token: str | None) -> dict:
    return {"username": username, "scopes": sorted(scopes), "csrf_token": csrf_token, "environment": svc.settings.environment, "tenant": svc.settings.weaver_tenant_slug}


@router.post("/login", response_model=SessionInfo)
def login(body: LoginRequest, request: Request, response: Response, svc: ServicesDep) -> dict:
    raw_session_id, session = svc.auth.login(body.username, body.password, ip=request.client.host if request.client else None, user_agent=request.headers.get("user-agent"))
    response.set_cookie(SESSION_COOKIE, raw_session_id, max_age=svc.settings.session_ttl_hours * 3600, httponly=True, secure=svc.settings.cookie_secure, samesite="strict", path="/")
    account = svc.store.get_account(session.account_id)
    return _session_payload(svc, account.username if account else body.username, account.scopes if account else [], session.csrf_token)


@router.post("/logout", response_model=SignedOut)
def logout(principal: ReadPrincipal, request: Request, response: Response, svc: ServicesDep) -> dict:
    svc.auth.logout(principal, ip=request.client.host if request.client else None)
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, secure=svc.settings.cookie_secure, samesite="strict")
    return {"status": "signed_out"}


@router.get("/session", response_model=SessionInfo)
def current_session(principal: ReadPrincipal, svc: ServicesDep) -> dict:
    return _session_payload(svc, principal.username, principal.scopes, principal.session.csrf_token if principal.session else None) | {"via": principal.via}


# ---------------------------------------------------------------- single sign-on


@router.get("/methods", response_model=SignInMethods)
def sign_in_methods(svc: ServicesDep) -> SignInMethods:
    """How the console can sign in. Public: the sign-in page asks before anyone is signed in."""
    return SignInMethods(password=svc.settings.password_login_enabled, sso=svc.settings.oidc_name if svc.oidc.configured else None)


@router.get("/oidc/start", response_class=RedirectResponse, status_code=303, responses={303: {"description": "To the provider's sign-in page"}})
def oidc_start(request: Request, svc: ServicesDep, next: str | None = Query(default=None, description="A path on this site to open afterwards")) -> Response:
    try:
        return RedirectResponse(svc.oidc.start(next_path=next or "/console"), status_code=303)
    except OIDCError as exc:
        svc.auth.sso_failure(exc.reason, ip=request.client.host if request.client else None)
        return _sso_page(str(exc), status=503 if exc.reason in ("provider_unreachable", "not_configured", "bad_discovery") else 400)


@router.get("/oidc/callback", response_class=HTMLResponse, responses={200: {"description": "Signed in: the page moves on to the console"}})
def oidc_callback(request: Request, svc: ServicesDep, code: str | None = None, state: str | None = None, error: str | None = None) -> Response:
    """The provider sends the browser back here. Authorized only by `state` (single use)."""
    ip = request.client.host if request.client else None
    if error or not code or not state:
        svc.auth.sso_failure(f"provider:{error}" if error else "missing_code", ip=ip)
        return _sso_page("The sign-in was cancelled or refused by the provider.", status=400)
    try:
        identity, next_path = svc.oidc.complete(code, state)
    except OIDCError as exc:
        svc.auth.sso_failure(exc.reason, ip=ip)
        return _sso_page(str(exc), status=403 if exc.reason == "not_allowed" else 400)
    raw_session_id, _ = svc.auth.login_sso(identity, ip=ip, user_agent=request.headers.get("user-agent"))
    # The session cookie is SameSite=Strict, and this request started on the provider's site, so
    # the browser wouldn't send it on a redirect from here. A same-site page that moves on does.
    response = _sso_page(None, next_path=safe_next(next_path))
    response.set_cookie(SESSION_COOKIE, raw_session_id, max_age=svc.settings.session_ttl_hours * 3600, httponly=True, secure=svc.settings.cookie_secure, samesite="strict", path="/")
    return response


def _sso_page(message: str | None, *, next_path: str = "/console", status: int = 200) -> HTMLResponse:
    target = html.escape(next_path, quote=True)
    if message is None:
        body = f'<meta http-equiv="refresh" content="0;url={target}"><title>Signed in</title><p>Signed in. <a href="{target}">Open Weaver</a></p>'
    else:
        body = f'<title>Sign-in failed</title><h1>Couldn\'t sign in</h1><p>{html.escape(message)}</p><p><a href="/console">Back to sign in</a></p>'
    return HTMLResponse(f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="referrer" content="no-referrer">{body}</html>', status_code=status, headers={"Cache-Control": "no-store"})
