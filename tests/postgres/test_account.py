"""Settings: profile name, password change, account deletion, and usage."""

import pytest
from api_helpers import processed_document, sign_up
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models import Document, User, Workspace

pytestmark = pytest.mark.postgres
API = "/api/v1"
PASSWORD = "a long api test password"


def csrf(client):
    return {"X-CSRF-Token": client.get(f"{API}/auth/csrf").json()["csrf_token"]}


def sign_in(client, email, password=PASSWORD):
    return client.post(
        f"{API}/auth/login", json={"email": email, "password": password}, headers=csrf(client)
    )


def test_profile_name_is_saved_cleared_and_validated(make_app):
    with TestClient(make_app()) as client:
        sign_up(client, "named@example.com")
        response = client.patch(
            f"{API}/auth/me", headers=csrf(client), json={"display_name": "  Anna Kowalska "}
        )
        assert response.status_code == 200, response.text
        assert response.json()["display_name"] == "Anna Kowalska"
        assert client.get(f"{API}/auth/me").json()["display_name"] == "Anna Kowalska"
        cleared = client.patch(f"{API}/auth/me", headers=csrf(client), json={"display_name": None})
        assert cleared.json()["display_name"] is None
        for body in ({}, {"display_name": "   "}, {"display_name": "x" * 101}, {"email": "a@b.c"}):
            assert (
                client.patch(f"{API}/auth/me", headers=csrf(client), json=body).status_code == 422
            )
        client.cookies.clear()
        assert client.patch(f"{API}/auth/me", json={"display_name": "x"}).status_code == 401


def test_password_change_keeps_this_session_and_signs_out_others(make_app):
    app = make_app()
    with TestClient(app) as client, TestClient(app) as other_device:
        sign_up(client, "changer@example.com")
        assert sign_in(other_device, "changer@example.com").status_code == 200
        wrong = client.post(
            f"{API}/auth/password",
            headers=csrf(client),
            json={"current_password": "not my password", "new_password": "a brand new password"},
        )
        assert wrong.status_code == 400
        assert wrong.json()["error"]["code"] == "incorrect_password"
        short = client.post(
            f"{API}/auth/password",
            headers=csrf(client),
            json={"current_password": PASSWORD, "new_password": "short"},
        )
        assert short.status_code == 422
        changed = client.post(
            f"{API}/auth/password",
            headers=csrf(client),
            json={"current_password": PASSWORD, "new_password": "a brand new password"},
        )
        assert changed.status_code == 204, changed.text
        assert client.get(f"{API}/auth/me").status_code == 200  # This session continues.
        assert other_device.get(f"{API}/auth/me").status_code == 401  # Others are revoked.
        other_device.cookies.clear()
        assert sign_in(other_device, "changer@example.com").status_code == 401
        assert (
            sign_in(other_device, "changer@example.com", "a brand new password").status_code == 200
        )


def test_account_deletion_removes_everything_of_that_user_only(make_app, pg_engine, settings):
    with TestClient(make_app(ai_backend="development_fake")) as client:
        keeper = sign_up(client, "keeper@example.com")
        kept_document = processed_document(client, keeper, marker="kept")
        client.cookies.clear()

        leaver = sign_up(client, "leaver@example.com")
        processed_document(client, leaver, marker="one")
        trashed = processed_document(client, leaver, marker="two")
        client.delete(f"{API}/documents/{trashed}", headers=leaver)
        client.post(f"{API}/folders", headers=leaver, json={"name": "Taxes"})
        conversation = client.post(f"{API}/conversations", headers=leaver, json={}).json()["id"]
        client.post(
            f"{API}/conversations/{conversation}/messages",
            headers=leaver,
            json={"content": "development fake?"},
        )
        assert len(list(settings.storage_path.iterdir())) == 3

        wrong = client.request(
            "DELETE", f"{API}/auth/me", headers=csrf(client), json={"password": "wrong password"}
        )
        assert wrong.status_code == 400 and wrong.json()["error"]["code"] == "incorrect_password"
        deleted = client.request(
            "DELETE", f"{API}/auth/me", headers=csrf(client), json={"password": PASSWORD}
        )
        assert deleted.status_code == 204, deleted.text
        assert client.get(f"{API}/auth/me").status_code == 401
        client.cookies.clear()
        assert sign_in(client, "leaver@example.com").status_code == 401

        with pg_engine.connect() as connection:
            emails = connection.scalars(select(User.email)).all()
            assert emails == ["keeper@example.com"]
            assert connection.scalar(select(func.count()).select_from(Workspace)) == 1
            assert connection.scalars(select(Document.id)).all() == [
                __import__("uuid").UUID(kept_document)
            ]
        # Only the other user's original remains on disk.
        assert len(list(settings.storage_path.iterdir())) == 1
        # The email can be registered again.
        sign_up(client, "leaver@example.com")


def test_usage_counts_archive_and_ai_answers(make_app):
    with TestClient(make_app(ai_backend="development_fake")) as client:
        headers = sign_up(client, "usage@example.com")
        empty = client.get(f"{API}/usage", headers=headers).json()
        assert empty["documents"] == 0 and empty["storage_bytes"] == 0
        assert empty["ai_this_month"]["answers"] == 0
        assert empty["services"] == {"processing": "development_fake", "ai": "development_fake"}

        first = processed_document(client, headers, pages=3, marker="a")
        processed_document(client, headers, pages=2, marker="b")
        client.delete(f"{API}/documents/{first}", headers=headers)
        conversation = client.post(f"{API}/conversations", headers=headers, json={}).json()["id"]
        client.post(
            f"{API}/conversations/{conversation}/messages",
            headers=headers,
            json={"content": "development fake?"},
        )
        usage = client.get(f"{API}/usage", headers=headers).json()
        assert usage["documents"] == 1 and usage["documents_in_trash"] == 1
        assert usage["pages"] == 2  # Trashed documents' pages are not counted.
        assert usage["storage_bytes"] > 0
        ai = usage["ai_this_month"]
        assert ai["answers"] == 1
        assert ai["input_tokens"] is None and ai["cost_usd"] is None  # The fake reports none.

    with TestClient(make_app(fake=False)) as client:
        headers = sign_up(client, "plain@example.com")
        assert client.get(f"{API}/usage", headers=headers).json()["services"] == {
            "processing": "unavailable",
            "ai": "unavailable",
        }


def test_seed_demo_fills_an_account_once(make_app):
    from app.demo_data import DOCUMENTS, FOLDERS
    from app.services.demo_seed import seed_demo_archive
    from app.services.exceptions import NotFound

    with TestClient(make_app()) as client:
        headers = sign_up(client, "seeded@example.com")
        app = client.app

        def seed():
            return client.portal.call(
                seed_demo_archive,
                app.state.session_factory,
                app.state.storage,
                app.state.settings,
                "Seeded@Example.com",
            )

        report = seed()
        assert sorted(report.folders_created) == sorted(p.replace("/", " › ") for p in FOLDERS)
        assert len(report.documents_created) == len(DOCUMENTS)

        items = client.get(f"{API}/folders", headers=headers).json()["items"]
        by_id = {f["id"]: f for f in items}

        def path(folder):
            parent = by_id.get(folder["parent_id"])
            return f"{path(parent)}/{folder['name']}" if parent else folder["name"]

        folders = {path(f): f for f in items}
        assert {name: f["color"] for name, f in folders.items()} == FOLDERS
        assert folders["Car"]["folder_count"] == 2
        assert folders["Car"]["document_count"] == 0
        assert folders["Car/Insurance"]["document_count"] == 2
        listed = client.get(f"{API}/documents", headers=headers, params={"limit": 100}).json()
        trashed = sum(doc.trashed for doc in DOCUMENTS)
        assert listed["total"] == len(DOCUMENTS) - trashed
        assert all(item["status"] == "completed" for item in listed["items"])
        trash = client.get(f"{API}/documents", headers=headers, params={"in_trash": True}).json()
        assert trash["total"] == trashed
        hits = client.get(f"{API}/search", headers=headers, params={"q": "nordwave"}).json()
        assert {item["document_title"] for item in hits["items"]} >= {"Car insurance renewal 2026"}
        jobs = client.get(f"{API}/jobs", headers=headers, params={"limit": 100}).json()["items"]
        assert {job["processing_mode"] for job in jobs} == {"development_fake"}

        # An older seed left documents in the parent folder: seeding again moves them down.
        policy = next(i for i in listed["items"] if i["title"] == "Car insurance renewal 2026")
        moved = client.patch(
            f"{API}/documents/{policy['id']}",
            headers=headers,
            json={"folder_id": folders["Car"]["id"]},
        )
        assert moved.status_code == 200

        again = seed()
        assert again.folders_created == [] and again.documents_created == []
        assert len(again.documents_skipped) == len(DOCUMENTS)
        policy = client.get(f"{API}/documents/{policy['id']}", headers=headers).json()
        assert policy["folder_id"] == folders["Car/Insurance"]["id"]

        with pytest.raises(NotFound):
            client.portal.call(
                seed_demo_archive,
                app.state.session_factory,
                app.state.storage,
                app.state.settings,
                "nobody@example.com",
            )
