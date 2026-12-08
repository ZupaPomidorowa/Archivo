"""Language models users can pick to read pages through their own OpenRouter key.

The catalog is curated: every entry accepts images. `id` is ours (stored on users and jobs);
`slug` is OpenRouter's model name. A model is used only when the user has saved a key. Page
images are sent to OpenRouter and the model's provider, and are billed to the user's key.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class LlmModel:
    id: str
    name: str
    summary: str
    slug: str


LLM_CATALOG = (
    LlmModel(
        "or_gemini_flash",
        "Gemini 3.5 Flash Lite",
        "Fast and inexpensive; reads handwriting and print, including tables and forms.",
        "google/gemini-3.5-flash-lite",
    ),
    LlmModel(
        "or_gemini_pro",
        "Gemini 3.1 Pro Preview",
        "Most careful reading of messy handwriting and complex layouts; slower and costlier.",
        "google/gemini-3.1-pro-preview",
    ),
    LlmModel(
        "or_gpt4o_mini",
        "GPT-4o mini",
        "Low-cost general reader for clean printed pages and photos.",
        "openai/gpt-4o-mini",
    ),
    LlmModel(
        "or_gpt4o",
        "GPT-4o",
        "Strong all-round reader for mixed print and handwriting.",
        "openai/gpt-4o",
    ),
    LlmModel(
        "or_claude_sonnet",
        "Claude Sonnet",
        "Accurate on handwriting and long pages; follows the layout of the page closely.",
        "anthropic/claude-sonnet-4.5",
    ),
    LlmModel(
        "or_claude_haiku",
        "Claude Haiku",
        "Quick and low-cost reader for printed pages and clear handwriting.",
        "anthropic/claude-haiku-4.5",
    ),
    LlmModel(
        "or_qwen_vl",
        "Qwen2.5 VL 72B",
        "Open-weights vision model; good at documents and many languages.",
        "qwen/qwen2.5-vl-72b-instruct",
    ),
)
LLM_BY_ID = {model.id: model for model in LLM_CATALOG}
