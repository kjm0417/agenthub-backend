"""Model choices from CLI aliases and Codex's non-secret local cache."""
import json
import os
import re
from pathlib import Path

from fastapi import HTTPException

LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")

# 모델별 비용 ($/1M tokens)
MODEL_COSTS = {
    "claude-3-5-sonnet": {"input": 3, "output": 15},
    "claude-3-5-haiku": {"input": 0.80, "output": 4},
    "claude-3-opus": {"input": 15, "output": 75},
    "sonnet": {"input": 3, "output": 15},
    "haiku": {"input": 0.80, "output": 4},
    "opus": {"input": 15, "output": 75},
}


def parse_antigravity(output: str) -> list[dict]:
    """Read the slug/display-name rows emitted by `agy models`."""
    models = []
    seen = set()
    for line in output.splitlines():
        match = re.fullmatch(r"([a-z0-9][a-z0-9._-]*)[\t ]{1,}(.+)", line.strip())
        if not match or match[1] in seen:
            continue
        slug, name = match.groups()
        seen.add(slug)
        models.append({"id": slug, "name": name.strip(), "group": slug, "efforts": []})
    return models


def parse_openai(data: dict) -> list[dict]:
    entries = data.get("models")
    if not isinstance(entries, list):
        raise ValueError("Invalid model catalog")
    models = []
    for item in entries:
        if not isinstance(item, dict) or item.get("visibility") != "list" or not item.get("slug"):
            continue
        slug = item["slug"]
        raw = item.get("supported_reasoning_levels", item.get("supported_reasoning_efforts", []))
        levels = [r.get("effort", r.get("reasoning_effort")) if isinstance(r, dict) else r
                  for r in raw] if isinstance(raw, list) else []
        models.append({"id": slug, "group": slug, "name": item.get("display_name") or slug,
                       "description": item.get("description") or "",
                       "efforts": [x for x in LEVELS if x in levels],
                       "default_effort": item.get("default_reasoning_level")})
    return models


def local_models(provider: str) -> list[dict]:
    models = [{"id": "default", "name": "CLI default", "group": "default", "efforts": []}]
    if provider == "anthropic":
        models.extend({"id": slug, "name": f"Claude {slug.title()}", "group": slug,
                       "efforts": ["low", "medium", "high"] if slug in ("opus", "sonnet") else [],
                       "cost": MODEL_COSTS.get(slug)}
                      for slug in ("sonnet", "haiku", "opus"))
    elif provider == "openai":
        root = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
        try:
            data = json.loads((root / "models_cache.json").read_text(encoding="utf-8"))
            models.extend(parse_openai(data))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return models


def validate_choice(models: list[dict], slug: str, effort: str | None):
    selected = next((item for item in models if item["id"] == slug), None)
    # Treat empty string effort same as None (no effort specified)
    effective_effort = effort if effort else None
    if selected is None or (effective_effort is not None and effective_effort not in selected["efforts"]):
        raise HTTPException(400, "This model or reasoning effort is unavailable. Choose an option from the catalog.")
    return selected
