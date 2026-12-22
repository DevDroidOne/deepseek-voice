# Changelog

All notable changes to DeepSeek Voice are recorded here.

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
