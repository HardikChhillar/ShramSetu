import json
from functools import lru_cache
from pathlib import Path

LANGUAGES = ("en", "hi")
LOCALES = Path(__file__).parent.parent / "locales"


@lru_cache
def catalogue(lang: str) -> dict[str, str]:
    data: dict[str, str] = json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))
    return data


def translate(lang: str, key: str) -> str:
    return catalogue(lang).get(key) or catalogue("en").get(key, key)
