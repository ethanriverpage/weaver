from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

router = APIRouter(include_in_schema=False)
FRONTEND_DIST = Path(__file__).resolve().parents[1] / 'frontend' / 'dist'


def _index() -> Path:
    return FRONTEND_DIST / 'index.html'


@router.get('/')
def root() -> RedirectResponse:
    """The bare address opens the console (the API and CardDAV live under their own paths)."""
    return RedirectResponse('/console', status_code=307)


@router.get('/console', response_class=HTMLResponse)
def console_root():
    if not _index().exists():
        return HTMLResponse('<h1>Weaver console is not built yet.</h1><p>Run the frontend build before opening /console.</p>', status_code=503)
    return FileResponse(_index())


@router.get('/console/{path:path}')
def console_assets(path: str):
    target = _static_file(path)
    if target is not None:
        return FileResponse(target)
    if _index().exists():
        return FileResponse(_index())  # client-side route (deep link): let the SPA handle it
    raise HTTPException(status_code=404, detail='Console asset not found')


def _static_file(path: str) -> Path | None:
    """The built file `path` names, or None. Never a file outside FRONTEND_DIST.

    `path` arrives percent-decoded, so `..%2F` and `%2e%2e/` become `../` here even though the
    raw URL had no dot segments for a proxy or client to normalize. Resolve and confine it.
    """
    root = FRONTEND_DIST.resolve()
    try:
        target = (root / path).resolve()
    except (OSError, ValueError):  # e.g. an embedded NUL byte
        return None
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target
