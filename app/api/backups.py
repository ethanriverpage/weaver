"""Backups and the full Weaver export. Admin only."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse

from app.api.deps import ServicesDep, require_admin
from app.services.backups import BackupList

router = APIRouter(tags=["backups"], dependencies=[Depends(require_admin)])


@router.get("/admin/backups", response_model=BackupList)
def list_backups(svc: ServicesDep) -> BackupList:
    """The nightly database dumps in the backup volume, newest first (needs WEAVER_BACKUP_DIR)."""
    return svc.backups.list()


@router.get("/admin/backups/{name}", response_class=FileResponse, responses={200: {"content": {"application/octet-stream": {}}}, 404: {"description": "No such backup"}})
def download_backup(name: str, svc: ServicesDep) -> FileResponse:
    """One dump file, to restore with `pg_restore` (docs/Deployment.md)."""
    try:
        path = svc.backups.path(name)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="No such backup") from exc
    return FileResponse(path, media_type="application/octet-stream", filename=path.name)


@router.get("/export/weaver", response_class=Response, responses={200: {"content": {"application/json": {}}, "description": "The whole Weaver, as one JSON document"}})
def export_weaver(svc: ServicesDep) -> Response:
    """Everything as JSON, including what no vCard carries: interactions, journal entries,
    reminders, relationship links, keep in touch, archive state, merge history and settings.
    Secrets (accounts, tokens, app passwords, webhook secrets) are left out."""
    body = json.dumps(svc.backups.export(), ensure_ascii=False, indent=1)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return Response(content=body, media_type="application/json", headers={"Content-Disposition": f'attachment; filename="weaver-export-{stamp}.json"'})
