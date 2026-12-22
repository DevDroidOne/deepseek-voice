# DeepSeek Voice

**Hands-free voice study companion for complex topics.** Talk to it while you read or
work through a physics, math, or language lesson. It listens, answers out loud in a
natural local voice, lets you interrupt mid-sentence, searches the web in the background,
looks at your screen or book page, and draws diagrams and formulas on a **Study Board**.

Version **0.3.0** · Source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE.md).

> **Unofficial project.** DeepSeek Voice is independent and is not affiliated with,
> endorsed by, or sponsored by DeepSeek, OpenCode, Anthropic, or the PolyForm Project.
> DeepSeek, OpenCode, Claude, and Anthropic are trademarks of their respective owners.

![Voice panel](docs/images/panel.png)

## What it is

DeepSeek Voice is a Linux desktop app that connects to the **local OpenCode service**
and uses its models for tutoring, research, and drawings:

- **DeepSeek V4.1 Flash** (via **OpenCode Go**) is the default chat and fast-reply model.
- **Claude Sonnet** is optional, through OpenCode's `claude-agent` provider. If that
  provider is not configured, drawings automatically fall back to Flash with a short
  notice.
- **Speech recognition** (faster-whisper large-v3-turbo) and **text-to-speech**
  (Kokoro-82M ONNX) run locally on your machine.
- No Pro model and no separate DeepSeek API key are needed; all model traffic goes
  through OpenCode and the providers you configure there.

## How it works

```text
 Microphone ── PipeWire (optional WebRTC echo cancel)
      │
      ▼
 Whisper STT (local) ── partial + final text
      │
      ▼
 Router (local intent/tier rules: chat, research, drawing, capture, board control)
      │
      ├──▶ OpenCode local service ──▶ OpenCode Go (DeepSeek Flash / Flash Fast)
      │                                └─ optional claude-agent provider (Claude Sonnet)
      │         ├─ voice-tutor      main spoken chat
      │         ├─ voice-research   background web search + page reading
      │         ├─ voice-reporter   turns web notes into a short spoken report
      │         └─ voice-visual     designs Study Board cards as JSON
      │
      ├──▶ Study Board (local React + Excalidraw + KaTeX; formulas, sketches, images)
      ├──▶ Study library (local PDFs/notes, BM25 retrieval)
      └──▶ Kokoro TTS (local) ── PipeWire ──▶ Speakers
```

Everything the app itself stores lives under `data/` (settings, transcripts, board,
captures, imported documents, study memory) and `logs/`. See [Privacy](#privacy).

## Features

- **Hands-free open mic + barge-in:** just talk; interrupt while the assistant is
  thinking or speaking. Optional PipeWire echo cancellation lets barge-in work through
  speakers (pauses EasyEffects while running, restores audio routing and EasyEffects'
  real-device settings on quit).
- **Push-to-talk and hotkeys:** hold **F8** to talk, **F9** to capture the screen,
  **F10** to take a webcam photo of a book page, **Esc** to stop the assistant.
- **Local neural voice:** Kokoro-82M ONNX on CPU, 24 kHz, many voices and languages,
  speed/loudness controls (defaults to a gentle 75% loudness), optional auto language
  voice switching.
- **Model modes:** Auto, Fast (Flash Fast), Flash, and optional Sonnet. Settings control
  chat reasoning effort, research model, board-drawing model, and drawing effort. The
  research and board-drawing model settings are independent: research stays on Flash in
  Auto by default while drawings default to Sonnet.
- **Background sub-agents:** web research and board drawing run in their own OpenCode
  sessions while you keep talking. Research reports cite sources and recover from empty
  or interrupted replies.
- **Study Board:** a second window with Diagram/Sketch (Excalidraw), Formula (KaTeX/LaTeX),
  and reference Image cards. Drawings can be edited by voice or in the sketch editor.
- **Tutor actions:** a hidden action marker lets the tutor open/clear/navigate the board,
  start research or drawings, capture the screen/book, clear chat or memory, and switch
  modes without you saying commands.
- **Screen and book camera:** attach a screenshot or a webcam photo of a page to your
  next question (vision input).
- **Study library:** import PDFs, `.txt`, `.md`, `.tex`, `.rst`, `.org`; relevant passages
  and page numbers are retrieved locally and passed to the tutor.
- **Study memory (local):** remembers topics you struggled with and uses them for quizzes
  and review; can be turned off or cleared by voice.
- **Typeset math in chat:** LaTeX in tutor replies renders with MathJax while the voice
  reads a cleaned spoken version.

![Study Board](docs/images/board.png)

![Settings](docs/images/settings.png)

## Requirements

- **Linux with a desktop session** (X11/Xorg recommended; wayland-native is untested).
- **PipeWire** with PulseAudio compatibility (`pactl`, `pacat`; usually provided by
  `pipewire-pulse` and `pulseaudio-utils` or `pipewire-bin`). A working microphone and
  speakers/headphones.
- **Python 3.11+ / 3.12** and a virtualenv.
- **Node.js 20+ and npm** to build the Study Board UI from source.
- **OpenCode** desktop/CLI with its background service running and logged in to an
  **OpenCode Go** subscription. The app talks to the service's local HTTP API using
  `~/.local/state/opencode/service.json` (or `DSV_OPENCODE_URL` /
  `DSV_OPENCODE_PASSWORD` environment variables).
- **Claude Sonnet (optional):** configure OpenCode's `claude-agent` provider. Without
  it, everything still works; drawings use Flash.
- **GPU (optional):** NVIDIA CUDA is used for Whisper when available. Without a
  compatible GPU the app falls back to CPU (slower). Install the pinned NVIDIA CUDA
  wheels with `requirements-gpu.txt` only if you want GPU acceleration.
- **Webcam (optional):** `/dev/video0` by default (`webcam_device` in
  `data/settings.json`) for the **Book** button / F10.
- **Qt xcb-cursor library:** Qt's `xcb` platform plugin needs `libxcb-cursor.so.0`.
  Install it with your package manager, e.g. on Debian/Ubuntu:

  ```bash
  sudo apt install libxcb-cursor0 libxkbcommon-x11-0 libegl1 libgl1
  ```

  If you cannot use root, copy or symlink `libxcb-cursor.so.0` into `vendor/qtlibs/`
  (gitignored). `run.sh` already adds that directory to `LD_LIBRARY_PATH`.

## Install

```bash
git clone <repository-url> deepseek-voice
cd deepseek-voice

python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
# Optional: NVIDIA CUDA acceleration for Whisper (large download; skip for CPU-only)
# .venv/bin/pip install -r requirements-gpu.txt

# Download Kokoro TTS and faster-whisper large-v3-turbo into models/ (gitignored)
.venv/bin/python scripts/fetch_models.py

# Build the Study Board frontend into board/dist/ (gitignored)
cd board
npm ci
npm run build
cd ..

# Launch (PipeWire + OpenCode service must already be running)
./run.sh
```

`scripts/fetch_models.py` downloads:

- `models/kokoro/kokoro-v1.0.onnx` and `voices-v1.0.bin` from the kokoro-onnx GitHub
  release.
- `models/faster-whisper-large-v3-turbo/` from Hugging Face
  (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`).

Re-running the script skips files that already exist (`--force` re-downloads them).
The models total roughly 2 GB. Downloading requires internet access; after that,
speech recognition and TTS run offline.

Run tests:

```bash
.venv/bin/pytest -q
```

`run.sh` options: `--no-aec` (skip PipeWire echo cancellation), `--no-hotkeys` (skip F8 /
F9 / F10 / Esc global shortcuts), `--debug` (verbose log in `logs/app.log`). You can
relocate all user data with the `DSV_DATA_DIR` environment variable.

## Use

Launch `./run.sh`. A dark panel opens at the top-right of the screen. Wait for
**Listening** (the local models load in a few seconds), then talk — or type in the box at
the bottom. Ask for a drawing or formula and the **Study Board** opens beside the panel.

Example things to say:

- “Explain the difference between kinetic and potential energy with a simple example.”
- “Show me the formula for the period of a simple pendulum on the board.”
- “Draw a free-body diagram of a block on an inclined plane and explain the forces.”
- “Look up the mass of the electron and tell me the source.”
- “Look at my screen and help me with this question.” / “Look at the book page and read it.”
- “Quiz me on what I struggled with yesterday.”
- “Summarize the key idea of this chapter in three sentences.”
- “Draw it carefully” / “rough sketch” — adjust drawing effort for one request.
- “Switch to Flash mode” / “ask Sonnet to draw this” / “auto mode”.
- “Open the board”, “go back to the kinetic energy page”, “move that arrow”, “clear the chat”.

Hotkeys:

| Key | Action |
|---|---|
| Hold **F8** | Push-to-talk (also works while muted or in speaker-safe mode) |
| **F9** | Capture the screen for your next question |
| **F10** | Capture a webcam photo of the book page for your next question |
| **Esc** | Stop the assistant while it is thinking or speaking |

Settings (⚙ in the panel, stored in `data/settings.json`) cover voice, speed, loudness,
auto language voice, speech-recognition language, budget saver, speaker-safe mode,
auto-open board, study memory, chat reasoning effort, research model, board drawings
model, drawing effort, echo cancellation, and device names.

## Privacy

**Stays on your machine (local processing):**

- Microphone audio and Whisper transcription; Kokoro speech synthesis and playback.
- Screenshots/book photos and imported documents (`data/captures/`, `data/docs/`).
- Chat transcripts, Study Board pages, study memory, settings, and logs (`data/`, `logs/`).
- The app collects no telemetry and sends nothing to the project author.

**Sent to other services:**

| What | Where | Why |
|---|---|---|
| Your messages, conversation context, attached images, selected document passages and research queries | **OpenCode local service** → the provider/model configured there (by default **OpenCode Go / DeepSeek Flash**; **Claude Sonnet** only if you select it and configure `claude-agent`) | Generating answers, research, and drawings |
| Web research queries and fetched page URLs | OpenCode's configured search providers under your OpenCode account | Background research |
| Image search terms | Wikimedia Commons / Wikipedia / Openverse | Reference image cards |
| Model downloads | GitHub (kokoro-onnx release) and Hugging Face | One-time setup |

Audio itself is never sent to a model; only its transcribed text is. Screenshots and
book photos are sent to the selected vision-capable model when attached to a question.
OpenCode, OpenCode Go, DeepSeek, Anthropic, Wikimedia, Hugging Face, and GitHub each
have their own terms and privacy policies. You can clear local data by deleting files
under `data/` (or pointing `DSV_DATA_DIR` at another folder).

## Known limitations and untested areas

- **Platform:** built and used on Linux X11 with PipeWire/PulseAudio. Native Wayland,
  macOS, and Windows are unsupported and untested; the frameless panel, global hotkeys,
  and screen capture rely on X11.
- **GPU:** Whisper on CUDA is the tested path. The CPU fallback exists in code but its
  speed and accuracy were not benchmarked; CPU-only installations may be slow on long
  utterances.
- **Echo cancellation:** depends on PipeWire `module-echo-cancel`, EasyEffects, and your
  device layout. Headphones/Bluetooth detected as headphone ports skip AEC. If AEC fails,
  the app enables speaker-safe mode automatically; F8 push-to-talk and typed input still
  work.
- **Speech/TTS languages:** English is the default and best-tested. Spanish, French,
  Italian, Portuguese, Hindi, and some other Kokoro voices are available; Japanese and
  Chinese phonemization can be unreliable. Automatic language switching covers
  es/fr/it/pt/hi only.
- **Screen capture:** one screen only (the one under the cursor).
- **Documents:** scanned/image-only PDF pages have no text layer; use the Book camera.
- **Drawings:** visual-model coordinates are approximate; complex diagrams may need
  voice follow-ups or manual edits. Sonnet is optional; without `claude-agent`, drawings
  use Flash automatically. Fallback is covered by unit tests, not a live provider-less
  end-to-end run.
- **Research:** depends on network access and OpenCode's configured web-search providers;
  if all fail, the app reports the failure rather than inventing sources.
- **Hearing/typing:** no wake-word; open mic endpointing and echo cancellation are tuned
  for a quiet room. Bluetooth headset behavior varies by device.
- **Installation:** tested from source on a Linux desktop; other distributions,
  Python versions, or CPU-only setups are untested.

## Roadmap

- Packaged Linux builds and clearer CPU-only install path.
- Wayland-friendly hotkeys and screen capture.
- More language coverage for STT/TTS and better CJK phonemization.
- Richer Study Board editing (undo history across reloads, export/import pages).
- More provider presets and easier first-run setup for OpenCode.
- Broader automated tests for live audio routing and OpenCode sub-agents.

## License

DeepSeek Voice is **source-available, not open source**. It is released under the
**PolyForm Noncommercial License 1.0.0** (see [LICENSE.md](LICENSE.md)):

- You may use, copy, modify, and share it for **noncommercial purposes** — personal
  study, hobby projects, research, teaching, and use by nonprofits/educational
  institutions.
- You may **not sell it or use it commercially** (including in a commercial product or
  service).
- If you share copies or modified versions, include the license terms and the
  `Required Notice` line.

Third-party dependencies, model weights, fonts, and tools keep their own licenses; see
[THIRD_PARTY.md](THIRD_PARTY.md). This repository does not redistribute those
dependencies or models — they are installed or downloaded by you.
