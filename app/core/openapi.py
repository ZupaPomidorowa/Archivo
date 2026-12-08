from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app.api.contracts import router as contract_router

CONTRACT_NOTICE = """
All operations listed here are `implemented` (see `x-implementation-status`). Future
contracts can be published in advance as **[Planned]** operations: those are documented but
**not mounted**, so calling them returns 404.

Protected operations require the `ocr_session` cookie. Workspace-scoped operations also
require `X-Workspace-ID`; the server must verify membership. State-changing operations require
`X-CSRF-Token`, obtained from `/api/v1/auth/csrf` with the same cookies. Refresh it after login.
"""


def configure_openapi(app: FastAPI) -> None:
    """Generate one contract from FastAPI declarations, without exposing unfinished handlers."""
    app.description += "\n" + CONTRACT_NOTICE

    def openapi() -> dict:
        if app.openapi_schema is None:
            schema = get_openapi(
                title=app.title,
                version=app.version,
                openapi_version=app.openapi_version,
                description=app.description,
                routes=[*app.routes, *contract_router.routes],
                separate_input_output_schemas=app.separate_input_output_schemas,
            )
            for path in schema["paths"].values():
                for operation in path.values():
                    operation.setdefault("x-implementation-status", "implemented")
                    for response in operation["responses"].values():
                        response.setdefault("headers", {})["X-Request-ID"] = {
                            "description": "Server-generated ID for support and log correlation.",
                            "schema": {"type": "string"},
                        }
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi
