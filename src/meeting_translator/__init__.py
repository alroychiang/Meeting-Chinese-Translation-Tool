"""Live meeting translator: Mandarin <-> English, with pinyin and word meanings.

Run:  uv run meeting-translator          (real microphone + Soniox)
      uv run meeting-translator --demo   (scripted fake meeting, no API keys needed)
Then open http://localhost:8765
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
import webbrowser
from pathlib import Path

from aiohttp import WSMsgType, web
from dotenv import load_dotenv

from . import chinese, en_zh, soniox
from .assist import Assist
from .segments import Segment, SegmentStore

ROOT = Path(__file__).resolve().parents[2]
STATIC = Path(__file__).resolve().parent / "static"
TRANSCRIPTS = ROOT / "transcripts"
LOGS = ROOT / "logs"
PORT = int(os.environ.get("PORT", "8765"))
HELPER_SRC = ROOT / "helpers" / "system_audio.swift"
HELPER = ROOT / "helpers" / "system-audio"
SYS_RATE = 48000


class App:
    def __init__(self, demo: bool, replay: Path | None = None) -> None:
        self.demo = demo or replay is not None
        self.replay = replay
        self.store = SegmentStore()
        self.clients: set[web.WebSocketResponse] = set()
        self.assist = Assist()
        self.assist_tasks: dict[int, asyncio.Task] = {}
        self.running = False
        self.status = {"running": False, "connected": False, "error": None}
        self.task: asyncio.Task | None = None
        self.audio_q: asyncio.Queue | None = None
        self.mic = None
        self.sample_rate = 16000
        self.transcript_path: Path | None = None
        self.raw_log = None
        self.dirty = False
        self.loop: asyncio.AbstractEventLoop | None = None
        self.call_mode = False  # also listen to the Mac's own sound (Teams, Zoom…)
        self.sys_proc: asyncio.subprocess.Process | None = None
        self.sys_task: asyncio.Task | None = None
        self.sys_buf = None

    # -- browser connections -------------------------------------------------
    async def send_all(self, msg: dict) -> None:
        data = json.dumps(msg, ensure_ascii=False)
        for ws in list(self.clients):
            try:
                await ws.send_str(data)
            except Exception:
                self.clients.discard(ws)

    def status_msg(self) -> dict:
        return {
            "type": "status",
            **self.status,
            "demo": self.demo,
            "call": self.call_mode,
            "assist": self.assist.enabled,
            "assist_model": self.assist.model if self.assist.enabled else None,
            "transcript": str(self.transcript_path.relative_to(ROOT)) if self.transcript_path else None,
        }

    async def set_status(self, **kw) -> None:
        self.status.update(kw)
        await self.send_all(self.status_msg())

    async def push_segments(self, segs) -> None:
        for seg in sorted(segs, key=lambda s: s.id):
            if seg.orig or seg.orig_live:
                await self.send_all({"type": "seg", "seg": seg.snapshot()})

    async def ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        self.clients.add(ws)
        await ws.send_str(json.dumps(self.status_msg()))
        await ws.send_str(json.dumps({"type": "reset"}))
        for seg in self.store.segments:
            if seg.orig or seg.orig_live:
                await ws.send_str(json.dumps({"type": "seg", "seg": seg.snapshot()}, ensure_ascii=False))
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                cmd = json.loads(msg.data).get("cmd")
                if cmd == "start":
                    self.call_mode = bool(json.loads(msg.data).get("call"))
                    await self.start()
                elif cmd == "stop":
                    await self.stop()
        finally:
            self.clients.discard(ws)
        return ws

    # -- speech results --------------------------------------------------------
    async def on_response(self, resp: dict) -> None:
        if self.raw_log:
            self.raw_log.write(json.dumps(resp, ensure_ascii=False) + "\n")
        if not self.status["connected"]:
            await self.set_status(connected=True, error=None)
        changed = self.store.handle(resp)
        if changed:
            self.dirty = True
            await self.push_segments(changed)
            for seg in changed:
                self.maybe_assist(seg)

    def maybe_assist(self, seg: Segment) -> None:
        if not self.assist.enabled or not seg.is_mixed():
            return
        key = seg.orig_text
        if key == seg.assist_key:
            return
        seg.assist_key = key
        old = self.assist_tasks.pop(seg.id, None)
        if old:
            old.cancel()
        self.assist_tasks[seg.id] = asyncio.create_task(self.run_assist(seg, key))

    async def run_assist(self, seg: Segment, sentence: str) -> None:
        await asyncio.sleep(0.25)  # debounce while words are still arriving
        terms: list[dict] = []

        def on_term(en: str, zh: str) -> None:
            terms.append({"en": en, "zh": zh, "py": " ".join(w["py"] for w in chinese.annotate(zh) if "py" in w), "gloss": chinese.gloss(zh)})
            seg.terms = list(terms)
            asyncio.create_task(self.push_segments([seg]))

        def on_full(full: str) -> None:
            seg.full_zh = full
            asyncio.create_task(self.push_segments([seg]))

        try:
            await self.assist.translate_terms(sentence, on_term, on_full)
            self.dirty = True
        except asyncio.CancelledError:
            raise
        except Exception as e:  # never let the helper break the live view
            print(f"[assist] {type(e).__name__}: {e}")
        finally:
            if self.assist_tasks.get(seg.id) is asyncio.current_task():
                self.assist_tasks.pop(seg.id, None)

    # -- start / stop ----------------------------------------------------------
    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        stamp = time.strftime("%Y-%m-%d_%H%M%S")
        TRANSCRIPTS.mkdir(exist_ok=True)
        self.transcript_path = TRANSCRIPTS / f"{stamp}.md"
        self.store = SegmentStore()
        if os.environ.get("RAW_LOG", "1") != "0":
            LOGS.mkdir(exist_ok=True)
            self.raw_log = (LOGS / f"raw-{stamp}.jsonl").open("w", encoding="utf-8", buffering=1)
        await self.send_all({"type": "reset"})
        await self.set_status(running=True, connected=False, error=None)
        if self.demo:
            self.task = asyncio.create_task(self.run_demo())
        else:
            try:
                self.start_mic()
            except Exception as e:
                self.running = False
                await self.set_status(running=False, error=f"Microphone: {e}")
                return
            if self.call_mode:
                await self.start_system_audio()
            self.task = asyncio.create_task(self.run_soniox())

    async def stop(self) -> None:
        if not self.running:
            return
        self.running = False
        self.stop_mic()
        await self.stop_system_audio()
        if self.audio_q:
            self.audio_q.put_nowait(None)
        if self.task and self.task is not asyncio.current_task():
            try:
                await asyncio.wait_for(self.task, timeout=5)
            except (asyncio.TimeoutError, Exception):
                self.task.cancel()
        closed = self.store.close_current()
        if closed:
            await self.push_segments([closed])
        await asyncio.sleep(0.5)  # let in-flight helper results land
        self.write_transcript()
        if self.raw_log:
            self.raw_log.close()
            self.raw_log = None
        await self.set_status(running=False, connected=False)

    # -- microphone ------------------------------------------------------------
    def start_mic(self) -> None:
        import numpy as np
        import sounddevice as sd

        dev = sd.query_devices(kind="input")
        self.sample_rate = int(dev["default_samplerate"])
        loop = self.loop

        def callback(indata, frames, t, status):
            loop.call_soon_threadsafe(self.on_audio, indata[:, 0].copy())

        self.mic = sd.InputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="int16",
            blocksize=int(self.sample_rate * 0.05),  # 50 ms chunks: less waiting before audio is sent
            callback=callback,
        )
        self.mic.start()
        print(f"[mic] {dev['name']} @ {self.sample_rate} Hz")

    def stop_mic(self) -> None:
        if self.mic:
            self.mic.stop()
            self.mic.close()
            self.mic = None

    def on_audio(self, chunk) -> None:
        import numpy as np

        if self.sys_buf is not None:  # Call mode: add the call's sound to the mic
            n = len(chunk)
            other = self.sys_buf[:n]
            self.sys_buf = self.sys_buf[n:]
            if len(other) < n:
                other = np.pad(other, (0, n - len(other)))
            chunk = np.clip(chunk.astype(np.int32) + other, -32768, 32767).astype(np.int16)
        level = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)) / 32768.0)
        data = chunk.tobytes()
        q = self.audio_q
        if q is not None:
            if q.full():
                q.get_nowait()  # drop the oldest chunk rather than lag behind
            q.put_nowait(data)
        asyncio.create_task(self.send_all({"type": "level", "v": round(min(1.0, level * 8), 3)}))

    # -- Call mode: the Mac's own sound ---------------------------------------
    async def start_system_audio(self) -> None:
        import numpy as np

        if not HELPER.exists() or HELPER.stat().st_mtime < HELPER_SRC.stat().st_mtime:
            build = await asyncio.create_subprocess_exec("swiftc", "-O", str(HELPER_SRC), "-o", str(HELPER))
            await build.wait()
        try:
            self.sys_proc = await asyncio.create_subprocess_exec(
                str(HELPER), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            line = await asyncio.wait_for(self.sys_proc.stderr.readline(), timeout=10)
        except Exception as e:
            line = f"error: {e}".encode()
        if line.strip() != b"ready":
            msg = line.decode(errors="replace").strip().removeprefix("error: ")
            await self.set_status(error=f"Call mode couldn't hear the Mac's sound ({msg}). "
                                  "Allow Terminal in System Settings → Privacy & Security → "
                                  "Screen & System Audio Recording, then press Start again. "
                                  "Your mic is still working.")
            await self.stop_system_audio()
            return
        self.sys_buf = np.zeros(0, dtype=np.int16)
        ratio = self.sample_rate / SYS_RATE
        max_len = int(self.sample_rate * 0.3)  # never let the call's sound fall behind the mic

        async def reader():
            proc = self.sys_proc
            while proc and (data := await proc.stdout.read(4800)):
                if len(data) % 2:
                    data += await proc.stdout.readexactly(1)
                pcm = np.frombuffer(data, dtype=np.int16)
                if ratio != 1:
                    n = max(1, round(len(pcm) * ratio))
                    pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.int16)
                if self.sys_buf is None:
                    return
                buf = np.concatenate([self.sys_buf, pcm])
                self.sys_buf = buf[-max_len:]

        self.sys_task = asyncio.create_task(reader())
        print("[call] listening to the Mac's sound too")

    async def stop_system_audio(self) -> None:
        self.sys_buf = None
        proc, self.sys_proc = self.sys_proc, None
        if proc and proc.returncode is None:
            proc.stdin.close()  # the helper quits when its input closes
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except asyncio.TimeoutError:
                proc.kill()
        if self.sys_task:
            self.sys_task.cancel()
            self.sys_task = None

    # -- Soniox session with reconnects --------------------------------------
    async def run_soniox(self) -> None:
        api_key = os.environ.get("SONIOX_API_KEY", "").strip()
        if not api_key:
            await self.set_status(error="SONIOX_API_KEY is missing. Put it in the .env file, then restart.")
            await self.stop()
            return
        config = soniox.build_config(
            os.environ.get("SONIOX_MODEL", "stt-rt-v6"), self.sample_rate, ROOT / "terms.txt"
        )
        backoff = 1.0
        while self.running:
            self.audio_q = asyncio.Queue(maxsize=100)  # ~5 s of audio
            try:
                await soniox.stream(api_key, config, self.audio_q, self.on_response)
                backoff = 1.0
                if not self.running:
                    return
                err = "Soniox closed the stream, reconnecting"
            except soniox.SonioxError as e:
                if e.fatal:
                    await self.set_status(error=str(e))
                    await self.stop()
                    return
                err = f"{e} (reconnecting)"
            except asyncio.CancelledError:
                raise
            except Exception as e:
                err = f"Connection problem: {e} (reconnecting)"
            if not self.running:
                return
            print(f"[soniox] {err}")
            await self.set_status(connected=False, error=err)
            closed = self.store.close_current()
            if closed:
                await self.push_segments([closed])
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 10)

    # -- transcript --------------------------------------------------------------
    def write_transcript(self) -> None:
        if not self.transcript_path:
            return
        segs = [s for s in self.store.segments if s.orig]
        if not segs:
            return
        lines = [f"# Meeting {self.transcript_path.stem.replace('_', ' ')}", ""]
        for s in segs:
            snap = s.snapshot()
            spk = f" · S{s.speaker}" if s.speaker else ""
            lines.append(f"**[{snap['time']}]{spk}**  ")
            lines.append(f"{snap['orig']}  ")
            if snap["has_zh"] and snap["orig_ann"]:
                py = " ".join(w["py"] for w in snap["orig_ann"] if "py" in w)
                lines.append(f"*{py}*  ")
            if snap["en"]:
                lines.append(f"EN: {snap['en']}  ")
            zh = s.full_zh or snap["zh"]
            if zh:
                py = " ".join(w["py"] for w in chinese.annotate(zh) if "py" in w)
                lines.append(f"中文: {zh}  ")
                lines.append(f"*{py}*  ")
            for t in snap["terms"]:
                lines.append(f"- {t['en']} → {t['zh']} ({t['py']}) — {t['gloss']}  ")
            lines.append("")
        self.transcript_path.write_text("\n".join(lines), encoding="utf-8")

    async def transcript_writer(self) -> None:
        while True:
            await asyncio.sleep(3)
            if self.dirty:
                self.dirty = False
                try:
                    self.write_transcript()
                except Exception as e:
                    print(f"[transcript] {e}")

    # -- demo --------------------------------------------------------------------
    def replay_script(self):
        """Play back a recorded logs/raw-*.jsonl at the speed it was spoken."""
        prev = None
        for line in self.replay.read_text(encoding="utf-8").splitlines():
            resp = json.loads(line)
            t = resp.get("total_audio_proc_ms")
            delay = 0.0 if prev is None or t is None else max(0.0, (t - prev) / 1000)
            prev = t if t is not None else prev
            yield resp, delay, None

    async def run_demo(self) -> None:
        from .demo import script

        try:
            for resp, delay, inject in (self.replay_script() if self.replay else script()):
                if not self.running:
                    break
                await asyncio.sleep(delay)
                if resp is not None:
                    await self.on_response(resp)
                if inject and not self.assist.enabled:
                    seg = next((s for s in reversed(self.store.segments) if s.is_mixed()), None)
                    if seg:
                        seg.terms = [
                            {"en": en, "zh": zh, "py": chinese.pinyin(zh), "gloss": chinese.gloss(zh)}
                            for en, zh in inject["terms"]
                        ]
                        seg.full_zh = inject["full"]
                        await self.push_segments([seg])
        finally:
            if self.running:
                await self.stop()


async def index(request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


def main() -> None:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description="Live Mandarin <-> English meeting translator")
    parser.add_argument("--demo", action="store_true", help="play a scripted fake meeting (no keys needed)")
    parser.add_argument("--no-browser", action="store_true", help="don't open the browser window")
    parser.add_argument("--replay", type=Path, help="play back a recorded logs/raw-*.jsonl instead of the mic")
    args = parser.parse_args()

    print("Loading dictionary…")
    chinese.load()
    en_zh.load()
    app_state = App(demo=args.demo, replay=args.replay)

    async def on_startup(app: web.Application) -> None:
        app_state.loop = asyncio.get_running_loop()
        app["writer"] = asyncio.create_task(app_state.transcript_writer())

    async def on_shutdown(app: web.Application) -> None:
        await app_state.stop()
        for ws in list(app_state.clients):
            await ws.close()

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/ws", app_state.ws_handler)
    app.router.add_static("/static", STATIC)
    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)

    url = f"http://localhost:{PORT}"
    print(f"Open {url}  (Claude helper: {'on, ' + app_state.assist.model if app_state.assist.enabled else 'off'})")
    if not args.no_browser:
        webbrowser.open(url)
    web.run_app(app, host="127.0.0.1", port=PORT, print=None)
