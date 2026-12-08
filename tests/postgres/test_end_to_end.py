"""The whole journey with the real worker process.

The API runs in the test (`OCR_PROCESSING_BACKEND=worker`, as deployed); the worker is started as
a real `python -m app.worker` subprocess on the same test schema and storage folder, with real
OCR and the free development-fake AI. The demo files are uploaded through the API, and the
results are checked through the API: page text, language, confidence, progress, searchable PDFs,
search, AI suggestions, chat citations, a corrupt file, API responsiveness, and a clean shutdown.

Markers `postgres` and `ocr`: needs OCR_TEST_DATABASE_URL and the OCR tools. Takes about a minute.
"""

import importlib.util
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from api_helpers import sign_up, upload
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.main import create_app
from app.services.postgres_queue import PostgresQueue

pytestmark = [pytest.mark.postgres, pytest.mark.ocr]

ROOT = Path(__file__).resolve().parents[2]
API = "/api/v1"
TIMEOUT_SECONDS = 300

_spec = importlib.util.spec_from_file_location("demo_files", ROOT / "tests/make_demo_files.py")
demo_files = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo_files)
DEMO = demo_files.DOCUMENTS
FILES = [
    "Car insurance renewal 2026.pdf",  # 3 pages with a text layer: no OCR.
    "Rechnung Stadtwerke Januar 2026.pdf",  # German text layer.
    "pharmacy receipt.jpg",  # Phone photo rotated 90 degrees.
    "lease agreement scan.png",  # Scanned image, English and Polish.
]


@pytest.fixture
def worker_process(pg_engine, settings, tmp_path):
    """`python -m app.worker` on this test's schema and storage, with free fake AI."""
    with pg_engine.connect() as connection:
        schema = connection.scalar(text("SELECT current_schema()"))
    url = make_url(os.environ["OCR_TEST_DATABASE_URL"]).update_query_dict(
        {"options": f"-csearch_path={schema}"}
    )
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "scratch").mkdir()
    env = {
        **os.environ,
        "OCR_DATABASE_URL": url.render_as_string(hide_password=False),
        "OCR_STORAGE_PATH": str(settings.storage_path),
        "OCR_PROCESSING_BACKEND": "worker",
        "OCR_AI_BACKEND": "development_fake",
        "OCR_SUPPORTED_OCR_LANGUAGES": '["eng","deu","pol"]',
        "OCR_WORKER_CONCURRENCY": "2",
        "OCR_WORKER_POLL_SECONDS": "0.2",
        "OCR_WORKER_TEMP_PATH": str(tmp_path / "scratch"),
        "OCR_WORKER_MAINTENANCE_INTERVAL_SECONDS": "0",
        "OCR_ENVIRONMENT": "development",
        "OCR_LOG_LEVEL": "INFO",
    }
    log_path = tmp_path / "worker.log"
    with log_path.open("w") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "app.worker"], cwd=ROOT, env=env, stdout=log, stderr=log
        )
    try:
        yield process, log_path
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(10)


@pytest.fixture
def client(settings, async_engine_factory, monkeypatch):
    settings.public_base_url = "http://testserver"
    settings.processing_backend = "worker"
    settings.ai_backend = "development_fake"  # Model-free chat: real retrieval.
    settings.supported_ocr_languages = ["eng", "deu", "pol"]
    monkeypatch.setattr("app.main.create_database_engine", lambda _: async_engine_factory())
    app = create_app(settings)
    assert isinstance(app.state.queue, PostgresQueue)
    with TestClient(app) as test_client:
        yield test_client


def wait_for_jobs(client, headers, locations, worker, log_path):
    """Poll every job until it finishes; record progress values and API response times."""
    progress = {location: [] for location in locations}
    latencies, finished = [], {}
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while len(finished) < len(locations):
        if worker.poll() is not None:
            raise AssertionError(f"worker exited early:\n{log_path.read_text()}")
        if time.monotonic() > deadline:
            raise AssertionError(f"jobs did not finish:\n{log_path.read_text()}")
        started = time.monotonic()
        assert client.get("/health").status_code == 200
        latencies.append(time.monotonic() - started)
        for location in locations:
            if location in finished:
                continue
            job = client.get(location, headers=headers).json()
            if job["progress"] is not None:
                progress[location].append(job["progress"])
            if job["status"] in {"completed", "failed"}:
                finished[location] = job
        time.sleep(0.25)
    return finished, progress, latencies


def page(client, headers, document_id, number=1):
    response = client.get(f"{API}/documents/{document_id}/pages/{number}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_full_journey_with_the_real_worker(client, worker_process):
    worker, log_path = worker_process
    headers = sign_up(client, "end-to-end@example.com")
    # New accounts read English only; this user also picks German and Polish in Settings.
    chosen = client.put(
        f"{API}/ocr/models",
        json={"enabled": ["tesseract"], "languages": ["eng", "deu", "pol"]},
        headers=headers,
    )
    assert chosen.status_code == 200, chosen.text

    documents, locations = {}, []
    for name in FILES:
        accepted = upload(client, headers, DEMO[name], filename=name)
        assert accepted.status_code == 202, accepted.text
        documents[name] = accepted.json()["document_id"]
        locations.append(accepted.headers["location"])
    scan = DEMO["lease agreement scan.png"]
    corrupt = upload(client, headers, scan[: len(scan) // 3], filename="torn.png")
    # The API inspects uploads too; a truncated image is rejected there or by the worker.
    assert corrupt.status_code in {202, 400}
    corrupt_location = corrupt.headers.get("location") if corrupt.status_code == 202 else None
    if corrupt_location:
        locations.append(corrupt_location)

    jobs, progress, latencies = wait_for_jobs(client, headers, locations, worker, log_path)

    # Every real document completes; progress only increases and ends at 100.
    for name, location in zip(FILES, locations, strict=False):
        assert jobs[location]["status"] == "completed", (name, jobs[location])
        seen = progress[location]
        assert seen == sorted(seen) and jobs[location]["progress"] == 100, (name, seen)
    if corrupt_location:
        assert jobs[corrupt_location]["status"] == "failed"
        assert jobs[corrupt_location]["error"]["code"] == "invalid_document"
    # The worker is a separate process: the API keeps answering quickly while it works.
    assert max(latencies) < 1.0, max(latencies)

    insurance = documents["Car insurance renewal 2026.pdf"]
    detail = client.get(f"{API}/documents/{insurance}", headers=headers).json()
    assert detail["page_count"] == 3 and detail["searchable_pdf_available"] is False
    first = page(client, headers, insurance)
    assert "NORDWAVE" in first["ocr_text"] and first["confidence"] is None  # Text layer kept.
    assert first["language"] == "eng"
    assert detail["ai_suggestions"]["title"].startswith("DEVELOPMENT FAKE")

    german = page(client, headers, documents["Rechnung Stadtwerke Januar 2026.pdf"])
    assert "Stadtwerke" in german["ocr_text"] and german["language"] == "deu"

    for name, words in (
        ("pharmacy receipt.jpg", ("ibuprofen", "total")),  # Read upright after rotation.
        ("lease agreement scan.png", ("lease", "rent")),
    ):
        scanned = page(client, headers, documents[name])
        assert all(word in scanned["ocr_text"].lower() for word in words), scanned["ocr_text"]
        assert scanned["confidence"] is not None and scanned["confidence"] > 0.6
        pdf = client.get(f"{API}/documents/{documents[name]}/searchable-pdf", headers=headers)
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    hits = client.get(f"{API}/search", params={"q": "Ibuprofen"}, headers=headers).json()
    assert {hit["document_id"] for hit in hits["items"]} == {documents["pharmacy receipt.jpg"]}

    conversation = client.post(f"{API}/conversations", headers=headers, json={}).json()["id"]
    reply = client.post(
        f"{API}/conversations/{conversation}/messages",
        headers=headers,
        json={"content": "How much did the Ibuprofen cost?"},
    ).json()["assistant_message"]
    assert reply["citations"][0]["document_id"] == documents["pharmacy receipt.jpg"]

    worker.send_signal(signal.SIGTERM)
    assert worker.wait(30) == 0
    log = log_path.read_text()
    assert "worker_stopped" in log and "ocr_processor_ready" in log
    assert "ibuprofen" not in log.lower()  # Logs never carry document text.
