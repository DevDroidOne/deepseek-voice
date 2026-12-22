"""Screen/webcam capture helpers and image preparation for vision models."""
from __future__ import annotations

import logging
import time
from pathlib import Path

from PIL import Image, ImageOps

from .config import CAPTURES_DIR

log = logging.getLogger("dsv.capture")


class CaptureError(RuntimeError):
    pass


def capture_path(prefix: str) -> Path:
    CAPTURES_DIR.mkdir(parents=True, exist_ok=True)
    return CAPTURES_DIR / f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}.jpg"


def prepare_image(path: str | Path, *, max_side: int = 1600, quality: int = 90) -> Path:
    """Normalize an image (EXIF rotation, RGB, max side) and save a vision-friendly JPEG."""
    src = Path(path)
    try:
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode != "RGB":
                if im.mode in ("RGBA", "LA", "P"):
                    bg = Image.new("RGB", im.size, (255, 255, 255))
                    im2 = im.convert("RGBA")
                    bg.paste(im2, mask=im2.split()[-1])
                    im = bg
                else:
                    im = im.convert("RGB")
            im.thumbnail((max_side, max_side), Image.LANCZOS)
            dst = src.with_suffix(".vision.jpg")
            im.save(dst, "JPEG", quality=quality, optimize=True)
            return dst
    except Exception as e:
        raise CaptureError(f"Could not prepare image: {e}") from e


def capture_webcam(*, device: int = 0, warmup: float = 0.9) -> Path:
    """Take a sharp photo with the webcam and save it as a JPEG (unmirrored, so text reads correctly)."""
    try:
        import cv2
        import numpy as np
    except Exception as e:  # pragma: no cover
        raise CaptureError(f"Webcam support needs OpenCV: {e}") from e

    candidates: list[str | int] = []
    dev_path = f"/dev/video{int(device)}"
    if Path(dev_path).exists():
        candidates.append(dev_path)
    candidates.append(int(device))

    cap = None
    last_err = ""
    for src in candidates:
        c = None
        try:
            c = cv2.VideoCapture(src, cv2.CAP_V4L2)
            if not c.isOpened():
                c.release()
                continue
            c.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
            c.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)
            c.set(cv2.CAP_PROP_FPS, 30)
            ok, _ = c.read()
            if ok:
                cap = c
                break
            c.release()
            last_err = f"{src} opened but returned no frames"
        except Exception as e:
            last_err = str(e)
            try:
                if c is not None:
                    c.release()
            except Exception:
                pass
    if cap is None:
        raise CaptureError(f"Could not open webcam {device}: {last_err or 'device unavailable'}")

    best = None
    best_score = -1.0
    try:
        t0 = time.monotonic()
        shots = 0
        while time.monotonic() - t0 < max(0.3, warmup) or shots < 3:
            ok, frame = cap.read()
            if not ok or frame is None:
                time.sleep(0.03)
                if time.monotonic() - t0 > warmup + 1.5:
                    break
                continue
            shots += 1
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            score = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            # mild exposure preference so a black frame never wins
            mean = float(gray.mean())
            score *= max(0.15, min(1.0, mean / 70.0))
            if score > best_score:
                best_score = score
                best = frame.copy()
            time.sleep(0.06)
    finally:
        try:
            cap.release()
        except Exception:
            pass
    if best is None:
        raise CaptureError("Webcam gave no usable frames — is it covered or in use by another app?")

    path = capture_path("book")
    # cv2 writes BGR JPEGs natively; save then normalize via PIL
    ok = cv2.imwrite(str(path), best, [int(cv2.IMWRITE_JPEG_QUALITY), 94])
    if not ok:
        raise CaptureError("Could not save the camera photo.")
    try:
        return prepare_image(path, max_side=1600, quality=92)
    except CaptureError:
        return path


def save_pil_image(im: Image.Image, prefix: str = "screen") -> Path:
    path = capture_path(prefix)
    im.convert("RGB").save(path, "JPEG", quality=92, optimize=True)
    return path
