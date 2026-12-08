"""Contract helpers: shared error documentation, examples, and planned-route declarations.

Steps 1–12 implemented every route that was declared here in advance. To document a future
endpoint before it exists, declare it with ``planned_router``/``contract_only`` in a module
of this package and include it below; it is then marked "[Planned]" and not mounted.
"""

from fastapi import APIRouter
from fastapi.routing import APIRoute

PLANNED_GROUPS: tuple[APIRouter, ...] = ()

router = APIRouter(prefix="/api/v1")
for group in PLANNED_GROUPS:
    for route in group.routes:
        if isinstance(route, APIRoute):
            route.summary = f"[Planned] {route.summary}"
            route.openapi_extra = {
                **(route.openapi_extra or {}),
                "x-implementation-status": "planned",
            }
    router.include_router(group)
