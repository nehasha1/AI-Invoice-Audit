"""LLM access through LiteLLM with a disposable Redis cache (key: llm:{sha256(prompt)})."""

import hashlib
import json
import logging
from functools import lru_cache

import litellm
import redis
import yaml

from .settings import settings

log = logging.getLogger("agent.llm")

cache = redis.Redis.from_url(
    settings.redis_url, socket_timeout=3, socket_connect_timeout=3
)


@lru_cache(maxsize=1)
def load_config() -> tuple[dict, dict]:
    """(personas, prompts) from config/personas.yaml and config/prompts.yaml, read once."""

    with open(settings.config_dir / "personas.yaml", encoding="utf-8") as fh:
        personas = yaml.safe_load(fh)

    with open(settings.config_dir / "prompts.yaml", encoding="utf-8") as fh:
        prompts = yaml.safe_load(fh)

    return personas, prompts


def load_prompt(name: str) -> dict:
    """Returns {"system": persona text, "user": prompt template} for a prompt in config/prompts.yaml."""

    personas, prompts = load_config()

    return {
        "system": personas[prompts[name]["persona"]].strip(),
        "user": prompts[name]["user"],
    }


def ask_llm(model: str, system: str, user: str, max_tokens: int = 4000) -> str:

    key = (
        "llm:"
        + hashlib.sha256(json.dumps([model, system, user]).encode("utf-8")).hexdigest()
    )

    try:
        hit = cache.get(key)

        if hit is not None:
            return hit.decode("utf-8")

    except Exception as exc:  # the cache is disposable: never fail because of it
        log.warning("redis read failed: %s", exc)

    resp = litellm.completion(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_tokens=max_tokens,
        temperature=0,
        aws_region_name=settings.aws_region,
        num_retries=2,
        timeout=120,
    )

    text = (resp.choices[0].message.content or "").strip()

    try:
        cache.set(key, text.encode("utf-8"), ex=settings.cache_ttl)

    except Exception as exc:
        log.warning("redis write failed: %s", exc)

    return text


def embed_texts(texts: list[str]) -> list[list[float]]:

    if not texts:
        return []

    response = litellm.embedding(
        model=settings.model_embedding,
        input=texts,
        aws_region_name=settings.aws_region,
    )

    return [item["embedding"] for item in response.data]


def parse_json_reply(reply: str) -> dict:
    """Extract the JSON object from a model reply (tolerates markdown fences and surrounding text)."""

    start, end = reply.find("{"), reply.rfind("}")

    if start == -1 or end <= start:
        raise ValueError("no JSON object in model reply")

    return json.loads(reply[start : end + 1], strict=False)
