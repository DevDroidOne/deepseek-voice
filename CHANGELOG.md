# Changelog

All notable changes to DeepSeek Voice are recorded here.

## 0.3.0 — 2026-12-23

- Safer audio restore: EasyEffects is repointed at real input/output devices when it
  was left holding a removed echo-cancellation virtual device, both on a normal quit
  and when recovering stale routing without saved state.
- Gentler default voice loudness: fresh installs start at 75% volume and Kokoro speech
  is normalized about 4 dB quieter, so the first spoken line cannot startle when a
  digital output is at full scale. Existing loudness settings can still be raised in
  the panel; system volumes are never touched.
- Research and board drawings now follow their own model settings independently:
  background research respects the Research setting (Flash in Auto by default) even
  though board drawings default to Sonnet.
- Spoken units fix malformed phrases for powered units such as `km^2`, `cm^3` and
  `m/s²` ("kilometers squared", "centimeters cubed", "meters per second squared").
- Tests for the above, including regression coverage for the research model default
  and the deselected drawing-effort test node (now running under its current name).

## 0.2.0 — 2026-12-22

- Drawing replies no longer claim the user can see a drawing while it is still being
  generated: the prompt says it is not ready yet, and a streaming text guard rewrites
  visible-claim sentences; a short natural notice is spoken when the page lands.
- Hidden action markers are stripped without leaving stray blank lines or extra
  paragraph breaks in chat replies.
- Failed turns are now spoken with a short friendly explanation (for example when a
  model is unavailable or OpenCode cannot be reached) instead of failing silently with
  only a technical chat error.
- Startup checks that the DeepSeek Flash model is available and reports OpenCode
  connection problems with an actionable message instead of a raw network error.
- "What's taking so long?" / "Is it done yet?" while only a drawing is running is
  answered locally with drawing progress rather than starting a model turn.
- Added tests for marker whitespace, the drawing claim guard, status queries during
  drawings, spoken failures, and startup checks.

## 0.1.0 — 2026-12-22

First public source release.

- Hands-free voice study companion for Linux: open mic with barge-in, push-to-talk
  (F8), screen capture (F9), webcam book-page capture (F10), and Esc stop.
- Local speech recognition (faster-whisper large-v3-turbo, CUDA with CPU fallback) and
  local neural text-to-speech (Kokoro-82M ONNX, 24 kHz, multiple voices).
- Optional PipeWire WebRTC echo cancellation with EasyEffects pause/restore and
  automatic speaker-safe fallback; headphone output detection.
- Model routing through the local OpenCode service: Auto, Flash Fast, Flash, and
  optional Claude Sonnet modes; budget saver; configurable chat reasoning effort.
- Background research sub-agent with source-aware reports, early findings, and
  reporter fallback; visual sub-agent for Study Board pages with drawing-effort policy.
- Study Board window: Excalidraw sketch cards, KaTeX formula cards, reference image
  cards, voice/action-marker control, editing, and undo.
- Study library (PDF/text import with BM25 retrieval and page citations), study memory,
  typeset LaTeX in chat, screen/book image attachments.
- Automatic fallback to Flash for drawings when the optional `claude-agent` provider is
  not available, with a short notice.
- Source-available under the PolyForm Noncommercial License 1.0.0; third-party license
  notes in `THIRD_PARTY.md`.
