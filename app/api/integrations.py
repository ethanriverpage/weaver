"""Connecting integration accounts: Microsoft sign-in for Graph sync, Google sign-in for People sync.

`connect` needs an operator (admin scope); it sends the browser to Microsoft. `callback` is
public: Microsoft redirects back cross-site, so the SameSite=Strict session cookie isn't sent.
It is authorized by its single-use `state`, which only `connect` can create.
"""

from __future__ import annotations

from html import escape
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse

from app.api.deps import AdminPrincipal, ServicesDep, require_admin
from app.schemas.contact import AccountView
from app.services.google_auth import GoogleAuthError
from app.services.microsoft_auth import MicrosoftAuthError

router = APIRouter(prefix="/integrations/microsoft", tags=["integrations"], dependencies=[Depends(require_admin)])
callback_router = APIRouter(prefix="/integrations/microsoft", tags=["integrations"])


@router.get("/connect", response_class=RedirectResponse, status_code=303)
def connect_microsoft(svc: ServicesDep, principal: AdminPrincipal, tenant: str | None = Query(default=None, description="A tenant id or domain, `organizations` (any work account) or `consumers`; default WEAVER_MS_TENANT"), calendar: bool = Query(default=False, description="Also ask for Calendars.Read, for an Outlook calendar job")) -> RedirectResponse:
    """Sign in to a Microsoft mailbox. Each mailbox becomes one Weaver account (use its account_id in a sync job)."""
    try:
        return RedirectResponse(svc.microsoft_auth.start(tenant=tenant, actor=principal.username, calendar=calendar), status_code=303)
    except MicrosoftAuthError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/accounts/{account_id}/disconnect", response_model=AccountView)
def disconnect_microsoft(account_id: str, svc: ServicesDep) -> AccountView:
    """Forget the mailbox's refresh token; its sync jobs fail until it's connected again."""
    account = svc.store.get_account(account_id)
    if account is None or account.provider != "microsoft":
        raise HTTPException(status_code=404, detail="Microsoft account not found")
    return AccountView.of(svc.microsoft_auth.disconnect(account))


@callback_router.get("/callback", response_class=HTMLResponse)
def microsoft_callback(svc: ServicesDep, code: str | None = None, state: str | None = None, error: str | None = None, error_description: str | None = None) -> HTMLResponse:
    if error:
        return _page("Microsoft sign-in didn't complete", f"{error}: {(error_description or '').splitlines()[0] if error_description else ''}", 400)
    if not code or not state:
        return _page("Microsoft sign-in didn't complete", "The response from Microsoft had no code.", 400)
    try:
        account = svc.microsoft_auth.complete(code, state)
    except MicrosoftAuthError as exc:
        return _page("Microsoft sign-in didn't complete", str(exc), 400)
    return _page("Connected", f"{account.username} is connected (account id {account.account_id}). Taking you back to Weaver…", 200, back=_back_to_console("microsoft", account.account_id))


CONSOLE_INTEGRATIONS = "/console/integrations"


def _back_to_console(provider: str, account_id: str) -> str:
    return f"{CONSOLE_INTEGRATIONS}?{urlencode({'connected': provider, 'account': account_id})}"


def _page(title: str, message: str, status: int, back: str = CONSOLE_INTEGRATIONS) -> HTMLResponse:
    """The page the provider redirects to. It returns to the console with a same-origin meta refresh rather than a 303:
    a redirect continues the provider's cross-site navigation, so the SameSite=Strict session cookie wouldn't be sent
    and the console would ask you to sign in again. Errors stay on the page, with a link back."""
    refresh = f"<meta http-equiv=refresh content='1;url={escape(back)}'>" if status < 400 else ""
    body = (f"<!doctype html><meta charset=utf-8>{refresh}<title>Weaver: {escape(title)}</title>"
            f"<body style='font-family:system-ui;margin:3rem;max-width:40rem'><h1>{escape(title)}</h1><p>{escape(message)}</p>"
            f"<p><a href='{escape(back)}'>Back to Weaver</a></p>")
    return HTMLResponse(body, status_code=status)


# ---------------------------------------------------------------------- Google

google_router = APIRouter(prefix="/integrations/google", tags=["integrations"], dependencies=[Depends(require_admin)])
google_callback_router = APIRouter(prefix="/integrations/google", tags=["integrations"])


@google_router.get("/connect", response_class=RedirectResponse, status_code=303)
def connect_google(svc: ServicesDep, principal: AdminPrincipal) -> RedirectResponse:
    """Sign in to a Google account. Each becomes one Weaver account (use its account_id in a google_people sync job)."""
    try:
        return RedirectResponse(svc.google_auth.start(actor=principal.username), status_code=303)
    except GoogleAuthError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@google_router.post("/accounts/{account_id}/disconnect", response_model=AccountView)
def disconnect_google(account_id: str, svc: ServicesDep) -> AccountView:
    """Revoke Weaver's access at Google and forget the refresh token; its sync jobs fail until it's connected again."""
    account = svc.store.get_account(account_id)
    if account is None or account.provider != "google":
        raise HTTPException(status_code=404, detail="Google account not found")
    return AccountView.of(svc.google_auth.disconnect(account))


@google_callback_router.get("/callback", response_class=HTMLResponse)
def google_callback(svc: ServicesDep, code: str | None = None, state: str | None = None, error: str | None = None) -> HTMLResponse:
    if error:
        return _page("Google sign-in didn't complete", error, 400)
    if not code or not state:
        return _page("Google sign-in didn't complete", "The response from Google had no code.", 400)
    try:
        account = svc.google_auth.complete(code, state)
    except GoogleAuthError as exc:
        return _page("Google sign-in didn't complete", str(exc), 400)
    return _page("Connected", f"{account.username} is connected (account id {account.account_id}). Taking you back to Weaver…", 200, back=_back_to_console("google", account.account_id))
