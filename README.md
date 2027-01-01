# Meeting Translator (Mandarin ⇄ English)

Live translation for face-to-face meetings, using the MacBook's built-in mic.

- **Left, Them → English:** Chinese you hear, with pinyin, and the English underneath.
- **Right, Me → 中文 + pinyin:** when you say English words, even in the middle of a Chinese
  sentence ("…继续这个 **direction**"), the Chinese to use appears as big chips:
  `direction → 方向 fāngxiàng`. Every Chinese word shows its pinyin above it and its meaning below it.
- A transcript of every meeting is saved to `transcripts/`.

## One-time setup
1. Create a Soniox account at https://console.soniox.com, add billing and create an API key.
2. `cp .env.example .env` and paste the key after `SONIOX_API_KEY=`.
3. Optional: put an Anthropic API key in `ANTHROPIC_API_KEY=` to turn on the term chips (Claude helper).
4. The first time you press Start, macOS asks whether Terminal may use the microphone: allow it.

## Each meeting
Double-click `start.command` (or run `uv run meeting-translator`). The page opens at
http://localhost:8765. Press **Start** (or the space bar), and press **Stop** when you're done.

- Click a speaker tag (S1, S2…) on one of your own lines to mark it as **you**. With
  "split by speaker" on, your lines then stay off the left side.
- **A− / A+** changes the text size.
- Add names and jargon to `terms.txt` so they're recognised. `english = 中文` lines also fix their translation.

Try it without keys: `uv run meeting-translator --demo`

## Costs (Dec 2026)
- Soniox real-time transcription + translation: about $0.30 per meeting hour.
- Claude helper: a few cents per hour. Set `CLAUDE_MODEL=claude-haiku-5-5` in `.env` for faster, cheaper term chips.

## Call mode (Teams, Zoom, AirPods)

Tick **🎧 call mode** before pressing Start. The app then listens to your mic *and* to the sound your Mac
plays, so the other people in the call show up too. The first time, macOS asks to let Terminal record
"Screen & System Audio"; allow it (System Settings → Privacy & Security → Screen & System Audio Recording).
The helper that captures the Mac's sound is `helpers/system_audio.swift`; it is rebuilt automatically if missing.
