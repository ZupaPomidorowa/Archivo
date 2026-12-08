"""HTTP helpers shared by the PostgreSQL API tests."""

import io
import time

from pypdf import PdfWriter


def make_pdf(pages=2, marker="test"):
    output = io.BytesIO()
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    writer.add_metadata({"/Title": marker})  # Distinct bytes avoid duplicate detection.
    writer.write(output)
    return output.getvalue()


def sign_up(client, email):
    """Register and sign in; return headers for the user's personal workspace."""

    def csrf():
        return {"X-CSRF-Token": client.get("/api/v1/auth/csrf").json()["csrf_token"]}

    body = {"email": email, "password": "a long api test password"}
    assert client.post("/api/v1/auth/register", json=body, headers=csrf()).status_code == 201
    assert client.post("/api/v1/auth/login", json=body, headers=csrf()).status_code == 200
    workspace = client.get("/api/v1/workspaces").json()["items"][0]["id"]
    return {"X-Workspace-ID": workspace, **csrf()}


def upload(client, headers, content, filename="scan.pdf"):
    return client.post(
        "/api/v1/documents",
        headers=headers,
        files={"file": (filename, content, "application/octet-stream")},
    )


def wait_until_done(client, headers, location):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = client.get(location, headers=headers).json()
        if job["status"] in {"completed", "failed"}:
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def processed_document(client, headers, *, pages=2, marker="doc", filename="scan.pdf"):
    accepted = upload(client, headers, make_pdf(pages, marker), filename=filename)
    assert accepted.status_code == 202, accepted.text
    job = wait_until_done(client, headers, accepted.headers["location"])
    assert job["status"] == "completed", job
    return accepted.json()["document_id"]
