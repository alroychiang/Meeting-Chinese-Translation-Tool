"""Local, instant Chinese helpers: word segmentation, pinyin and short English meanings.

Uses jieba (segmentation), pypinyin (tone-marked pinyin) and CC-CEDICT (meanings).
Nothing here touches the network.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from pathlib import Path

import warnings

warnings.filterwarnings("ignore", category=SyntaxWarning)  # jieba's old regex strings
import jieba  # noqa: E402
from pypinyin import Style, lazy_pinyin  # noqa: E402

CJK = re.compile(r"[㐀-鿿]")
DATA_DIR = Path(__file__).resolve().parents[2] / "data"
CEDICT_PATH = DATA_DIR / "cedict.txt"

# simplified word -> list of (numbered pinyin, [definitions])
_CEDICT: dict[str, list[tuple[str, list[str]]]] = {}

_SKIP_DEF = (
    "surname ", "variant of", "old variant", "see ", "cl:", "also written",
    "used in", "erhua variant", "abbr. for", "japanese variant", "also pr.",
)


def load() -> None:
    """Load CC-CEDICT and warm up jieba. Call once at startup."""
    jieba.setLogLevel(logging.WARNING)
    jieba.initialize()
    if _CEDICT or not CEDICT_PATH.exists():
        return
    line_re = re.compile(r"^(\S+) (\S+) \[([^\]]+)\] /(.+)/$")
    with CEDICT_PATH.open(encoding="utf-8") as f:
        for line in f:
            if line.startswith("#"):
                continue
            m = line_re.match(line.strip())
            if not m:
                continue
            _, simp, py, defs = m.groups()
            _CEDICT.setdefault(simp, []).append((py, defs.split("/")))


def _norm_py(py: str) -> str:
    return py.lower().replace("u:", "v").replace(" ", "")


@lru_cache(maxsize=50_000)
def pinyin(word: str) -> str:
    """Tone-marked pinyin for a word, e.g. 方向 -> fāngxiàng."""
    return "".join(lazy_pinyin(word, style=Style.TONE))


def _clean_defs(defs: list[str]) -> list[str]:
    out = []
    for d in (part for item in defs for part in item.split(";")):
        d = d.strip()
        if not d or d.lower().startswith(_SKIP_DEF):
            continue
        d = re.sub(r"\s*\([^)]*\)", "", d).strip()  # drop parenthetical notes
        if d and d not in out:
            out.append(d)
    return out


@lru_cache(maxsize=50_000)
def gloss(word: str) -> str:
    """Short English meaning for a Chinese word, using the reading pypinyin picked."""
    entries = _CEDICT.get(word)
    if entries:
        reading = _norm_py(
            "".join(lazy_pinyin(word, style=Style.TONE3, neutral_tone_with_five=True))
        )
        # Prefer the entry whose reading matches, then common (lower-case) entries.
        ranked = sorted(
            entries,
            key=lambda e: (_norm_py(e[0]) != reading, e[0][:1].isupper()),
        )
        for _, defs in ranked:
            clean = _clean_defs(defs)
            if clean:
                text = "; ".join(clean[:2])
                if len(text) > 36:
                    text = clean[0]
                if len(text) > 36:
                    text = text[:36].rsplit(" ", 1)[0] + "…"
                return text
    # Unknown multi-character word: combine single-character meanings.
    if 1 < len(word) <= 3:
        parts = [gloss(ch) for ch in word]
        if all(parts):
            return " + ".join(p.split(";")[0] for p in parts)
    return ""


def annotate(text: str) -> list[dict]:
    """Split text into words; Chinese words get pinyin ('py') and meaning ('en')."""
    words = []
    for w in jieba.cut(text):
        if CJK.search(w):
            words.append({"w": w, "py": pinyin(w), "en": gloss(w)})
        else:
            words.append({"w": w})
    return words
