"""The OCR processor's logic with ocrmypdf replaced by a stand-in (no OCR tools needed)."""

import asyncio
import os
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image
from pypdf import PdfReader

from app.services.processing_results import ClaimedJob
from app.worker import engines, subprocesses, tools
from app.worker.engines import OcrmypdfEngine, OcrRequest, check_exit, page_ranges
from app.worker.errors import EngineFailed, PermanentError, TransientError, WorkerSetupError
from app.worker.ocr import OcrProcessor, ocr_languages
from app.worker.subprocesses import ToolTimeout, run_process
from tests.ocr_fixtures import ENGLISH, GERMAN, image_bytes, text_pdf


def claimed(languages=()):
    return ClaimedJob(uuid4(), uuid4(), uuid4(), "key", "application/pdf", None, languages)


@pytest.mark.parametrize(
    ("pages", "expected"),
    [([1], "1"), ([1, 2, 3, 5], "1-3,5"), ([2, 4, 5, 6, 9, 10], "2,4-6,9-10")],
)
def test_page_ranges(pages, expected):
    assert page_ranges(pages) == expected


def test_languages_default_to_all_supported_and_skip_unsupported():
    supported = ["eng", "deu", "pol"]
    assert ocr_languages(claimed(), supported) == supported
    assert ocr_languages(claimed(("pol", "fra")), supported) == ["pol"]
    assert ocr_languages(claimed(("fra",)), supported) == supported


def request(pages=(1,), languages=("eng",), pdf="in.pdf", count=None):
    return OcrRequest(uuid4(), Path(pdf), count or max(pages), tuple(pages), tuple(languages))


def test_command(settings):
    settings.ocr_clean = True
    engine = OcrmypdfEngine(settings)
    command = engine.command(
        request([1, 2, 4], ["eng", "deu"], count=4), Path("out.pdf"), Path("side.txt")
    )
    assert command[0] == "ocrmypdf" and command[-2:] == ["in.pdf", "out.pdf"]
    joined = " ".join(command)
    for part in (
        "--force-ocr --pages 1-2,4",
        "--rotate-pages --rotate-pages-threshold 5",
        "--deskew",
        "--clean",
        "--language eng+deu",
        "--sidecar side.txt",
        "--pdf-renderer hocr",
        "--output-type pdf",
        "--keep-temporary-files",
        "--jobs 1",
        "--tesseract-timeout 120",
    ):
        assert part in joined
    assert "--continue-on-soft-render-error" not in command
    settings.ocr_deskew = settings.ocr_clean = False
    command = engine.command(request(), Path("b"), Path("c"))
    assert "--deskew" not in command and "--clean" not in command


def test_safe_mode_drops_deskew_and_cleanup(settings):
    settings.ocr_clean = True
    command = OcrmypdfEngine(settings, safe=True).command(request(), Path("b"), Path("c"))
    assert "--deskew" not in command and "--clean" not in command
    assert "--continue-on-soft-render-error" in command and "--rotate-pages" in command


def test_ocrmypdf_time_limit_scales_with_pages_up_to_a_third_of_the_job(settings):
    engine = OcrmypdfEngine(settings)
    assert engine.time_limit(1) == 80
    assert engine.time_limit(500) == settings.worker_job_timeout_seconds / 3


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (2, "invalid_document"),
        (8, "invalid_document"),
        (1, "processing_failed"),
        (3, "processing_failed"),
        (5, "processing_failed"),
        (9, "processing_failed"),
    ],
)
def test_exit_codes_map_to_error_codes(code, expected):
    with pytest.raises(PermanentError) as error:
        check_exit(code)
    assert error.value.code == expected


@pytest.mark.parametrize("code", [4, 6, 7, 10, 15, 42])
def test_other_exit_codes_try_the_next_engine(code):
    with pytest.raises(EngineFailed):
        check_exit(code)


@pytest.mark.parametrize("code", [-9, -15, 130])
def test_killed_ocrmypdf_is_transient(code):
    with pytest.raises(TransientError):
        check_exit(code)


def test_success_is_not_an_error():
    check_exit(0)


def test_run_process_returns_exit_code_and_ticks():
    ticks = []
    code = asyncio.run(
        run_process(
            [sys.executable, "-c", "import time, sys; time.sleep(0.3); sys.exit(7)"],
            tick=lambda: ticks.append(1),
            tick_seconds=0.05,
        )
    )
    assert code == 7 and ticks


def test_run_process_time_limit_kills_the_tool():
    started = time.monotonic()
    with pytest.raises(ToolTimeout):
        asyncio.run(run_process(["sleep", "30"], time_limit=0.2))
    assert time.monotonic() - started < 5


def test_missing_tool_is_a_setup_problem(caplog):
    with pytest.raises(PermanentError) as error:
        asyncio.run(run_process(["/nonexistent/ocrmypdf", "--version"]))
    assert error.value.code == "processing_failed"
    assert "tool_unavailable tool=ocrmypdf" in caplog.text


def test_resource_shortage_when_starting_is_transient(monkeypatch):
    async def fail(*args, **kwargs):
        raise BlockingIOError(11, "Resource temporarily unavailable")

    monkeypatch.setattr(subprocesses.asyncio, "create_subprocess_exec", fail)
    with pytest.raises(TransientError):
        asyncio.run(run_process(["ocrmypdf"]))


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # A zombie still answers kill(0); check its state.
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except FileNotFoundError:
        return False


def wait_for_content(path, seconds=10):
    deadline = time.monotonic() + seconds
    while not (path.exists() and path.read_text()):
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_cancelling_kills_the_whole_process_group(tmp_path):
    pids = tmp_path / "pids"
    script = (
        "import os, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pids)!r}, 'w').write(f'{{os.getpid()}} {{child.pid}}')\n"
        "time.sleep(60)\n"
    )

    async def scenario():
        task = asyncio.create_task(run_process([sys.executable, "-c", script]))
        await asyncio.to_thread(wait_for_content, pids)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    parent, child = map(int, pids.read_text().split())
    deadline = time.monotonic() + 5
    while (alive(parent) or alive(child)) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(parent) and not alive(child)


class FakeOcrmypdf:
    """Writes what ocrmypdf 16 would: sidecar, hOCR files in TMPDIR, and the output PDF."""

    def __init__(self, texts: dict[int, str], *, code=0, hocr=True, output=True, timed_out=()):
        self.texts, self.code, self.hocr, self.output = texts, code, hocr, output
        self.timed_out = set(timed_out)
        self.commands = []

    async def __call__(self, command, *, env, tick=None, tick_seconds=2.0, time_limit=None):
        self.commands.append(command)
        self.write(command, env, tick)
        return self.code

    def write(self, command, env, tick):
        sidecar = Path(command[command.index("--sidecar") + 1])
        source, output = Path(command[-2]), Path(command[-1])
        pages = PdfReader(source).pages if source.read_bytes()[:4] == b"%PDF" else []
        temp = Path(env["TMPDIR"]) / "ocrmypdf.io.test"
        temp.mkdir()
        blocks, skipped = [], []
        for number in range(1, len(pages) + 1):
            if number in self.texts:
                if skipped:
                    blocks.append(f"[OCR skipped on page(s) {skipped[0]}-{skipped[-1]}]")
                    skipped = []
                if number in self.timed_out:
                    blocks.append("[skipped page]")
                    (temp / f"{number:06d}_ocr_hocr.hocr").write_text("")
                    continue
                blocks.append(self.texts[number] + "\n")
                if self.hocr:
                    (temp / f"{number:06d}_ocr_hocr.hocr").write_text(
                        "<span class='ocrx_word' title='bbox 0 0 1 1; x_wconf 88'>w</span>"
                    )
                if tick:
                    tick()
            else:
                skipped.append(number)
        if skipped:
            blocks.append(f"[OCR skipped on page(s) {skipped[0]}-{skipped[-1]}]")
        sidecar.write_text("\f".join(blocks))
        if self.output:
            output.write_bytes(source.read_bytes())  # A real PDF, so pages can be swapped.


@pytest.fixture
def process(tmp_path, settings, monkeypatch):
    settings.supported_ocr_languages = ["eng", "deu", "pol"]

    def run(data: bytes, fake=None, job=None, chain=None):
        monkeypatch.setattr(engines, "run_process", fake if fake is not None else pytest.fail)
        workdir = tmp_path / uuid4().hex
        workdir.mkdir()
        source = workdir / "original"
        source.write_bytes(data)
        progress = []
        result = asyncio.run(
            OcrProcessor(settings, chain).process(
                job or claimed(), source, workdir, progress.append
            )
        )
        return result, progress

    return run


def test_pdf_with_text_everywhere_skips_ocr(process):
    result, progress = process(text_pdf([ENGLISH, ENGLISH]))
    assert result.searchable_pdf is None
    assert [(p.page_number, p.language, p.confidence) for p in result.pages] == [
        (1, "eng", None),
        (2, "eng", None),
    ]
    assert result.pages[0].text.startswith("The invoice")
    assert progress == [15, 95]


def test_short_numeric_text_layer_skips_ocr(process, monkeypatch):
    async def inline_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", inline_thread)
    result, progress = process(text_pdf(["12"]))
    assert result.pages[0].text == "12"
    assert result.pages[0].ocr_model is None
    assert result.searchable_pdf is None
    assert progress == [15, 95]


def test_only_pages_without_a_text_layer_are_ocrd(process, monkeypatch):
    async def inline_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", inline_thread)
    fake = FakeOcrmypdf({2: GERMAN})
    result, progress = process(text_pdf([ENGLISH, "", "  7 ", ENGLISH]), fake)
    (command,) = fake.commands
    assert command[command.index("--pages") + 1] == "2"
    assert command[command.index("--language") + 1] == "eng+deu+pol"
    assert [(p.text[:11], p.language, p.confidence) for p in result.pages] == [
        ("The invoice", "eng", None),
        ("Sehr geehrt", "deu", 0.88),
        ("  7", None, None),
        ("The invoice", "eng", None),
    ]
    assert result.searchable_pdf is not None and result.searchable_pdf.is_file()
    assert progress[0] == 15 and progress[-1] == 95
    assert 20 in progress and 70 in progress


def test_images_are_ocrd_with_the_selected_languages(process):
    fake = FakeOcrmypdf({1: GERMAN})
    data = image_bytes(Image.new("L", (600, 800), 255), "PNG")
    result, _ = process(data, fake, job=claimed(("deu",)))
    (command,) = fake.commands
    assert command[command.index("--language") + 1] == "deu"
    assert command[-2].endswith("prepared.pdf")
    assert result.pages[0].language == "deu"


def test_missing_hocr_files_store_null_confidence(process, caplog):
    result, _ = process(text_pdf(["", ""]), FakeOcrmypdf({1: "a b", 2: "c d"}, hocr=False))
    assert [page.confidence for page in result.pages] == [None, None]
    assert "ocr_confidence_unavailable" in caplog.text


def test_missing_searchable_pdf_still_completes_with_text(process):
    result, _ = process(text_pdf([""]), FakeOcrmypdf({1: "text"}, output=False))
    assert result.searchable_pdf is None and result.pages[0].text == "text"


def test_invalid_output_pdf_completes_with_text_only(process):
    result, _ = process(text_pdf([""]), FakeOcrmypdf({1: "text"}, code=4))
    assert result.searchable_pdf is None and result.pages[0].text == "text"


def test_killed_ocrmypdf_run_is_transient(process):
    with pytest.raises(TransientError):
        process(text_pdf([""]), FakeOcrmypdf({1: "text"}, code=-9))


def test_failed_ocrmypdf_fails_the_job(process):
    with pytest.raises(PermanentError) as error:
        process(text_pdf([""]), FakeOcrmypdf({1: "text"}, code=2))
    assert error.value.code == "invalid_document"


def test_unusable_sidecar_is_an_ocr_failure(process, settings):
    class Broken(FakeOcrmypdf):
        def write(self, command, env, tick):
            super().write(command, env, tick)
            Path(command[command.index("--sidecar") + 1]).write_text("one\ftwo\fthree")

    with pytest.raises(PermanentError) as error:
        process(text_pdf([""]), Broken({1: "text"}), chain=[OcrmypdfEngine(settings)])
    assert error.value.code == "ocr_failed"


# Startup checks --------------------------------------------------------------------------


@pytest.fixture
def toolbox(monkeypatch):
    state = {
        "which": {"ocrmypdf", "tesseract", "pdftoppm", "gs", "unpaper"},
        "langs": "List of available languages:\neng\ndeu\npol\nosd\n",
        "version": "16.13.0",
    }
    monkeypatch.setattr(
        tools.shutil, "which", lambda name: f"/usr/bin/{name}" if name in state["which"] else None
    )

    def output(*command):
        return state["langs"] if command[0] == "tesseract" else state["version"]

    monkeypatch.setattr(tools, "_output", output)
    return state


def test_tools_check_passes(toolbox, settings):
    settings.supported_ocr_languages = ["eng", "deu", "pol"]
    assert tools.check_tools(settings) == "16.13.0"


def test_missing_tool_stops_the_worker(toolbox, settings):
    toolbox["which"].discard("pdftoppm")
    with pytest.raises(WorkerSetupError, match="pdftoppm"):
        tools.check_tools(settings)


def test_unpaper_is_only_needed_for_cleanup(toolbox, settings):
    toolbox["which"].discard("unpaper")
    tools.check_tools(settings)
    settings.ocr_clean = True
    with pytest.raises(WorkerSetupError, match="unpaper"):
        tools.check_tools(settings)


def test_missing_language_pack_stops_the_worker(toolbox, settings):
    toolbox["langs"] = "List:\neng\ndeu\n"
    settings.supported_ocr_languages = ["eng", "pol", "chi_sim"]
    with pytest.raises(WorkerSetupError) as error:
        tools.check_tools(settings)
    assert "tesseract-ocr-chi-sim tesseract-ocr-osd tesseract-ocr-pol" in str(error.value)


def test_untested_ocrmypdf_version_only_warns(toolbox, settings, caplog):
    toolbox["version"] = "17.0.1"
    assert tools.check_tools(settings) == "17.0.1"
    assert "ocrmypdf_version_untested" in caplog.text
