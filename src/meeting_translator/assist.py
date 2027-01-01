"""Optional Claude helper: Chinese for the English words you drop into Chinese sentences.

Example: "所以我觉得 Jackson 不应该继续这个 direction" ->
    TERM: direction = 方向
    FULL: 所以我觉得Jackson不应该继续这个方向

Speech recognition often tags an English word inside a Chinese sentence as Chinese, so it
never gets translated to Chinese. This helper fills that gap, using the sentence as context.
"""

from __future__ import annotations

import os
from pathlib import Path

from anthropic import AsyncAnthropic

SYSTEM = """You help a bilingual professional during a live, face-to-face business meeting.
The input is a live speech transcript in Mandarin Chinese mixed with English words.
For each English word or phrase in it, give the natural Mandarin (simplified characters)
a native mainland speaker would use in this exact context. Then give the whole sentence
in natural Mandarin.

Output exactly this format, nothing else (no pinyin, no notes):
TERM: <english as spoken> = <chinese>
TERM: ...
FULL: <whole sentence in natural Mandarin>

Skip person names and brand names that are normally kept in English. If the transcript
has speech-recognition errors, use your best guess of what was meant."""


def credentials_available() -> bool:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (Path.home() / ".config" / "anthropic").exists()


class Assist:
    def __init__(self) -> None:
        self.model = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
        self.effort = os.environ.get("CLAUDE_EFFORT", "low")
        self.enabled = os.environ.get("CLAUDE_ASSIST", "1") != "0" and credentials_available()
        self.client = AsyncAnthropic() if self.enabled else None

    async def translate_terms(self, sentence: str, on_term, on_full) -> None:
        """Streams results: on_term(english, chinese) per line, then on_full(chinese)."""
        assert self.client is not None

        def handle(line: str) -> None:
            line = line.strip()
            if line.startswith("TERM:") and "=" in line:
                en, zh = (p.strip() for p in line[5:].split("=", 1))
                if en and zh:
                    on_term(en, zh)
            elif line.startswith("FULL:"):
                full = line[5:].strip()
                if full:
                    on_full(full)

        async with self.client.messages.stream(
            model=self.model,
            max_tokens=2048,
            output_config={"effort": self.effort},
            system=SYSTEM,
            messages=[{"role": "user", "content": sentence}],
        ) as stream:
            buf = ""
            async for text in stream.text_stream:
                buf += text
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    handle(line)
            handle(buf)
