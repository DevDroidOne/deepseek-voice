#!/usr/bin/env python3
"""Download the local speech models (Kokoro TTS and faster-whisper).

Usage:
    .venv/bin/python scripts/fetch_models.py            # skip existing files
    .venv/bin/python scripts/fetch_models.py --force    # re-download

Models go under models/ (gitignored):
  models/kokoro/kokoro-v1.0.onnx
  models/kokoro/voices-v1.0.bin
  models/faster-whisper-large-v3-turbo/model.bin, config.json, tokenizer.json, ...
"""
from __future__ import annotations

import argparse
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODELS_DIR = ROOT / "models"

WHISPER_REPO = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
KOKORO_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
KOKORO_FILES = ("kokoro-v1.0.onnx", "voices-v1.0.bin")


def download_file(url: str, dest: Path, *, force: bool = False) -> None:
    if dest.exists() and dest.stat().st_size > 0 and not force:
        print(f"already present: {dest}")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    print(f"downloading {url} -> {dest}")
    with urllib.request.urlopen(url, timeout=60) as resp, tmp.open("wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done * 100 // total:3d}% ({done // (1024 * 1024)} / "
                      f"{total // (1024 * 1024)} MiB)", end="", flush=True)
        if total:
            print()
    tmp.replace(dest)


def fetch_whisper(models_dir: Path, *, force: bool = False) -> Path:
    dest = models_dir / "faster-whisper-large-v3-turbo"
    if (dest / "model.bin").exists() and (dest / "config.json").exists() and not force:
        print(f"already present: {dest}")
        return dest
    try:
        from huggingface_hub import snapshot_download
    except ImportError:
        print("huggingface_hub is missing. Install requirements first:\n"
              "  .venv/bin/pip install -r requirements.txt", file=sys.stderr)
        raise SystemExit(1)
    print(f"downloading {WHISPER_REPO} -> {dest}")
    snapshot_download(repo_id=WHISPER_REPO, local_dir=str(dest))
    return dest


def fetch_kokoro(models_dir: Path, *, force: bool = False) -> Path:
    dest = models_dir / "kokoro"
    for name in KOKORO_FILES:
        download_file(f"{KOKORO_BASE}/{name}", dest / name, force=force)
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Download Kokoro and Whisper models")
    ap.add_argument("--models-dir", type=Path, default=DEFAULT_MODELS_DIR)
    ap.add_argument("--force", action="store_true", help="re-download even if files exist")
    args = ap.parse_args(argv)
    models_dir = args.models_dir.expanduser().resolve()
    fetch_kokoro(models_dir, force=args.force)
    fetch_whisper(models_dir, force=args.force)
    print(f"models ready in {models_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
