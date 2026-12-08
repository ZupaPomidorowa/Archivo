"""Labelled development stand-in for the LLM chat adapter; no model or provider is called."""

from app.services.ports import AIAnswer, SourcePage

FAKE_PREFIX = "DEVELOPMENT FAKE: no language model was used."


class DevelopmentArchiveAI:
    """Implements the ArchiveAI port deterministically, so chat works in demos and tests."""

    backend = service_status = "development_fake"

    async def source_for(self, user_id):
        return "development_fake", None

    async def answer(self, context, question, sources):
        cited = sources[:3]
        lines = [
            FAKE_PREFIX,
            f"These are the {len(cited)} most relevant pages for your question; "
            "open a citation to read the source.",
        ]
        return AIAnswer(
            text="\n\n".join(lines),
            citations=tuple(
                SourcePage(
                    document_id=source.document_id,
                    page_number=source.page_number,
                    revision=source.revision,
                    text=" ".join(source.text.split()[:30]),
                )
                for source in cited
            ),
        )
