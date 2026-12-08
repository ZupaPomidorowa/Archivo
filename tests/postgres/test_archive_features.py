"""Steps 9–12 through the HTTP API: corrections, search, organization, trash, AI, chat."""

from uuid import UUID, uuid4

import pytest
from api_helpers import make_pdf, processed_document, sign_up, upload
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select, text, update

from app.models import ChatMessage, Document
from app.repositories.processing import ProcessingRepository
from app.services.exceptions import IntegrationUnavailable
from app.services.ports import AIAnswer, SourcePage
from app.services.trash import TrashPurgeService

pytestmark = pytest.mark.postgres
API = "/api/v1"


def search(client, headers, q, **params):
    response = client.get(f"{API}/search", headers=headers, params={"q": q, **params})
    assert response.status_code == 200, response.text
    return response.json()


def correct(client, headers, document_id, page, value, revision):
    return client.patch(
        f"{API}/documents/{document_id}/pages/{page}",
        headers=headers,
        json={"corrected_text": value, "expected_revision": revision},
    )


def test_corrections_update_search_and_reject_stale_revisions(make_app):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "editor@example.com")
        document_id = processed_document(client, headers, filename="Faktura.pdf")

        found = search(client, headers, "development fake")
        assert found["total"] == 2
        assert {item["page_number"] for item in found["items"]} == {1, 2}
        first = found["items"][0]
        assert first["document_title"] == "Faktura.pdf"
        assert "<" not in first["snippet"] and "fake" in first["snippet"].lower()

        saved = correct(client, headers, document_id, 1, "Rechnung Zażółć invoice 4711", 1)
        assert saved.status_code == 200, saved.text
        page = saved.json()
        assert page["revision"] == 2 and page["effective_text"].startswith("Rechnung")
        assert page["ocr_text"].startswith("DEVELOPMENT FAKE")  # OCR output is preserved.

        stale = correct(client, headers, document_id, 1, "lost update", 1)
        assert stale.status_code == 409

        assert [i["page_number"] for i in search(client, headers, "4711")["items"]] == [1]
        assert search(client, headers, "ZAŻÓŁĆ")["total"] == 1  # Case-insensitive words.
        assert search(client, headers, "zazolc")["total"] == 0  # No diacritic folding.
        assert search(client, headers, "rechnung 4711")["total"] == 1  # All words must match.
        assert search(client, headers, "rech 471")["total"] == 1  # Word prefixes match.
        assert search(client, headers, "rech 999")["total"] == 0
        assert search(client, headers, "rechnung 9999")["total"] == 0
        assert search(client, headers, "development")["total"] == 1  # Page 1 no longer OCR.

        assert correct(client, headers, document_id, 1, "", 2).json()["effective_text"] == ""
        assert search(client, headers, "4711")["total"] == 0
        restored = correct(client, headers, document_id, 1, None, 3).json()
        assert restored["corrected_text"] is None and restored["revision"] == 4
        assert search(client, headers, "development")["total"] == 2

        assert correct(client, headers, document_id, 9, "x", 1).status_code == 404


def test_searchable_pdf_download_and_outdated_flag(make_app, pg_engine, settings):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "pdf@example.com")
        document_id = processed_document(client, headers)
        url = f"{API}/documents/{document_id}/searchable-pdf"
        missing = client.get(url, headers=headers)
        assert missing.status_code == 409
        assert missing.json()["error"]["code"] == "artifact_unavailable"

        # Simulate the worker storing a generated PDF through the storage service.
        stored = client.app.state.storage.save(
            __import__("io").BytesIO(b"%PDF-1.4 searchable"), max_bytes=1024
        )
        with pg_engine.begin() as connection:
            connection.execute(
                update(Document)
                .where(Document.id == UUID(document_id))
                .values(searchable_pdf_storage_key=stored.key)
            )
        document = client.get(f"{API}/documents/{document_id}", headers=headers).json()
        assert document["searchable_pdf_available"] is True
        assert document["searchable_pdf_outdated"] is False
        download = client.get(url, headers=headers)
        assert download.status_code == 200 and download.content == b"%PDF-1.4 searchable"
        assert download.headers["content-type"] == "application/pdf"
        assert "(searchable).pdf" in download.headers["content-disposition"]

        correct(client, headers, document_id, 2, "fixed text", 1)
        listed = client.get(f"{API}/documents", headers=headers).json()["items"][0]
        assert listed["searchable_pdf_outdated"] is True


def test_folders_tags_and_document_updates_stay_in_the_workspace(make_app):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "organizer@example.com")
        document_id = processed_document(client, headers, marker="org")

        folder = client.post(f"{API}/folders", headers=headers, json={"name": "Car"})
        assert folder.status_code == 201, folder.text
        folder_id = folder.json()["id"]
        duplicate = client.post(f"{API}/folders", headers=headers, json={"name": "  car "})
        assert duplicate.status_code == 409
        renamed = client.patch(f"{API}/folders/{folder_id}", headers=headers, json={"name": "Auto"})
        assert renamed.json()["name"] == "Auto"
        tag_id = client.post(f"{API}/tags", headers=headers, json={"name": "insurance"}).json()[
            "id"
        ]
        other_tag = client.post(f"{API}/tags", headers=headers, json={"name": "2026"}).json()["id"]
        assert client.get(f"{API}/tags", headers=headers).json()["total"] == 2

        changes = {
            "title": "Car insurance renewal",
            "document_date": "2026-01-14",
            "document_type": "Insurance policy",
            "folder_id": folder_id,
            "tag_ids": [tag_id, other_tag],
            "metadata": {
                "dates": ["2026-02-01"],
                "amounts": [{"value": "1842.00", "currency": "PLN"}],
                "senders": ["Nordwave Insurance"],
            },
        }
        updated = client.patch(f"{API}/documents/{document_id}", headers=headers, json=changes)
        assert updated.status_code == 200, updated.text
        body = updated.json()
        assert body["title"] == "Car insurance renewal" and body["folder_id"] == folder_id
        assert sorted(body["tag_ids"]) == sorted([tag_id, other_tag])
        assert body["metadata"]["senders"] == ["Nordwave Insurance"]

        def listed(**params):
            response = client.get(f"{API}/documents", headers=headers, params=params)
            return [item["id"] for item in response.json()["items"]]

        assert listed(folder_id=folder_id) == [document_id]
        assert listed(tag_ids=[tag_id, other_tag]) == [document_id]
        assert listed(document_type="Insurance policy") == [document_id]
        assert listed(document_date_from="2026-01-14", document_date_to="2026-01-14") == [
            document_id
        ]
        assert listed(document_date_from="2026-01-15") == []
        assert search(client, headers, "development", folder_id=folder_id)["total"] == 2
        assert search(client, headers, "development", folder_id=str(uuid4()))["total"] == 0

        # Partial update: only the title changes; null clears; empty patches are rejected.
        partial = client.patch(
            f"{API}/documents/{document_id}", headers=headers, json={"title": None}
        )
        assert partial.json()["title"] is None and partial.json()["folder_id"] == folder_id
        empty = client.patch(f"{API}/documents/{document_id}", headers=headers, json={})
        assert empty.status_code == 422

        # References from another workspace are field errors, never cross-workspace links.
        client.cookies.clear()
        stranger = sign_up(client, "stranger@example.com")
        foreign = client.post(f"{API}/folders", headers=stranger, json={"name": "Mine"}).json()
        foreign_tag = client.post(f"{API}/tags", headers=stranger, json={"name": "x"}).json()
        assert (
            client.patch(
                f"{API}/folders/{folder_id}", headers=stranger, json={"name": "x"}
            ).status_code
            == 404
        )
        client.cookies.clear()
        sign_in = {"email": "organizer@example.com", "password": "a long api test password"}
        csrf = client.get(f"{API}/auth/csrf").json()["csrf_token"]
        client.post(f"{API}/auth/login", json=sign_in, headers={"X-CSRF-Token": csrf})
        headers["X-CSRF-Token"] = client.get(f"{API}/auth/csrf").json()["csrf_token"]
        bad = client.patch(
            f"{API}/documents/{document_id}", headers=headers, json={"folder_id": foreign["id"]}
        )
        assert bad.status_code == 422
        assert bad.json()["error"]["details"][0]["location"] == ["body", "folder_id"]
        bad_tag = client.patch(
            f"{API}/documents/{document_id}", headers=headers, json={"tag_ids": [foreign_tag["id"]]}
        )
        assert bad_tag.status_code == 422

        # Deleting a folder keeps its documents; deleting a tag removes only assignments.
        assert client.delete(f"{API}/folders/{folder_id}", headers=headers).status_code == 204
        assert client.delete(f"{API}/tags/{tag_id}", headers=headers).status_code == 204
        after = client.get(f"{API}/documents/{document_id}", headers=headers).json()
        assert after["folder_id"] is None and after["tag_ids"] == [other_tag]


def test_trash_restore_window_purge_and_delete_forever(make_app, pg_engine, settings):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "trash@example.com")
        content = make_pdf(marker="trash-me")
        accepted = upload(client, headers, content)
        document_id = accepted.json()["document_id"]
        processed_document(client, headers, marker="keep")
        url = f"{API}/documents/{document_id}"

        assert client.delete(url, headers=headers).status_code == 204
        assert client.delete(url, headers=headers).status_code == 204  # Idempotent.
        assert client.get(url, headers=headers).status_code == 404
        assert client.get(f"{url}/original", headers=headers).status_code == 404
        active = client.get(f"{API}/documents", headers=headers).json()
        assert document_id not in [item["id"] for item in active["items"]]
        trash = client.get(f"{API}/documents", headers=headers, params={"in_trash": True}).json()
        trashed = trash["items"][0]
        assert trashed["id"] == document_id and trashed["restore_until"] is not None
        assert all(
            item["document_id"] != document_id for item in search(client, headers, "fake")["items"]
        )

        restored = client.post(f"{url}/restore", headers=headers)
        assert restored.status_code == 200 and restored.json()["deleted_at"] is None
        assert client.post(f"{url}/restore", headers=headers).status_code == 200  # Not in trash.

        # Controlled time: the window ends exactly at restore_until (database clock).
        client.delete(url, headers=headers)
        with pg_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE documents SET deleted_at = now() - interval '720 hours', "
                    "restore_until = now() WHERE id = :id"
                ),
                {"id": document_id},
            )
        expired = client.post(f"{url}/restore", headers=headers)
        assert expired.status_code == 409
        assert expired.json()["error"]["code"] == "restore_window_expired"

        with pg_engine.connect() as connection:
            key = connection.scalar(
                select(Document.original_storage_key).where(Document.id == UUID(document_id))
            )
        assert (settings.storage_path / key).exists()
        purge = TrashPurgeService(client.app.state.session_factory, client.app.state.storage)
        assert client.portal.call(purge.purge_all_expired) == 1
        assert not (settings.storage_path / key).exists()
        assert client.post(f"{url}/restore", headers=headers).status_code == 404
        # Permanent deletion releases the content hash for a new upload.
        assert upload(client, headers, content).status_code == 202

        keep = client.get(f"{API}/documents", headers=headers).json()["items"]
        keep_id = next(item["id"] for item in keep if item["id"] != document_id)
        forever = f"{API}/trash/{keep_id}"
        not_trashed = client.delete(forever, headers=headers)
        assert not_trashed.status_code == 409
        assert not_trashed.json()["error"]["code"] == "not_in_trash"
        client.delete(f"{API}/documents/{keep_id}", headers=headers)
        assert client.delete(forever, headers=headers).status_code == 204
        assert client.delete(forever, headers=headers).status_code == 404

        for item in client.get(f"{API}/documents", headers=headers).json()["items"]:
            client.delete(f"{API}/documents/{item['id']}", headers=headers)
        emptied = client.delete(f"{API}/trash", headers=headers)
        assert emptied.status_code == 200 and emptied.json() == {"deleted": 1}
        assert list(settings.storage_path.iterdir()) == []


def test_purge_only_removes_expired_documents(make_app, pg_engine):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "sweeper@example.com")
        recent = processed_document(client, headers, marker="recent")
        old = processed_document(client, headers, marker="old")
        for document_id in (recent, old):
            client.delete(f"{API}/documents/{document_id}", headers=headers)
        with pg_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE documents SET deleted_at = now() - interval '721 hours', "
                    "restore_until = now() - interval '1 hour' WHERE id = :id"
                ),
                {"id": old},
            )
        purge = TrashPurgeService(client.app.state.session_factory, client.app.state.storage)
        assert client.portal.call(purge.purge_all_expired) == 1
        trash = client.get(f"{API}/documents", headers=headers, params={"in_trash": True}).json()
        assert [item["id"] for item in trash["items"]] == [recent]


class ScriptedAI:
    """ArchiveAI test double: records the sources and returns prepared citations."""

    service_status = "configured"

    async def source_for(self, user_id):
        return "server", None

    def __init__(self):
        self.calls = []
        self.extra = []
        self.fail = False

    async def answer(self, context, question, sources):
        if self.fail:
            raise IntegrationUnavailable()
        self.calls.append((context.workspace_id, question, sources))
        first = sources[0]
        return AIAnswer(
            text="The renewal is due on 1 February.",
            citations=(
                SourcePage(first.document_id, first.page_number, first.revision, first.text[:40]),
                SourcePage(first.document_id, first.page_number, first.revision, "again"),
                *self.extra,
            ),
        )


def test_chat_uses_only_authorized_sources_and_verified_citations(make_app):
    ai = ScriptedAI()
    with TestClient(make_app(ai=ai)) as client:
        client.cookies.clear()
        other = sign_up(client, "other@example.com")
        other_doc = processed_document(client, other, marker="other", filename="secret.pdf")
        client.cookies.clear()
        headers = sign_up(client, "asker@example.com")
        document_id = processed_document(client, headers, filename="Renewal.pdf")

        conversation = client.post(f"{API}/conversations", headers=headers, json={})
        assert conversation.status_code == 201
        conversation_id = conversation.json()["id"]
        messages = f"{API}/conversations/{conversation_id}/messages"

        nothing = client.post(messages, headers=headers, json={"content": "xyzzy plugh?"})
        assert nothing.status_code == 200
        assert nothing.json()["assistant_message"]["citations"] == []
        assert "couldn't find" in nothing.json()["assistant_message"]["content"]
        assert ai.calls == []  # No relevant pages: the model is not asked at all.

        ai.extra = [
            SourcePage(UUID(other_doc), 1, 1, "other workspace"),  # Not a provided source.
            SourcePage(UUID(document_id), 2, 99, "stale revision"),  # Wrong revision.
            SourcePage(UUID(document_id), 2, 1, "words that are not on the page"),
        ]
        reply = client.post(
            messages, headers=headers, json={"content": "When is the development fake due?"}
        )
        assert reply.status_code == 200, reply.text
        workspace, question, sources = ai.calls[-1]
        assert str(workspace) == headers["X-Workspace-ID"]
        assert {str(source.document_id) for source in sources} == {document_id}
        assert [source.page_number for source in sources] == [1, 2]  # Equal rank: page order.
        citations = reply.json()["assistant_message"]["citations"]
        # Kept: page 1 (its quote is on the page) and page 2 at the right revision, whose
        # invented quote is removed. Dropped: the duplicate, the foreign and the stale citation.
        assert [(c["document_id"], c["page_number"]) for c in citations] == [
            (document_id, 1),
            (document_id, 2),
        ]
        assert citations[0]["quote"] and citations[0]["document_title"] == "Renewal.pdf"
        assert citations[1]["quote"] is None
        assert citations[0]["source_url"].endswith(f"/pages/{citations[0]['page_number']}")

        listed = client.get(f"{API}/conversations", headers=headers).json()["items"][0]
        assert listed["title"] == "xyzzy plugh?"
        history = client.get(messages, headers=headers).json()
        assert [m["role"] for m in history["items"]] == ["user", "assistant"] * 2
        assert history["items"][3]["citations"] == citations

        # A trashed source disappears from history and from later retrieval.
        client.delete(f"{API}/documents/{document_id}", headers=headers)
        history = client.get(messages, headers=headers).json()
        assert history["items"][3]["citations"] == []
        again = client.post(messages, headers=headers, json={"content": "development fake?"})
        assert again.json()["assistant_message"]["citations"] == []

        # Unavailable AI: 503 and nothing saved.
        client.post(f"{API}/documents/{document_id}/restore", headers=headers)
        ai.fail = True
        before = client.get(messages, headers=headers).json()["total"]
        failed = client.post(messages, headers=headers, json={"content": "development?"})
        assert failed.status_code == 503
        assert client.get(messages, headers=headers).json()["total"] == before

        client.cookies.clear()
        sign_up(client, "intruder@example.com")
        intruder = {"X-Workspace-ID": other["X-Workspace-ID"]}
        assert client.get(messages, headers=intruder).status_code == 403


def test_development_fake_ai_answers_with_labelled_citations(make_app):
    with TestClient(make_app(ai_backend="development_fake")) as client:
        headers = sign_up(client, "demo-ai@example.com")
        processed_document(client, headers)
        conversation_id = client.post(f"{API}/conversations", headers=headers, json={}).json()["id"]
        reply = client.post(
            f"{API}/conversations/{conversation_id}/messages",
            headers=headers,
            json={"content": "What does the development fake say?"},
        ).json()["assistant_message"]
        assert reply["content"].startswith("DEVELOPMENT FAKE")
        assert 1 <= len(reply["citations"]) <= 3


def test_unconfigured_ai_returns_503(make_app, pg_engine):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "no-ai@example.com")
        processed_document(client, headers)
        conversation_id = client.post(f"{API}/conversations", headers=headers, json={}).json()["id"]
        response = client.post(
            f"{API}/conversations/{conversation_id}/messages",
            headers=headers,
            json={"content": "development fake"},
        )
        assert response.status_code == 503
        with pg_engine.connect() as connection:
            assert connection.scalar(select(ChatMessage.id).limit(1)) is None


def test_ai_suggestions_are_validated_and_never_overwrite_confirmed_values(make_app, pg_engine):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "suggest@example.com")
        document_id = processed_document(client, headers, filename="lease_agreement_2026.pdf")
        document = client.get(f"{API}/documents/{document_id}", headers=headers).json()
        # The development fake proposes clearly labelled values from the filename.
        assert document["ai_suggestions"]["title"] == "Lease agreement 2026"
        assert document["title"] is None

        client.patch(f"{API}/documents/{document_id}", headers=headers, json={"title": "Mine"})
        workspace_id = UUID(headers["X-Workspace-ID"])

        async def save(suggestions):
            async with client.app.state.session_factory.begin() as session:
                return await ProcessingRepository(session, workspace_id).save_suggestions(
                    UUID(document_id), suggestions
                )

        suggestion = {
            "title": "Lease agreement",
            "document_type": "Contract",
            "summary": "Flat rental from March 2026.",
            "tags": ["lease", "home"],
            "metadata": {"amounts": [{"value": "2400", "currency": "PLN"}]},
        }
        assert client.portal.call(save, suggestion) is True
        document = client.get(f"{API}/documents/{document_id}", headers=headers).json()
        assert document["title"] == "Mine" and document["document_type"] is None
        assert document["ai_suggestions"]["document_type"] == "Contract"
        with pytest.raises(ValidationError):
            client.portal.call(save, {"tags": ["x"] * 51})
        client.delete(f"{API}/documents/{document_id}", headers=headers)
        assert client.portal.call(save, suggestion) is False


def test_two_users_cannot_reach_each_others_resources(make_app):
    with TestClient(make_app(ai_backend="development_fake")) as client:
        owner = sign_up(client, "victim@example.com")
        document_id = processed_document(client, owner, marker="private", filename="private.pdf")
        folder_id = client.post(f"{API}/folders", headers=owner, json={"name": "Private"}).json()[
            "id"
        ]
        tag_id = client.post(f"{API}/tags", headers=owner, json={"name": "secret"}).json()["id"]
        job_id = client.get(f"{API}/jobs", headers=owner).json()["items"][0]["id"]
        conversation_id = client.post(f"{API}/conversations", headers=owner, json={}).json()["id"]
        client.post(
            f"{API}/conversations/{conversation_id}/messages",
            headers=owner,
            json={"content": "development fake private"},
        )

        client.cookies.clear()
        other = sign_up(client, "attacker@example.com")
        doc = f"{API}/documents/{document_id}"
        own_workspace_404 = [
            ("GET", doc, None),
            ("PATCH", doc, {"title": "mine now"}),
            ("DELETE", doc, None),
            ("POST", f"{doc}/restore", None),
            ("GET", f"{doc}/original", None),
            ("GET", f"{doc}/searchable-pdf", None),
            ("GET", f"{doc}/pages", None),
            ("GET", f"{doc}/pages/1", None),
            ("PATCH", f"{doc}/pages/1", {"corrected_text": "x", "expected_revision": 1}),
            ("GET", f"{API}/jobs/{job_id}", None),
            ("POST", f"{API}/jobs/{job_id}/resubmit", None),
            ("PATCH", f"{API}/folders/{folder_id}", {"name": "x"}),
            ("DELETE", f"{API}/folders/{folder_id}", None),
            ("PATCH", f"{API}/tags/{tag_id}", {"name": "x"}),
            ("DELETE", f"{API}/tags/{tag_id}", None),
            ("DELETE", f"{API}/trash/{document_id}", None),
            ("GET", f"{API}/conversations/{conversation_id}", None),
            ("GET", f"{API}/conversations/{conversation_id}/messages", None),
            ("POST", f"{API}/conversations/{conversation_id}/messages", {"content": "private?"}),
        ]
        for method, url, body in own_workspace_404:
            response = client.request(method, url, headers=other, json=body)
            assert response.status_code == 404, (method, url, response.status_code)
            stolen = {**other, "X-Workspace-ID": owner["X-Workspace-ID"]}
            response = client.request(method, url, headers=stolen, json=body)
            assert response.status_code == 403, (method, url, response.status_code)

        for listing in ("documents", "jobs", "folders", "tags", "conversations"):
            assert client.get(f"{API}/{listing}", headers=other).json()["total"] == 0, listing
        assert search(client, other, "private")["total"] == 0
        assert client.delete(f"{API}/trash", headers=other).json() == {"deleted": 0}
        # Linking someone else's folder or tag to one's own document is refused.
        mine = processed_document(client, other, marker="mine")
        for body in ({"folder_id": folder_id}, {"tag_ids": [tag_id]}):
            response = client.patch(f"{API}/documents/{mine}", headers=other, json=body)
            assert response.status_code == 422

        # The victim's data is untouched.
        client.cookies.clear()
        csrf = client.get(f"{API}/auth/csrf").json()["csrf_token"]
        client.post(
            f"{API}/auth/login",
            json={"email": "victim@example.com", "password": "a long api test password"},
            headers={"X-CSRF-Token": csrf},
        )
        owner["X-CSRF-Token"] = client.get(f"{API}/auth/csrf").json()["csrf_token"]
        document = client.get(doc, headers=owner).json()
        assert document["title"] is None and document["deleted_at"] is None
        assert client.get(f"{API}/folders", headers=owner).json()["total"] == 1
        history = client.get(f"{API}/conversations/{conversation_id}/messages", headers=owner)
        assert history.json()["total"] == 2


# Documents page ------------------------------------------------------------------------------


def test_documents_page_queries_folders_unfiled_types_and_page_sort(make_app):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "browser@example.com")
        folder = client.post(f"{API}/folders", headers=headers, json={"name": "Car"}).json()
        empty = client.post(f"{API}/folders", headers=headers, json={"name": "Empty"}).json()
        filed = processed_document(client, headers, pages=1, marker="filed")
        trashed = processed_document(client, headers, pages=2, marker="trashed")
        loose = processed_document(client, headers, pages=5, marker="loose")
        for document_id, doc_type in (
            (filed, "Invoice"),
            (trashed, "Receipt"),
            (loose, "Contract"),
        ):
            client.patch(
                f"{API}/documents/{document_id}",
                headers=headers,
                json={
                    "folder_id": folder["id"] if document_id != loose else None,
                    "document_type": doc_type,
                },
            )
        client.delete(f"{API}/documents/{trashed}", headers=headers)

        folders = {
            f["name"]: f for f in client.get(f"{API}/folders", headers=headers).json()["items"]
        }
        assert folders["Car"]["document_count"] == 1  # Trashed documents are not counted.
        assert folders["Car"]["last_added_at"] is not None
        assert folders["Empty"]["document_count"] == 0 and folders["Empty"]["last_added_at"] is None
        renamed = client.patch(
            f"{API}/folders/{folder['id']}", headers=headers, json={"name": "Auto"}
        )
        assert renamed.json()["document_count"] == 1
        assert client.delete(f"{API}/folders/{empty['id']}", headers=headers).status_code == 204

        unfiled = client.get(f"{API}/documents", headers=headers, params={"without_folder": True})
        assert [d["id"] for d in unfiled.json()["items"]] == [loose]
        both = client.get(
            f"{API}/documents",
            headers=headers,
            params={"without_folder": True, "folder_id": folder["id"]},
        )
        assert both.status_code == 422

        by_pages = client.get(
            f"{API}/documents",
            headers=headers,
            params={"sort_by": "page_count", "sort_order": "desc"},
        ).json()["items"]
        assert [d["id"] for d in by_pages] == [loose, filed]

        client.patch(f"{API}/documents/{filed}", headers=headers, json={"title": "zebra notes"})
        by_name = client.get(
            f"{API}/documents", headers=headers, params={"sort_by": "name", "sort_order": "asc"}
        ).json()["items"]
        assert [d["id"] for d in by_name] == [loose, filed]  # "scan.pdf" < "zebra notes"

        assert client.get(f"{API}/document-types", headers=headers).json() == [
            "Contract",
            "Invoice",
        ]
        client.cookies.clear()
        other = sign_up(client, "other-browser@example.com")
        assert client.get(f"{API}/document-types", headers=other).json() == []


def test_folder_colors_are_chosen_from_the_palette(make_app):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "colors@example.com")
        plain = client.post(f"{API}/folders", headers=headers, json={"name": "Plain"}).json()
        assert plain["color"] == "olive"
        blue = client.post(f"{API}/folders", headers=headers, json={"name": "Car", "color": "blue"})
        assert blue.status_code == 201 and blue.json()["color"] == "blue"
        bad = client.post(f"{API}/folders", headers=headers, json={"name": "X", "color": "#ff0000"})
        assert bad.status_code == 422

        url = f"{API}/folders/{blue.json()['id']}"
        recolored = client.patch(url, headers=headers, json={"color": "terracotta"}).json()
        assert recolored["color"] == "terracotta" and recolored["name"] == "Car"
        renamed = client.patch(url, headers=headers, json={"name": "Auto"}).json()
        assert renamed["color"] == "terracotta" and renamed["name"] == "Auto"
        for body in ({}, {"name": None}, {"color": None}, {"color": "pink"}):
            assert client.patch(url, headers=headers, json=body).status_code == 422, body
        listed = {
            f["name"]: f["color"]
            for f in client.get(f"{API}/folders", headers=headers).json()["items"]
        }
        assert listed == {"Auto": "terracotta", "Plain": "olive"}


def test_subfolders_move_rules_and_folder_trash(make_app):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "nested@example.com")

        def create(name, parent=None):
            return client.post(
                f"{API}/folders", headers=headers, json={"name": name, "parent_id": parent}
            )

        def move(folder_id, parent):
            return client.patch(
                f"{API}/folders/{folder_id}", headers=headers, json={"parent_id": parent}
            )

        car = create("Car").json()
        insurance = create("Insurance", car["id"]).json()
        assert insurance["parent_id"] == car["id"]
        policies = create("Policies", insurance["id"]).json()
        # Names are unique among siblings only.
        assert create("Insurance").status_code == 201
        assert create("insurance ", car["id"]).status_code == 409
        assert create("X", str(uuid4())).status_code == 422

        listed = {
            f["name"]: f for f in client.get(f"{API}/folders", headers=headers).json()["items"]
        }
        assert listed["Car"]["folder_count"] == 1 and listed["Insurance"]["folder_count"] in {0, 1}

        # No loops: not into itself, not into a descendant.
        for target in (car["id"], insurance["id"], policies["id"]):
            response = move(car["id"], target)
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "invalid_move"
        # Moving to the top level collides with the existing top-level "Insurance".
        assert move(insurance["id"], None).status_code == 409
        moved = move(policies["id"], car["id"])
        assert moved.status_code == 200 and moved.json()["parent_id"] == car["id"]
        assert move(policies["id"], None).json()["parent_id"] is None
        move(policies["id"], insurance["id"])

        # Documents in the tree; one outside it.
        in_car = processed_document(client, headers, marker="in-car")
        in_policies = processed_document(client, headers, marker="in-policies")
        outside = processed_document(client, headers, marker="outside")
        client.patch(f"{API}/documents/{in_car}", headers=headers, json={"folder_id": car["id"]})
        client.patch(
            f"{API}/documents/{in_policies}", headers=headers, json={"folder_id": policies["id"]}
        )

        # Trashing the folder must not count or extend the deadline of existing trash.
        already_trashed = processed_document(client, headers, marker="already-trashed")
        client.patch(
            f"{API}/documents/{already_trashed}", headers=headers, json={"folder_id": car["id"]}
        )
        assert (
            client.delete(f"{API}/documents/{already_trashed}", headers=headers).status_code == 204
        )
        before = client.get(f"{API}/documents", headers=headers, params={"in_trash": True}).json()[
            "items"
        ][0]

        trashed = client.post(f"{API}/folders/{car['id']}/trash", headers=headers)
        assert trashed.status_code == 200, trashed.text
        assert trashed.json() == {"documents_trashed": 2, "folders_removed": 3}
        trash = client.get(f"{API}/documents", headers=headers, params={"in_trash": True}).json()[
            "items"
        ]
        after = next(item for item in trash if item["id"] == already_trashed)
        assert after["restore_until"] == before["restore_until"]
        names = {f["name"] for f in client.get(f"{API}/folders", headers=headers).json()["items"]}
        assert names == {"Insurance"}  # Only the unrelated top-level folder is left.
        active = [d["id"] for d in client.get(f"{API}/documents", headers=headers).json()["items"]]
        assert active == [outside]
        restored = client.post(f"{API}/documents/{in_policies}/restore", headers=headers).json()
        assert restored["folder_id"] is None  # Comes back at the top level.

        # Delete (not trash) keeps documents and removes subfolders too.
        parent = create("Parent").json()
        child = create("Child", parent["id"]).json()
        client.patch(f"{API}/documents/{outside}", headers=headers, json={"folder_id": child["id"]})
        assert client.delete(f"{API}/folders/{parent['id']}", headers=headers).status_code == 204
        assert client.get(f"{API}/documents/{outside}", headers=headers).json()["folder_id"] is None
        assert client.post(f"{API}/folders/{child['id']}/trash", headers=headers).status_code == 404

        # Another workspace's folder can't be used as a parent.
        client.cookies.clear()
        other = sign_up(client, "nested-other@example.com")
        foreign = client.post(
            f"{API}/folders", headers=other, json={"name": "Mine", "parent_id": insurance["id"]}
        )
        assert foreign.status_code == 422
