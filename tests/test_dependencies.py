from typing import Annotated

from fastapi import Depends
from fastapi.testclient import TestClient

from app.api.dependencies import get_ai, get_queue, get_storage
from app.core.database import get_session
from app.main import create_app


def test_ports_are_injected_without_starting_integrations(settings):
    storage, queue, ai = object(), object(), object()
    app = create_app(settings, storage=storage, queue=queue, ai=ai)

    @app.get("/_test/ports")
    async def ports(
        s: Annotated[object, Depends(get_storage)],
        q: Annotated[object, Depends(get_queue)],
        a: Annotated[object, Depends(get_ai)],
    ):
        assert s is storage and q is queue and a is ai
        return {"injected": True}

    with TestClient(app) as client:
        assert client.get("/_test/ports").json() == {"injected": True}


def test_session_dependency_closes_without_implicit_commit(app):
    class Session:
        closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self.closed = True

    session = Session()

    @app.post("/_test/transaction")
    async def fail(value: Annotated[object, Depends(get_session)]):
        assert value is session
        raise RuntimeError("rollback")

    with TestClient(app) as client:
        app.state.session_factory = lambda: session
        assert client.post("/_test/transaction").status_code == 500
    assert session.closed
