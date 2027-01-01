"""Streams microphone audio to Soniox real-time speech-to-text + translation."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path

import websockets

DEFAULT_URL = "wss://stt-rt.soniox.com/transcribe-websocket"  # US. Regions: stt-rt.eu / .jp / .in.soniox.com
FATAL_ERRORS = {"unauthenticated", "unauthorized", "payment_required", "forbidden", "invalid_request"}


class SonioxError(Exception):
    def __init__(self, data: dict):
        self.data = data
        self.code = data.get("error_code")
        self.type = data.get("error_type", "")
        super().__init__(f"Soniox {self.code} {self.type}: {data.get('error_message', '')}")

    @property
    def fatal(self) -> bool:
        return self.code in (400, 401, 402, 403) or self.type in FATAL_ERRORS


def load_terms(path: Path) -> tuple[list[str], list[dict]]:
    """terms.txt: one term per line; 'english = 中文' lines also pin a translation."""
    terms, translation_terms = [], []
    if not path.exists():
        return terms, translation_terms
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            src, dst = (p.strip() for p in line.split("=", 1))
            if src and dst:
                translation_terms.append({"source": src, "target": dst})
                terms.append(src)
        else:
            terms.append(line)
    return terms, translation_terms


def build_config(model: str, sample_rate: int, terms_path: Path) -> dict:
    terms, translation_terms = load_terms(terms_path)
    config = {
        "model": model,
        "audio_format": "pcm_s16le",
        "sample_rate": sample_rate,
        "num_channels": 1,
        "language_hints": ["zh", "en"],
        "enable_language_identification": True,
        "enable_speaker_diarization": True,
        "enable_endpoint_detection": True,
        "max_endpoint_delay_ms": 1000,
        "translation": {"type": "two_way", "language_a": "zh", "language_b": "en"},
    }
    context: dict = {
        "general": [{"key": "setting", "value": "Face-to-face business meeting, Mandarin and English mixed"}]
    }
    if terms:
        context["terms"] = terms
    if translation_terms:
        context["translation_terms"] = translation_terms
    config["context"] = context
    return config


async def stream(
    api_key: str,
    config: dict,
    audio: asyncio.Queue,
    on_response: Callable[[dict], Awaitable[None] | None],
) -> None:
    """One Soniox session. Ends when `None` is read from the audio queue."""
    async with websockets.connect(
        os.environ.get("SONIOX_URL", DEFAULT_URL),
        additional_headers={"Authorization": f"Bearer {api_key}"},
        max_size=None,
        ping_interval=20,
    ) as ws:
        await ws.send(json.dumps(config))

        async def sender():
            while True:
                chunk = await audio.get()
                if chunk is None:
                    await ws.send("")  # empty text frame = end of stream
                    return
                await ws.send(chunk)

        send_task = asyncio.create_task(sender())
        try:
            async for msg in ws:
                data = json.loads(msg)
                if data.get("error_code"):
                    raise SonioxError(data)
                result = on_response(data)
                if asyncio.iscoroutine(result):
                    await result
                if data.get("finished"):
                    break
        finally:
            send_task.cancel()
