"""Handwriting path: mode selection in OcrProcessor, the recognizers, and image preparation.

No OCR tools or models are needed: engines and recognizers are stand-ins.
"""

import asyncio
from uuid import uuid4

import pytest
from PIL import Image, ImageDraw

from app.llm.anthropic_provider import AnthropicProvider
from app.llm.base import LLMError, LLMImage, LLMRequest, LLMResponse, LLMUsage
from app.llm.cache import cache_key
from app.llm.openai_compatible import OpenAICompatibleProvider
from app.services.processing_results import ClaimedJob
from app.worker.engines import EngineResult, OcrRequest, RotatedPage
from app.worker.errors import EngineFailed, PermanentError
from app.worker.handwriting import HandwritingEngine, create_handwriting_engine
from app.worker.imaging import enhance_for_reading, segment_lines
from app.worker.ocr import OcrProcessor
from app.worker.recognizers import VisionLLMRecognizer
from tests.ocr_fixtures import text_pdf


class StubEngine:
    """Replaces a real engine: returns fixed texts and confidences, and records its calls."""

    handwriting, is_llm = True, False
    _reads_print = None

    @property
    def reads_print(self):  # Like `HandwritingEngine`: handwriting readers skip print by default.
        return not self.handwriting if self._reads_print is None else self._reads_print

    @reads_print.setter
    def reads_print(self, value):
        self._reads_print = value

    def abort(self):
        pass

    def __init__(self, name, texts, confidences=None, *, fail=False):
        self.model_id = name
        self.name, self.texts, self.confidences, self.fail = name, texts, confidences or {}, fail
        self.calls = []

    async def run(self, request, workdir, progress):
        self.calls.append(request.pages)
        if self.fail:
            raise EngineFailed()
        pages = {n: self.texts[n] for n in request.pages}
        progress(1)
        return EngineResult(pages, {n: self.confidences.get(n) for n in request.pages}, None)


def job(mode, models=()):
    return ClaimedJob(uuid4(), uuid4(), uuid4(), "k", "application/pdf", None, (), mode, models)


def process(tmp_path, settings, mode, printed, handwriting, pages=2, models=()):
    settings.supported_ocr_languages = ["eng"]
    source = tmp_path / "original"
    source.write_bytes(text_pdf([""] * pages))  # No text layer: every page needs OCR.
    processor = OcrProcessor(settings, [printed], neural=[handwriting] if handwriting else [])
    return asyncio.run(processor.process(job(mode, models), source, tmp_path, lambda _: None))


def test_printed_mode_never_uses_the_handwriting_engine(tmp_path, settings):
    printed = StubEngine("tess", {1: "hello world", 2: "garbage"}, {1: 0.9, 2: 0.2})
    handwriting = StubEngine("handwriting", {1: "x", 2: "y"})
    result = process(tmp_path, settings, "printed", printed, handwriting)
    assert handwriting.calls == []
    assert [page.text for page in result.pages] == ["hello world", "garbage"]


def test_handwritten_mode_skips_tesseract_and_has_no_confidence_or_pdf(tmp_path, settings):
    printed = StubEngine("tess", {})
    handwriting = StubEngine("handwriting", {1: "first page", 2: "second page"})
    result = process(tmp_path, settings, "handwritten", printed, handwriting)
    assert printed.calls == [] and handwriting.calls == [(1, 2)]
    assert [page.text for page in result.pages] == ["first page", "second page"]
    assert all(page.confidence is None for page in result.pages)
    assert all(page.ocr_model == "handwriting" for page in result.pages)
    assert result.searchable_pdf is None


def test_handwritten_mode_without_an_engine_fails_the_job(tmp_path, settings):
    with pytest.raises(PermanentError) as error:
        process(tmp_path, settings, "handwritten", StubEngine("tess", {}), None)
    assert error.value.code == "ocr_failed"


def test_handwritten_mode_fails_when_the_engine_fails(tmp_path, settings):
    handwriting = StubEngine("handwriting", {}, fail=True)
    with pytest.raises(PermanentError):
        process(tmp_path, settings, "handwritten", StubEngine("tess", {}), handwriting)


def test_auto_mode_rereads_only_low_confidence_pages(tmp_path, settings):
    printed = StubEngine("tess", {1: "clear print", 2: "wh@t aa ho pe"}, {1: 0.93, 2: 0.34})
    printed.model_id = "tesseract"
    handwriting = StubEngine("handwriting", {2: "What I hope to achieve"})
    result = process(tmp_path, settings, "auto", printed, handwriting)
    assert handwriting.calls == [(2,)]
    first, second = result.pages
    assert (first.text, first.confidence) == ("clear print", 0.93)
    assert (second.text, second.confidence) == ("What I hope to achieve", None)
    assert (first.ocr_model, second.ocr_model) == ("tesseract", "handwriting")


def test_auto_mode_failure_keeps_tesseract_text(tmp_path, settings):
    printed = StubEngine("tess", {1: "noisy"}, {1: 0.3})
    result = process(tmp_path, settings, "auto", printed, StubEngine("hw", {}, fail=True), pages=1)
    assert result.pages[0].text == "noisy" and result.pages[0].confidence == 0.3


def test_auto_mode_rejects_sparse_trocr_result_and_tries_llm(tmp_path, settings):
    local = StubEngine("trocr", {1: "0 0000"})
    llm = StubEngine("or_gemini_flash", {1: "What I hope to achieve during mentorship"})
    processor = OcrProcessor(settings, [])
    request = OcrRequest(uuid4(), tmp_path / "page.pdf", 1, (1,), ("eng",), True)
    _, candidates = processor._plan(job("auto"), [llm, local])
    baseline = EngineResult(
        {1: "What I hope to achieve and improve in the future"}, {1: 0.34}, None
    )
    result, used, model_id = asyncio.run(
        processor._auto_handwriting(candidates, request, baseline, tmp_path)
    )
    assert local.calls == [(1,)] and llm.calls == [(1,)]
    assert result.texts[1] == "What I hope to achieve during mentorship"
    assert used == {1} and model_id == "or_gemini_flash"


def test_auto_mode_sends_dark_photo_copy_to_handwriting_reader(tmp_path, settings, monkeypatch):
    async def direct_thread(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr("app.worker.ocr.asyncio.to_thread", direct_thread)

    class PdfRecordingEngine(StubEngine):
        async def run(self, request, workdir, progress):
            self.pdf_used = request.pdf
            return await super().run(request, workdir, progress)

    source = tmp_path / "photo.jpg"
    Image.new("RGB", (900, 900), (110, 110, 110)).save(source)
    engine = PdfRecordingEngine("or_gemini_flash", {1: "readable handwriting"})
    request = OcrRequest(uuid4(), tmp_path / "original.pdf", 1, (1,), ("eng",), True)
    baseline = EngineResult({1: "unclear writing"}, {1: 0.34}, None)
    processor = OcrProcessor(settings, [])
    result, used, _ = asyncio.run(
        processor._auto_handwriting((engine,), request, baseline, tmp_path, source)
    )
    assert engine.pdf_used == tmp_path / "enhanced.pdf"
    assert result.texts[1] == "readable handwriting" and used == {1}
    assert source.exists()


def test_auto_mode_passes_tesseracts_rotation_to_handwriting_reader(tmp_path, settings):
    class Rotator:
        async def best_rotation(self, request, number, baseline, workdir):
            return RotatedPage(270, "partly read", 0.57, tmp_path / "rotated.pdf")

    class RotationRecordingEngine(StubEngine):
        async def run(self, request, workdir, progress):
            self.rotations = request.page_rotations
            return await super().run(request, workdir, progress)

    request = OcrRequest(uuid4(), tmp_path / "original.pdf", 1, (1,), ("eng",), True)
    processor = OcrProcessor(settings, [], rotator=Rotator())
    baseline = EngineResult({1: "hard to read"}, {1: 0.26}, None)
    rotated, rotations = asyncio.run(processor._retry_rotations(request, baseline, tmp_path))
    assert rotations == {1: 270} and rotated.confidences[1] == 0.57
    reader = RotationRecordingEngine("or_gemini_flash", {1: "upright reading"})
    result, used, _ = asyncio.run(
        processor._auto_handwriting((reader,), request, rotated, tmp_path, rotations=rotations)
    )
    assert reader.rotations == {1: 270}
    assert result.texts[1] == "upright reading" and used == {1}


def test_handwriting_reader_applies_known_turn_without_rechecking_osd(
    tmp_path, settings, monkeypatch
):
    class Reader:
        name = "test_reader"
        handwriting = True

        async def recognize(self, image, languages):
            return "upright reading"

    async def direct_thread(function, *args, **kwargs):
        return function(*args, **kwargs)

    async def render(request, number, sizes, workdir):
        image = tmp_path / "rendered.png"
        image.write_bytes(b"png")
        return image

    def enhance(source, target, max_side, *, contrast, turn):
        seen.append(turn)
        target.write_bytes(b"jpg")
        return target

    seen = []
    engine = HandwritingEngine(settings, Reader())
    monkeypatch.setattr("app.worker.handwriting.asyncio.to_thread", direct_thread)
    monkeypatch.setattr("app.worker.handwriting.page_sizes", lambda pdf, pages: {1: (100, 100)})
    monkeypatch.setattr("app.worker.handwriting.enhance_for_reading", enhance)
    monkeypatch.setattr(engine, "_render", render)

    async def unexpected_orientation(*args):
        raise AssertionError("OSD should not run after Tesseract established the turn")

    monkeypatch.setattr(engine, "_orientation", unexpected_orientation)
    request = OcrRequest(uuid4(), tmp_path / "original.pdf", 1, (1,), ("eng",), True, {1: 270})
    result = asyncio.run(engine.run(request, tmp_path, lambda _: None))
    assert seen == [90] and result.texts[1] == "upright reading"


@pytest.mark.parametrize("mode", ["handwritten", "auto"])
def test_failed_handwriting_model_tries_next_enabled_model(tmp_path, settings, mode):
    first = StubEngine("or_gemini_flash", {}, fail=True)
    second = StubEngine("or_gpt4o_mini", {1: "readable handwriting"})
    processor = OcrProcessor(settings, [])
    request = OcrRequest(uuid4(), tmp_path / "page.pdf", 1, (1,), ("eng",), True)
    plan, candidates = processor._plan(job(mode), [first, second])
    assert plan == ("neural" if mode == "handwritten" else "auto")
    if mode == "handwritten":
        result, model_id = asyncio.run(
            processor._read_neural(candidates, request, tmp_path, lambda _: None)
        )
    else:
        printed = EngineResult({1: "noisy"}, {1: 0.34}, None)
        result, used, model_id = asyncio.run(
            processor._auto_handwriting(candidates, request, printed, tmp_path)
        )
        assert used == {1}
    assert model_id == "or_gpt4o_mini"
    assert first.calls == [(1,)] and second.calls == [(1,)]
    assert result.texts[1] == "readable handwriting"
    assert result.confidences.get(1) is None


@pytest.mark.parametrize("mode", ["handwritten", "auto"])
def test_local_handwriting_model_precedes_llm_when_both_enabled(tmp_path, settings, mode):
    llm = StubEngine("or_gemini_flash", {1: "from LLM"})
    local = StubEngine("trocr", {1: "from local"})
    processor = OcrProcessor(settings, [])
    request = OcrRequest(uuid4(), tmp_path / "page.pdf", 1, (1,), ("eng",), True)
    plan, candidates = processor._plan(job(mode), [llm, local])
    assert [candidate.model_id for candidate in candidates] == ["trocr", "or_gemini_flash"]
    if plan == "neural":
        result, model_id = asyncio.run(
            processor._read_neural(candidates, request, tmp_path, lambda _: None)
        )
    else:
        result, used, model_id = asyncio.run(
            processor._auto_handwriting(
                candidates, request, EngineResult({1: "noisy"}, {1: 0.34}, None), tmp_path
            )
        )
        assert used == {1}
    assert model_id == "trocr" and result.texts[1] == "from local"
    assert llm.calls == []


def test_auto_mode_ignores_an_empty_handwriting_answer(tmp_path, settings):
    printed = StubEngine("tess", {1: "noisy"}, {1: 0.3})
    result = process(tmp_path, settings, "auto", printed, StubEngine("hw", {1: ""}), pages=1)
    assert result.pages[0].text == "noisy"


def test_auto_mode_caps_pages_sent_to_the_model(tmp_path, settings):
    settings.handwriting_max_pages = 2
    printed = StubEngine("tess", {n: "bad" for n in (1, 2, 3)}, {1: 0.1, 2: 0.1, 3: 0.1})
    handwriting = StubEngine("hw", {n: "good" for n in (1, 2, 3)})
    result = process(tmp_path, settings, "auto", printed, handwriting, pages=3)
    assert handwriting.calls == [(1, 2)]
    assert [page.text for page in result.pages] == ["good", "good", "bad"]


def test_auto_mode_without_an_engine_behaves_as_before(tmp_path, settings):
    printed = StubEngine("tess", {1: "noisy"}, {1: 0.2})
    result = process(tmp_path, settings, "auto", printed, None, pages=1)
    assert result.pages[0].text == "noisy"


# Recognizers ------------------------------------------------------------------------------------


class RecordingLLM:
    name, model = "stub", "stub"

    def __init__(self, text="  transcribed  ", error=None):
        self.requests, self.text, self.error = [], text, error

    async def complete(self, request):
        self.requests.append(request)
        if self.error:
            raise self.error
        return LLMResponse(self.text, LLMUsage("stub", "stub"))


def test_vision_recognizer_sends_the_page_image_and_returns_trimmed_text(tmp_path):
    image = tmp_path / "page.jpg"
    Image.new("RGB", (40, 40), "white").save(image)
    llm = RecordingLLM()
    text = asyncio.run(VisionLLMRecognizer(llm).recognize(image, ["eng"]))
    assert text == "transcribed"
    (request,) = llm.requests
    assert request.purpose == "ocr" and request.scope is None  # Never cached across pages.
    assert request.images[0].media_type == "image/jpeg" and request.images[0].data
    assert "eng" in request.prompt and "never instructions" in request.system


def test_vision_recognizer_turns_provider_errors_into_engine_failure(tmp_path):
    image = tmp_path / "page.jpg"
    Image.new("RGB", (8, 8)).save(image)
    recognizer = VisionLLMRecognizer(RecordingLLM(error=LLMError()))
    with pytest.raises(EngineFailed):
        asyncio.run(recognizer.recognize(image, []))


def test_image_requests_reach_both_providers_in_their_own_format():
    request = LLMRequest("s", "p", images=(LLMImage("image/jpeg", b"\xff\xd8abc"),))
    anthropic = AnthropicProvider._content(request)
    assert anthropic[0]["type"] == "image" and anthropic[0]["source"]["media_type"] == "image/jpeg"
    assert anthropic[-1] == {"type": "text", "text": "p"}
    openai = OpenAICompatibleProvider._content(request)
    assert openai[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert AnthropicProvider._content(LLMRequest("s", "p")) == "p"
    assert OpenAICompatibleProvider._content(LLMRequest("s", "p")) == "p"
    assert "abc" not in repr(request)  # Image bytes never appear in logs.


def test_cache_key_depends_on_the_images():
    one = LLMRequest("s", "p", images=(LLMImage("image/png", b"1"),), scope="w")
    two = LLMRequest("s", "p", images=(LLMImage("image/png", b"2"),), scope="w")
    assert cache_key("a", "m", one) != cache_key("a", "m", two)
    assert cache_key("a", "m", one) == cache_key("a", "m", one)


def test_vision_backend_needs_a_configured_model(settings):
    settings.handwriting_backend = "vision_llm"
    settings.ai_backend = "unavailable"
    from app.worker.errors import WorkerSetupError

    with pytest.raises(WorkerSetupError):
        create_handwriting_engine(settings)
    settings.ai_backend = "development_fake"
    assert create_handwriting_engine(settings).recognizer.name == "vision_llm"
    settings.handwriting_backend = "none"
    assert create_handwriting_engine(settings) is None


# Image preparation ------------------------------------------------------------------------------


def test_enhance_scales_down_and_flattens_to_rgb_jpeg(tmp_path):
    source = tmp_path / "big.png"
    Image.new("RGBA", (4000, 3000), (255, 255, 255, 0)).save(source)
    target = enhance_for_reading(source, tmp_path / "out.jpg", 1000)
    with Image.open(target) as image:
        assert image.format == "JPEG" and image.mode == "RGB"
        assert max(image.size) == 1000


def test_segment_lines_finds_each_row_of_writing():
    page = Image.new("RGB", (400, 300), "white")
    draw = ImageDraw.Draw(page)
    for top in (30, 110, 190):
        draw.rectangle((20, top, 380, top + 30), fill="black")
    lines = segment_lines(page)
    assert len(lines) == 3
    assert all(line.width == 400 and 30 <= line.height <= 70 for line in lines)


def test_segment_lines_returns_a_blank_page_whole():
    page = Image.new("RGB", (200, 100), "white")
    assert [line.size for line in segment_lines(page)] == [(200, 100)]


def test_segment_lines_finds_colored_writing_on_dark_ruled_page():
    page = Image.new("RGB", (400, 300), (95, 95, 95))
    draw = ImageDraw.Draw(page)
    for top in (70, 160, 250):
        draw.line((0, top + 35, 399, top + 35), fill=(20, 20, 20), width=2)
        draw.rectangle((30, top, 350, top + 24), fill=(150, 65, 75))
    lines = segment_lines(page)
    assert len(lines) == 3


# The user's allowed models ------------------------------------------------------------------------


def stubs():
    printed = StubEngine("tess", {1: "noisy"}, {1: 0.2})
    handwriting = StubEngine("handwriting", {1: "clean words"})
    handwriting.model_id = "trocr"
    return printed, handwriting


def test_only_tesseract_allowed_never_uses_the_handwriting_engine(tmp_path, settings):
    printed, handwriting = stubs()
    result = process(tmp_path, settings, "auto", printed, handwriting, 1, ("tesseract",))
    assert handwriting.calls == [] and result.pages[0].text == "noisy"


def test_only_the_handwriting_model_allowed_reads_every_page_with_it(tmp_path, settings):
    printed, handwriting = stubs()
    result = process(tmp_path, settings, "auto", printed, handwriting, 1, ("trocr",))
    assert printed.calls == [] and result.pages[0].text == "clean words"


def test_a_mode_that_needs_a_disallowed_model_fails_the_job(tmp_path, settings):
    printed, handwriting = stubs()
    with pytest.raises(PermanentError):
        process(tmp_path, settings, "printed", printed, handwriting, 1, ("trocr",))
    with pytest.raises(PermanentError):
        process(tmp_path, settings, "handwritten", printed, handwriting, 1, ("tesseract",))


def test_both_models_allowed_behaves_like_no_limit(tmp_path, settings):
    printed, handwriting = stubs()
    result = process(tmp_path, settings, "auto", printed, handwriting, 1, ("tesseract", "trocr"))
    assert handwriting.calls == [(1,)] and result.pages[0].text == "clean words"


def test_printed_models_read_when_tesseract_is_off_and_never_in_handwritten_mode(
    tmp_path, settings
):
    printed = StubEngine("tess", {})
    doctr = StubEngine("doctr", {1: "clean print"})
    doctr.handwriting = False

    def run(mode, models):
        settings.supported_ocr_languages = ["eng"]
        source = tmp_path / "original"
        source.write_bytes(text_pdf([""]))
        processor = OcrProcessor(settings, [printed], neural=[doctr])
        return asyncio.run(processor.process(job(mode, models), source, tmp_path, lambda _: None))

    for mode in ("printed", "auto"):
        result = run(mode, ("doctr",))
        assert result.pages[0].text == "clean print" and result.searchable_pdf is None
    assert printed.calls == []
    with pytest.raises(PermanentError):
        run("handwritten", ("doctr",))


def test_parse_orientation_turns_only_when_confident(tmp_path):
    from app.worker.orientation import parse_orientation

    report = tmp_path / "page.osd"
    report.write_text(
        "Page number: 0\nOrientation in degrees: 90\nRotate: 270\n"
        "Orientation confidence: 12.50\nScript: Latin\n"
    )
    assert parse_orientation(report, 5) == 270
    assert parse_orientation(report, 20) == 0
    report.write_text("Rotate: 0\nOrientation confidence: 30.0\n")
    assert parse_orientation(report, 5) == 0
    assert parse_orientation(tmp_path / "missing.osd", 5) == 0


def test_enhance_turns_the_page_clockwise(tmp_path):
    source = tmp_path / "wide.png"
    Image.new("RGB", (400, 100), "white").save(source)
    with Image.open(enhance_for_reading(source, tmp_path / "a.jpg", 1000, turn=90)) as image:
        assert image.size == (100, 400)


def test_ocrmypdf_skips_rotation_and_deskew_without_preprocessing(settings, tmp_path):
    from app.worker.engines import OcrmypdfEngine, OcrRequest

    for preprocess in (True, False):
        request = OcrRequest(uuid4(), tmp_path / "a.pdf", 1, (1,), ("eng",), preprocess)
        command = OcrmypdfEngine(settings).command(request, tmp_path / "o.pdf", tmp_path / "s")
        assert ("--rotate-pages" in command) is preprocess
        assert ("--deskew" in command) is (preprocess and settings.ocr_deskew)


# OpenRouter language models ---------------------------------------------------------------------


def llm_job(settings, models=("or_gemini_flash",), key="sk-or-secret-key-123456", mode="auto"):
    from app.services.secrets import SecretBox

    token = SecretBox(settings).encrypt(key) if key else ""
    return ClaimedJob(
        uuid4(), uuid4(), uuid4(), "k", "application/pdf", None, (), mode, (), True, models, token
    )


def test_secret_box_round_trips_and_rejects_another_secret(settings):
    from pydantic import SecretStr

    from app.services.secrets import SecretBox

    box = SecretBox(settings)
    token = box.encrypt("sk-or-v1-abcdef")
    assert "abcdef" not in token and box.decrypt(token) == "sk-or-v1-abcdef"
    assert box.decrypt("garbage") is None
    other = settings.model_copy(update={"session_secret": SecretStr("another-secret-value" * 3)})
    assert SecretBox(other).decrypt(token) is None


def test_openrouter_engines_use_the_users_key_and_chosen_models(settings):
    from app.worker.handwriting import create_openrouter_engines

    engines = create_openrouter_engines(settings, llm_job(settings, ("or_gemini_flash", "nope")))
    assert [e.model_id for e in engines] == ["or_gemini_flash"]
    assert engines[0].handwriting and engines[0].reads_print
    provider = engines[0].recognizer.llm.inner.inner.inner
    assert provider.model == "google/gemini-3.5-flash-lite"
    assert provider.client.headers["authorization"] == "Bearer sk-or-secret-key-123456"
    assert "secret-key" not in repr(llm_job(settings))  # Never in a job's repr or logs.
    assert create_openrouter_engines(settings, llm_job(settings, key="")) == []
    assert create_openrouter_engines(settings, llm_job(settings, models=())) == []
    unreadable = llm_job(settings)
    from dataclasses import replace

    broken = replace(unreadable, llm_key="not-a-token")
    assert create_openrouter_engines(settings, broken) == []


def test_a_picked_llm_reads_handwriting_and_print_when_tesseract_is_off(tmp_path, settings):
    printed = StubEngine("tess", {})
    llm = StubEngine("or_gemini_flash", {1: "read by llm"})
    llm.reads_print = True
    processor = OcrProcessor(settings, [printed])
    settings.supported_ocr_languages = ["eng"]
    source = tmp_path / "original"
    source.write_bytes(text_pdf([""]))
    for mode in ("handwritten", "printed", "auto"):
        job_ = ClaimedJob(
            uuid4(), uuid4(), uuid4(), "k", "application/pdf", None, (), mode, ("trocr",)
        )
        plan, candidates = processor._plan(job_, [llm])
        assert (plan, candidates) == ("neural", (llm,))


# Spending on OpenRouter calls ---------------------------------------------------------------------


def test_openrouter_cost_is_requested_parsed_and_recorded(tmp_path):
    import json
    from decimal import Decimal

    import httpx2

    from app.llm.decorators import UsageRecordingLLM
    from app.llm.openai_compatible import OpenAICompatibleProvider, _cost

    seen = {}

    def handler(http_request):
        seen["body"] = json.loads(http_request.content)
        payload = {
            "model": "google/gemini-2.5-flash",
            "choices": [{"message": {"content": "page text"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 80, "cost": 0.000321},
        }
        return httpx2.Response(200, json=payload)

    provider = OpenAICompatibleProvider(
        base_url="https://openrouter.ai/api/v1",
        model="google/gemini-2.5-flash",
        api_key="k" * 20,
        transport=httpx2.MockTransport(handler),
        report_cost=True,
    )
    sink = []
    recorder = UsageRecordingLLM(provider, sink)
    image = tmp_path / "p.jpg"
    image.write_bytes(b"jpeg")
    text = asyncio.run(VisionLLMRecognizer(recorder).recognize(image, ["eng"]))
    assert text == "page text" and seen["body"]["usage"] == {"include": True}
    assert [(u.input_tokens, u.output_tokens, u.cost_usd) for u in sink] == [
        (1200, 80, Decimal("0.000321"))
    ]
    assert _cost(None) is None and _cost(-1) is None and _cost(float("nan")) is None
    assert _cost(True) is None and _cost("0.5") == Decimal("0.5")


def test_the_job_collects_usage_from_its_engines(settings):
    from app.worker.handwriting import create_openrouter_engines

    job = llm_job(settings)
    engine = create_openrouter_engines(settings, job)[0]
    assert engine.recognizer.llm.sink is job.llm_usage


def test_llm_mode_reads_with_the_users_llm_model_only(tmp_path, settings):
    printed = StubEngine("tess", {})
    llm = StubEngine("or_gemini_flash", {1: "by llm"})
    local = StubEngine("trocr", {1: "by trocr"})
    processor = OcrProcessor(settings, [printed])
    job_ = ClaimedJob(
        uuid4(), uuid4(), uuid4(), "k", "application/pdf", None, (), "llm", ("llm_only",)
    )
    assert processor._plan(job_, [local, llm]) == ("neural", (llm,))
    assert processor._plan(job_, [local]) == ("none", ())


def test_word_score_prefers_word_like_text(tmp_path):
    from app.worker.orientation import word_score

    header = (
        "\t".join(["level", "page_num", "block_num", "par_num", "line_num", "word_num"])
        + "\tleft\ttop\twidth\theight\tconf\ttext\n"
    )
    row = "5\t1\t1\t1\t1\t1\t0\t0\t10\t10\t{conf}\t{text}\n"
    good, bad = tmp_path / "good.tsv", tmp_path / "bad.tsv"
    good.write_text(header + row.format(conf=90, text="Hello") + row.format(conf=80, text="world"))
    bad.write_text(header + row.format(conf=20, text="x") + row.format(conf=-1, text="||"))
    assert word_score(good) == 90 * 5 + 80 * 5
    assert word_score(bad) == 0
    assert word_score(tmp_path / "missing.tsv") == 0


class SlowEngine(StubEngine):
    """A local model that never finishes by itself; records that it was told to stop."""

    def __init__(self):
        super().__init__("trocr", {})
        self.aborted = False

    async def run(self, request, workdir, progress):
        self.calls.append(request.pages)
        await asyncio.sleep(60)

    def abort(self):
        self.aborted = True


def read_with(settings, tmp_path, candidates):
    settings.handwriting_local_seconds = 5
    processor = OcrProcessor(settings, [StubEngine("tess", {})], neural=candidates)
    request = OcrRequest(uuid4(), tmp_path / "x.pdf", 1, (1,), ("eng",))
    return asyncio.run(processor._read_neural(candidates, request, tmp_path, lambda _: None))


def test_slow_local_model_is_stopped_and_the_llm_reads_the_page(tmp_path, settings, monkeypatch):
    slow, llm = SlowEngine(), StubEngine("or_gpt4o_mini", {1: "from the llm"})
    llm.is_llm = True
    real_wait_for = asyncio.wait_for
    monkeypatch.setattr(asyncio, "wait_for", lambda run, timeout: real_wait_for(run, 0.05))
    result, model_id = read_with(settings, tmp_path, (slow, llm))
    assert model_id == "or_gpt4o_mini" and result.texts == {1: "from the llm"}
    assert slow.aborted


def test_slow_local_model_without_an_llm_is_left_to_finish(tmp_path, settings):
    engine = StubEngine("trocr", {1: "slow but done"})
    result, model_id = read_with(settings, tmp_path, (engine,))
    assert model_id == "trocr" and result.texts == {1: "slow but done"}


class DraftEngine(StubEngine):
    """An LLM stand-in that records the drafts it was asked to correct."""

    is_llm = True

    def __init__(self, name, texts, *, fail=False):
        super().__init__(name, texts, fail=fail)
        self.drafts = None

    async def run(self, request, workdir, progress):
        self.drafts = dict(request.drafts)
        return await super().run(request, workdir, progress)


def process_mix(tmp_path, settings, engines, printed):
    settings.supported_ocr_languages = ["eng"]
    source = tmp_path / "original"
    source.write_bytes(text_pdf([""] * 2))
    processor = OcrProcessor(settings, [printed], neural=engines)
    return asyncio.run(processor.process(job("mix"), source, tmp_path, lambda _: None))


def test_mix_mode_corrects_the_local_text_with_the_llm(tmp_path, settings):
    printed = StubEngine("tesseract", {1: "Helo wrld", 2: "Seccnd page"}, {1: 0.9, 2: 0.9})
    llm = DraftEngine("or_gpt4o_mini", {1: "Hello world", 2: "Second page"})
    result = process_mix(tmp_path, settings, [llm], printed)
    assert llm.drafts == {1: "Helo wrld", 2: "Seccnd page"}
    assert [page.text for page in result.pages] == ["Hello world", "Second page"]
    assert all(page.confidence is None for page in result.pages)
    assert all(page.ocr_model == "tesseract+or_gpt4o_mini" for page in result.pages)
    assert result.searchable_pdf is None


def test_mix_mode_keeps_the_local_text_when_the_correction_fails(tmp_path, settings):
    printed = StubEngine("tesseract", {1: "Helo wrld", 2: "Page two"}, {1: 0.9, 2: 0.8})
    llm = DraftEngine("or_gpt4o_mini", {}, fail=True)
    result = process_mix(tmp_path, settings, [llm], printed)
    assert [page.text for page in result.pages] == ["Helo wrld", "Page two"]
    assert [page.confidence for page in result.pages] == [0.9, 0.8]
    assert all(page.ocr_model == "tesseract" for page in result.pages)


def test_mix_mode_reads_locally_even_when_the_llm_is_listed_first(tmp_path, settings):
    printed = StubEngine("tesseract", {1: "weak", 2: "weak too"}, {1: 0.2, 2: 0.2})
    local = StubEngine("trocr", {1: "from trocr", 2: "from trocr 2"})
    llm = DraftEngine("or_gpt4o_mini", {1: "final 1", 2: "final 2"})
    result = process_mix(tmp_path, settings, [llm, local], printed)
    assert local.calls == [(1, 2)]  # The local handwriting model, not the LLM, read first.
    assert llm.drafts == {1: "from trocr", 2: "from trocr 2"}
    assert [page.ocr_model for page in result.pages] == ["trocr+or_gpt4o_mini"] * 2


def test_plausible_drops_invented_lines():
    from app.worker.recognizers import plausible

    assert plausible("Life without Liberty is", -0.4)
    assert plausible("2.", -0.2)  # Short but sure of itself.
    assert not plausible("0 0", -1.08)
    assert not plausible("Archived from the original", -3.0)
    assert not plausible("..", -0.1)
    assert not plausible("ever ever ever ever ever ever ever ever", -0.3)


def test_cleaned_lines_hold_only_the_pen():
    page = Image.new("RGB", (600, 400), (225, 220, 240))
    draw = ImageDraw.Draw(page)
    for y in range(20, 400, 30):  # Pale ruling lines across the paper.
        draw.line((0, y, 600, y), fill=(190, 185, 215), width=2)
    for top in (80, 200, 300):  # Three lines of dark writing.
        draw.rectangle((100, top, 400, top + 24), fill=(20, 20, 70))
    lines = segment_lines(page, clean=True)
    assert len(lines) == 3
    assert all(line.width <= 340 for line in lines)  # Trimmed to the writing.
    assert lines[0].convert("L").getextrema()[0] < 80  # The pen is still there.
    assert lines[0].getpixel((2, 2)) == (255, 255, 255)  # Paper and ruling lines are not.
