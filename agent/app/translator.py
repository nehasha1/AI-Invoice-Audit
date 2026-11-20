"""Translation agent: one LLM call detects the language, translates to English and rates its own confidence."""

import logging

from .llm import ask_llm, load_prompt, parse_json_reply
from .settings import settings

log = logging.getLogger("agent.translator")


def translate_to_english(text: str) -> tuple[str, str, float]:
    """Returns (language code, English text, confidence 0-1). English text passes through unchanged."""
    prompt = load_prompt("translate")
    reply = ask_llm(
        settings.model_translation,
        prompt["system"],
        prompt["user"].replace("{text}", text),
    )
    try:
        data = parse_json_reply(reply)
        language = str(data["language"]).strip().lower()
        translated = str(data["translated_text"]).strip()
        confidence = float(data["confidence"])
    except Exception as exc:
        raise ValueError(f"translation reply was not the expected JSON: {exc}") from exc
    if not translated:
        raise ValueError("empty translation")
    return language, translated, min(1.0, max(0.0, confidence))
