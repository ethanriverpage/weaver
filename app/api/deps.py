from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request

from app.core.container import Services
from app.services.auth import Principal


def get_services(request: Request) -> Services:
    return request.app.state.services


ServicesDep = Annotated[Services, Depends(get_services)]


def _scope_guard(scope: str) -> Callable[[Request], Principal]:
    def guard(request: Request) -> Principal:
        return get_services(request).auth.require(request, scope)

    guard.__name__ = f"require_{scope}"
    return guard


# Module-level singletons: FastAPI caches a dependency per request by identity, so a router-level
# guard and a handler parameter using the same guard run the check once.
require_read = _scope_guard("read")
require_write = _scope_guard("write")
require_admin = _scope_guard("admin")
require_carddav = _scope_guard("carddav")

ReadPrincipal = Annotated[Principal, Depends(require_read)]
WritePrincipal = Annotated[Principal, Depends(require_write)]
AdminPrincipal = Annotated[Principal, Depends(require_admin)]
