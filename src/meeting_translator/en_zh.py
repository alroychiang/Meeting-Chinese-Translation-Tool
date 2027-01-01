"""Instant English -> Chinese word lookup, built offline from CC-CEDICT.

CC-CEDICT is a Chinese -> English dictionary; we index it backwards (English meaning ->
Chinese words) and rank candidates by how common the Chinese word is (jieba's word
frequencies) and how directly it means the English word. `en_zh_overrides.txt` in the
project folder wins over everything, for words you want translated a specific way.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import jieba

from . import chinese

ROOT = Path(__file__).resolve().parents[2]
OVERRIDES = ROOT / "en_zh_overrides.txt"

STOPWORDS = set("""
a an the and or but so if then than that this these those there here it its it's i me my mine
we us our ours you your yours he him his she her they them their is are was were be been being
am do does did doing have has had having will would shall should can could may might must
of in on at to for from by with about as into onto over under up down out off again
not no yes very just also too only even still yet ok okay oh uh um ah yeah like well
what which who whom whose when where why how all any both each few more most other some such
own same one two let let's i'm i'll i've we're we'll we've you're they're don't doesn't didn't
can't won't isn't aren't wasn't weren't s t
look looks get got make made go going want need use take say said see know put give come keep seem feel try really thing things lot kind sort
""".split())

_INDEX: dict[str, list[str]] = {}
_OVERRIDES: dict[str, str] = {}


def _norm(s: str) -> str:
    s = s.lower().strip()
    s = re.sub(r"\([^)]*\)", "", s)  # drop notes in brackets
    s = re.sub(r"^(to|a|an|the)\s+", "", s)
    s = re.sub(r"\s+", " ", s).strip(" .,!?'\"")
    return s


def load() -> None:
    """Build the index (about a second). Call after chinese.load()."""
    if _INDEX:
        return
    freq: dict[str, int] = {}
    jdict = Path(jieba.__file__).parent / "dict.txt"
    for line in jdict.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            freq[parts[0]] = int(parts[1])

    scored: dict[str, list[tuple[float, str]]] = {}
    for zh, entries in chinese._CEDICT.items():  # noqa: SLF001 (same package)
        if len(zh) > 4 or not all(chinese.CJK.match(c) for c in zh):
            continue
        for py, defs in entries:
            if py[:1].isupper():  # proper nouns
                continue
            senses = [_norm(p) for d in defs for p in d.split(";")]
            senses = [s for s in senses if s and not s.startswith(("surname", "variant of", "see ", "cl:", "old variant"))]
            for rank, sense in enumerate(senses):
                if len(sense.split()) > 3:
                    continue
                f = freq.get(zh, 0)
                # common words first; senses listed early mean it more directly;
                # one-character words are often too vague to say on their own
                score = f / (1 + rank) ** 2 * (0.05 if len(zh) == 1 else 1.0)
                scored.setdefault(sense, []).append((score, zh))
    for sense, cands in scored.items():
        best = sorted(cands, reverse=True)
        out: list[str] = []
        for _, zh in best:
            if zh not in out:
                out.append(zh)
            if len(out) == 3:
                break
        _INDEX[sense] = out

    if OVERRIDES.exists():
        for line in OVERRIDES.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                en, zh = (p.strip() for p in line.split("=", 1))
                if en and zh:
                    _OVERRIDES[_norm(en)] = zh


def _variants(word: str) -> list[str]:
    """Simple English word forms: projects -> project, planning -> plan, delayed -> delay."""
    w = word
    out = [w]
    if w.endswith("ies"):
        out.append(w[:-3] + "y")
    if w.endswith("es"):
        out.append(w[:-2])
    if w.endswith("s") and not w.endswith("ss"):
        out.append(w[:-1])
    if w.endswith("ing"):
        out += [w[:-3], w[:-3] + "e"]
        if len(w) > 5 and w[-4] == w[-5]:
            out.append(w[:-4])
    if w.endswith("ed"):
        out += [w[:-2], w[:-1]]
        if len(w) > 4 and w[-3] == w[-4]:
            out.append(w[:-3])
    return out


@lru_cache(maxsize=20_000)
def lookup(phrase: str) -> str | None:
    """Best Chinese for an English word or short phrase, or None."""
    key = _norm(phrase)
    if not key:
        return None
    if key in _OVERRIDES:
        return _OVERRIDES[key]
    if " " in key:
        hit = _INDEX.get(key)
        return hit[0] if hit else None
    for v in _variants(key):
        if v in _OVERRIDES:
            return _OVERRIDES[v]
        hit = _INDEX.get(v)
        if hit:
            return hit[0]
    return None


WORD = re.compile(r"[A-Za-z][A-Za-z'’\-]*")


def terms_in(text: str) -> list[tuple[str, str]]:
    """(english, chinese) for the content words of `text`, in order, longest phrases first."""
    words = WORD.findall(text)
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    i = 0
    while i < len(words):
        matched = False
        for n in (3, 2):  # phrases such as "market share", "follow up"
            if i + n <= len(words):
                phrase = " ".join(words[i:i + n])
                if phrase.lower() in _OVERRIDES or all(
                    w.lower() not in STOPWORDS for w in (words[i], words[i + n - 1])
                ):
                    zh = lookup(phrase)
                    if zh:
                        if phrase.lower() not in seen:
                            out.append((phrase, zh))
                            seen.add(phrase.lower())
                        i += n
                        matched = True
                        break
        if matched:
            continue
        w = words[i]
        if w.lower() not in STOPWORDS and len(w) > 1 and not (w[0].isupper() and i > 0 and w.lower() != w):
            zh = lookup(w)
            if zh and w.lower() not in seen:
                out.append((w, zh))
                seen.add(w.lower())
        i += 1
    return out
