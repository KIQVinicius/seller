import os
from dotenv import load_dotenv
from pathlib import Path

load_dotenv(Path(__file__).parent / ".env")


def _base_url() -> str:
    return os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")


def _model_smart() -> str:
    return os.getenv("OLLAMA_MODEL_SMART", "qwen3.5:9b")


def _model_fast() -> str:
    return os.getenv("OLLAMA_MODEL_FAST", "qwen3.5:4b")


def llm_smart():
    """High-reasoning model — used for triage, analysis, JSON output."""
    try:
        from crewai import LLM
        return LLM(model=f"ollama/{_model_smart()}", base_url=_base_url())
    except ImportError:
        return None


def llm_fast():
    """Fast model — used for response generation agents."""
    try:
        from crewai import LLM
        return LLM(model=f"ollama/{_model_fast()}", base_url=_base_url())
    except ImportError:
        return None
