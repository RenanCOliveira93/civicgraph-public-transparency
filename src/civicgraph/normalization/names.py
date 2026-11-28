"""Name normalization for matching. Display names are never rewritten; these are comparison keys."""

from __future__ import annotations

import re
import unicodedata

from rapidfuzz import fuzz

PARTICLES = frozenset({"DA", "DE", "DO", "DAS", "DOS", "E", "D"})
COMPANY_SUFFIXES = (
    "SOCIEDADE ANONIMA", "LIMITADA", "LTDA", "EIRELI", "S A", "SA", "ME", "EPP", "MEI", "SS", "SLU",
)  # fmt: skip
_NON_ALNUM = re.compile(r"[^A-Z0-9 ]+")
_SPACES = re.compile(r"\s+")


def fold(text: str) -> str:
    """Uppercase, strip accents and punctuation, collapse spaces."""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(c for c in decomposed if not unicodedata.combining(c)).upper()
    return _SPACES.sub(" ", _NON_ALNUM.sub(" ", ascii_text)).strip()


def person_name_key(name: str) -> str:
    """'José Carlos da Silva' -> 'JOSE CARLOS SILVA' (particles dropped)."""
    return " ".join(t for t in fold(name).split() if t not in PARTICLES)


def company_name_key(name: str) -> str:
    """'Construtora Horizonte Ltda.' and 'CONSTRUTORA HORIZONTE LIMITADA' -> 'CONSTRUTORA HORIZONTE'."""
    key = f" {fold(name)} "
    for suffix in COMPANY_SUFFIXES:
        key = key.replace(f" {suffix} ", " ")
    return key.strip()


def name_similarity(a: str, b: str) -> float:
    """Token-order-insensitive similarity in [0, 1] on folded keys."""
    return fuzz.token_sort_ratio(a, b) / 100.0


def display_quality(name: str) -> tuple[int, int]:
    """Prefer mixed-case, accented names (as portals print them) over upper-case registry dumps."""
    has_lower = any(c.islower() for c in name)
    has_accent = any(unicodedata.combining(c) for c in unicodedata.normalize("NFKD", name))
    return (int(has_lower) + int(has_accent), len(name))
