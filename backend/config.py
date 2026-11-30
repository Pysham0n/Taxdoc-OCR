import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _env(key: str, default: str | None = None, required: bool = False) -> str | None:
    value = os.getenv(key, default)
    if required and not value:
        raise ValueError(f"Environment variable {key} is not set")
    return value


@dataclass(frozen=True)
class Settings:
    # OpenRouter (LLM, through LangChain)
    openrouter_api_key: str = field(default_factory=lambda: _env("OPENROUTER_API_KEY", required=True))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "mistralai/mistral-large-4-0"))
    llm_timeout: int = field(default_factory=lambda: int(_env("LLM_TIMEOUT", "90")))
    llm_max_concurrency: int = field(default_factory=lambda: int(_env("LLM_MAX_CONCURRENCY", "5")))

    # Mistral OCR
    mistral_api_key: str = field(default_factory=lambda: _env("MISTRAL_API_KEY", required=True))
    ocr_model: str = field(default_factory=lambda: _env("OCR_MODEL", "mistral-ocr-latest"))
    ocr_timeout_ms: int = field(default_factory=lambda: int(_env("OCR_TIMEOUT_MS", "120000")))
    ocr_max_concurrency: int = field(default_factory=lambda: int(_env("OCR_MAX_CONCURRENCY", "4")))

    max_pdf_pages: int = field(default_factory=lambda: int(_env("MAX_PDF_PAGES", "20")))


# LangSmith tracing is configured purely through its own env vars, which
# LangChain and `langsmith.traceable` read directly:
#   LANGSMITH_TRACING=true  LANGSMITH_API_KEY=...  LANGSMITH_PROJECT=taxdoc-ocr
