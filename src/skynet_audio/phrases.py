"""Server-side phrase matching for transcript and recording validation."""

import re


def tokens(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[а-яa-z0-9]+", text.casefold().replace("ё", "е")))


def phrase_in(text: str, phrases: list[str]) -> str | None:
    words = tokens(text)
    for phrase in phrases:
        pattern = tokens(phrase)
        if pattern and any(
            words[i : i + len(pattern)] == pattern
            for i in range(len(words) - len(pattern) + 1)
        ):
            return phrase
    return None
