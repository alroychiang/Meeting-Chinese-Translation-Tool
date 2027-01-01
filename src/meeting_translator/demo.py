"""A scripted fake meeting that imitates Soniox responses, for testing the UI without keys.

Yields (response, delay_seconds, inject) tuples. `inject` carries the Claude helper's
expected output for the mixed sentence, used only when the real helper is off.
"""

from __future__ import annotations

UTTERANCES = [
    {
        "speaker": "1",
        "orig": [("这个", "zh"), ("季度", "zh"), ("我们", "zh"), ("的", "zh"), ("营收", "zh"),
                 ("增长", "zh"), ("了", "zh"), ("百分之二十", "zh"), ("。", "zh")],
        "trans": [("en", "zh", "This quarter, our revenue grew by twenty percent.")],
    },
    {
        "speaker": "2",
        "orig": [("所以", "zh"), ("我", "zh"), ("觉得", "zh"), ("，", "zh"), ("Jackson", "en"),
                 ("不", "zh"), ("应该", "zh"), ("继续", "zh"), ("这个", "zh"), (" direction", "en"),
                 ("，", "zh"), ("在", "zh"), ("这个", "zh"), (" project", "en"), ("上", "zh"), ("。", "zh")],
        "trans": [
            ("en", "zh", "So I think Jackson shouldn't continue in this direction on this project."),
            ("zh", "en", "方向，项目"),
        ],
        "inject": {
            "terms": [("direction", "方向"), ("project", "项目")],
            "full": "所以我觉得，Jackson不应该继续这个方向，在这个项目上。",
        },
    },
    {
        "speaker": "2",
        "orig": [("We", "en"), (" should", "en"), (" focus", "en"), (" on", "en"), (" the", "en"),
                 (" Shanghai", "en"), (" market", "en"), (" first", "en"), (".", "en")],
        "trans": [("zh", "en", "我们应该先专注于上海市场。")],
    },
    {
        "speaker": "1",
        "orig": [("好", "zh"), ("的", "zh"), ("，", "zh"), ("那", "zh"), ("我们", "zh"), ("下周", "zh"),
                 ("再", "zh"), ("讨论", "zh"), ("预算", "zh"), ("。", "zh")],
        "trans": [("en", "zh", "Okay, then let's discuss the budget again next week.")],
    },
]


def _tok(text, lang, final, speaker=None, status="original", source=None):
    t = {"text": text, "is_final": final, "language": lang, "translation_status": status}
    if speaker:
        t["speaker"] = speaker
    if source:
        t["source_language"] = source
    return t


def _chunks(text: str, lang: str) -> list[str]:
    if lang == "en":
        words = text.split(" ")
        return [w if i == 0 else " " + w for i, w in enumerate(words)]
    return [text[i:i + 3] for i in range(0, len(text), 3)]


def script():
    yield None, 1.0, None
    for u in UTTERANCES:
        spk = u["speaker"]
        words = u["orig"]
        # Words appear one by one as provisional ("non-final") tokens.
        for i in range(1, len(words) + 1):
            nonfinal = [_tok(t, l, False, spk) for t, l in words[:i]]
            yield {"tokens": nonfinal}, 0.18, None
        # Then they are confirmed, and the translation streams in.
        yield {"tokens": [_tok(t, l, True, spk) for t, l in words]}, 0.25, None
        for target, source, text in u["trans"]:
            pieces = _chunks(text, target)
            for i in range(1, len(pieces) + 1):
                live = [_tok(p, target, False, status="translation", source=source) for p in pieces[:i]]
                yield {"tokens": live}, 0.08, None
            final = [_tok(p, target, True, status="translation", source=source) for p in pieces]
            yield {"tokens": final}, 0.1, None
        yield {"tokens": [{"text": "<end>", "is_final": True}]}, 0.3, u.get("inject")
        yield None, 1.2, None
    yield None, 1.5, None
