"""Which readers read a job's pages: one strategy per OCR mode (Strategy pattern).

`plan_reading` sorts out the readers a job may use once (`Readers`) and hands them to the
strategy registered for the job's `ocr_mode`. Adding a mode means adding a strategy to `PLANNERS`;
the processor (`app/worker/ocr.py`) only executes the resulting `ReadingPlan`.
"""

from typing import Literal, NamedTuple, Protocol

from app.services.llm_models import LLM_BY_ID
from app.services.ocr_models import BY_ID

PlanKind = Literal["printed", "neural", "auto", "none"]


class ReadingPlan(NamedTuple):
    """ "printed": Tesseract only. "neural": a candidate reads every page. "auto": Tesseract,
    then a candidate for the pages it is unsure about. "none": nothing may read this job."""

    kind: PlanKind
    candidates: tuple = ()


NO_READER = ReadingPlan("none")
PRINTED = ReadingPlan("printed")


def is_llm(engine) -> bool:
    return engine.is_llm or engine.model_id in LLM_BY_ID


class Readers:
    """The readers one job may use.

    `job.ocr_models` is what the uploader switched on; empty means no limit. Engines whose id is
    not in the Settings catalog (the vision model) are controlled by configuration only.
    """

    def __init__(self, job, neural):
        self.neural = tuple(neural)
        self.tesseract = self._allowed(job, "tesseract")
        allowed = [engine for engine in self.neural if self._allowed(job, engine.model_id)]
        # Local models before LLMs, so an LLM is only the fallback.
        by_cost = lambda engine: is_llm(engine)  # noqa: E731
        self.writers = tuple(sorted((e for e in allowed if e.handwriting), key=by_cost))
        self.printers = tuple(sorted((e for e in allowed if e.reads_print), key=by_cost))
        self.llms = tuple(engine for engine in self.neural if is_llm(engine))

    @staticmethod
    def _allowed(job, model_id) -> bool:
        return not job.ocr_models or model_id in job.ocr_models or model_id not in BY_ID

    @property
    def local_writers(self):
        return tuple(engine for engine in self.writers if not is_llm(engine))

    @property
    def local_printers(self):
        return tuple(engine for engine in self.printers if not is_llm(engine))


class ModePlanner(Protocol):
    def plan(self, readers: Readers) -> ReadingPlan: ...


def neural_or_none(candidates) -> ReadingPlan:
    return ReadingPlan("neural", tuple(candidates)) if candidates else NO_READER


class AutoPlanner:
    """Tesseract first, a handwriting reader for the pages it is unsure about. With
    `local_only` no LLM takes part (Auto-mix: the LLM corrects afterwards instead)."""

    def __init__(self, *, local_only: bool = False):
        self.local_only = local_only

    def plan(self, readers: Readers) -> ReadingPlan:
        writers = readers.local_writers if self.local_only else readers.writers
        printers = readers.local_printers if self.local_only else readers.printers
        if readers.tesseract:
            return ReadingPlan("auto", writers) if writers else PRINTED
        return neural_or_none(printers or writers)


class PrintedPlanner:
    """Tesseract, or the printed-text models when Tesseract is switched off."""

    def plan(self, readers: Readers) -> ReadingPlan:
        return PRINTED if readers.tesseract else neural_or_none(readers.printers)


class HandwrittenPlanner:
    def plan(self, readers: Readers) -> ReadingPlan:
        return neural_or_none(readers.writers)


class LlmPlanner:
    """Every page is read by the job's LLM model."""

    def plan(self, readers: Readers) -> ReadingPlan:
        return neural_or_none(readers.llms)


PLANNERS: dict[str, ModePlanner] = {
    "auto": AutoPlanner(),
    "printed": PrintedPlanner(),
    "handwritten": HandwrittenPlanner(),
    "llm": LlmPlanner(),
    "mix": AutoPlanner(local_only=True),
}


def plan_reading(job, neural) -> ReadingPlan:
    return PLANNERS[job.ocr_mode].plan(Readers(job, neural))
