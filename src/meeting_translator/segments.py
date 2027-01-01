"""Turns the Soniox token stream into utterance segments.

Each segment holds what was said (originals, may mix Chinese and English) plus its
translations: target "en" (from Chinese speech) and target "zh" (from English speech).

Soniox sends translation tokens shortly after the original tokens they translate, but
not 1-to-1 aligned. We attach translations to segments with a per-language pointer that
moves on once a closed segment's translation looks complete.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from . import chinese, en_zh

SENT_END = re.compile(r"[。？！.?!]\s*$")
LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z'’\-]*")
MARKERS = {"<end>", "<fin>"}
LONG_SEGMENT_CHARS = 90  # split long monologues at sentence ends
TRANSLATION_SETTLE_S = 1.5  # after a segment closes, its translation has normally landed


@dataclass(eq=False)
class Segment:
    id: int
    started: float = field(default_factory=time.time)
    speaker: str | None = None
    orig: list[tuple[str, str | None]] = field(default_factory=list)  # (text, language)
    orig_live: str = ""
    langs: set = field(default_factory=set)
    live_langs: set = field(default_factory=set)
    trans: dict = field(default_factory=lambda: {"en": "", "zh": ""})
    trans_live: dict = field(default_factory=lambda: {"en": "", "zh": ""})
    closed: bool = False
    closed_at: float = 0.0
    # Filled by the Claude helper for mixed Chinese/English sentences.
    terms: list = field(default_factory=list)
    full_zh: str = ""
    assist_key: str = ""

    @property
    def orig_text(self) -> str:
        return "".join(t for t, _ in self.orig).strip()

    def latin_words(self) -> list[str]:
        return LATIN_WORD.findall(self.orig_text)

    def is_mixed(self) -> bool:
        text = self.orig_text
        return bool(chinese.CJK.search(text)) and bool(LATIN_WORD.search(text))

    def word_chips(self, text: str) -> list[dict]:
        """Chinese for each English word, looked up locally the moment the word is heard.
        The Claude helper's context-aware choice replaces the local one when it arrives."""
        better = {t["en"].lower(): t["zh"] for t in self.terms}
        chips = []
        for en, zh in en_zh.terms_in(text):
            zh = better.get(en.lower(), zh)
            chips.append({"en": en, "zh": zh, "py": chinese.pinyin(zh), "gloss": chinese.gloss(zh)})
        known = {c["en"].lower() for c in chips}
        for t in self.terms:  # phrases only the helper spotted
            if t["en"].lower() not in known:
                chips.append(t)
        return chips

    def snapshot(self) -> dict:
        orig, live = self.orig_text, self.orig_live.strip()
        all_text = orig + live
        langs = self.langs | self.live_langs
        has_zh = "zh" in langs or bool(chinese.CJK.search(all_text))
        has_en = "en" in langs or bool(LATIN_WORD.search(all_text))
        zh_trans = self.trans["zh"].strip()
        zh_live = self.trans_live["zh"].strip()
        return {
            "id": self.id,
            "time": time.strftime("%H:%M:%S", time.localtime(self.started)),
            "speaker": self.speaker,
            "closed": self.closed,
            "has_zh": has_zh,
            "has_en": has_en,
            "en_tagged": "en" in langs,
            "orig": orig,
            "orig_live": live,
            "orig_ann": chinese.annotate(orig) if has_zh else [],
            "orig_live_ann": chinese.annotate(live) if has_zh and live else [],
            "en": self.trans["en"].strip(),
            "en_live": self.trans_live["en"].strip(),
            "zh": zh_trans,
            "zh_ann": chinese.annotate(zh_trans) if zh_trans else [],
            "zh_live_ann": chinese.annotate(zh_live) if zh_live else [],
            "terms": self.word_chips(orig + " " + live) if has_en else [],
            "full_zh_ann": chinese.annotate(self.full_zh) if self.full_zh else [],
        }


class SegmentStore:
    def __init__(self) -> None:
        self.segments: list[Segment] = []
        self._next_id = 1
        self._ptr: dict[str, Segment] = {}  # source language -> segment receiving translations
        self._live_touched: set[Segment] = set()
        self._new_segment()

    # -- helpers -------------------------------------------------------------
    def _new_segment(self) -> Segment:
        seg = Segment(id=self._next_id)
        self._next_id += 1
        self.segments.append(seg)
        return seg

    @property
    def current(self) -> Segment:
        return self.segments[-1]

    def close_current(self) -> Segment | None:
        seg = self.current
        if not seg.orig:
            return None
        seg.closed, seg.closed_at = True, time.time()
        self._new_segment()
        return seg

    def _translation_target(self, source_lang: str | None, target_lang: str, commit: bool):
        """Segment that translation tokens from `source_lang` belong to."""
        if not source_lang:
            return None
        candidates = [s for s in self.segments if source_lang in s.langs]
        if not candidates:
            return None
        seg = self._ptr.get(source_lang)
        if seg not in candidates:
            seg = candidates[0]
        now = time.time()
        idx = candidates.index(seg)
        while idx + 1 < len(candidates):
            text = seg.trans[target_lang].strip()
            done = seg.closed and (
                bool(SENT_END.search(text)) or now - seg.closed_at > TRANSLATION_SETTLE_S
            )
            if not done:
                break
            idx += 1
            seg = candidates[idx]
        if commit:
            self._ptr[source_lang] = seg
        return seg

    # -- main entry ----------------------------------------------------------
    def handle(self, resp: dict) -> set[Segment]:
        """Apply one Soniox response. Returns the segments that changed."""
        changed: set[Segment] = set()
        live_orig: list[dict] = []
        live_trans: list[dict] = []

        for tok in resp.get("tokens", []):
            text = tok.get("text", "")
            status = tok.get("translation_status") or "original"
            if text in MARKERS:
                if tok.get("is_final"):
                    closed = self.close_current()
                    if closed:
                        changed.add(closed)
                continue
            if status == "translation":
                if tok.get("is_final"):
                    seg = self._translation_target(
                        tok.get("source_language"), tok.get("language"), commit=True
                    )
                    if seg and tok.get("language") in seg.trans:
                        seg.trans[tok["language"]] += text
                        changed.add(seg)
                else:
                    live_trans.append(tok)
                continue
            # original speech
            if not tok.get("is_final"):
                live_orig.append(tok)
                continue
            seg = self.current
            spk = tok.get("speaker")
            if seg.orig and spk and seg.speaker and spk != seg.speaker and text.strip():
                changed.add(self.close_current())
                seg = self.current
            if seg.speaker is None and spk:
                seg.speaker = spk
            seg.orig.append((text, tok.get("language")))
            if tok.get("language"):
                seg.langs.add(tok["language"])
            changed.add(seg)
            if SENT_END.search(text) and len(seg.orig_text) > LONG_SEGMENT_CHARS:
                self.close_current()

        # Non-final ("live") tokens are replaced on every response.
        for seg in self._live_touched:
            seg.orig_live = ""
            seg.live_langs = set()
            seg.trans_live = {"en": "", "zh": ""}
            changed.add(seg)
        self._live_touched = set()

        if live_orig:
            seg = self.current
            seg.orig_live = "".join(t.get("text", "") for t in live_orig)
            seg.live_langs = {t["language"] for t in live_orig if t.get("language")}
            if seg.speaker is None:
                seg.speaker = next((t["speaker"] for t in live_orig if t.get("speaker")), None)
            self._live_touched.add(seg)
            changed.add(seg)
        for tok in live_trans:
            target = tok.get("language")
            seg = self._translation_target(tok.get("source_language"), target, commit=False)
            if seg is None or target not in seg.trans_live:
                continue
            seg.trans_live[target] += tok.get("text", "")
            self._live_touched.add(seg)
            changed.add(seg)

        changed.discard(None)
        return changed
