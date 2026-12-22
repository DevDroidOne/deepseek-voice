# Third-party dependencies, models, and licenses

DeepSeek Voice itself is licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE.md).
Third-party software and model weights keep their own licenses. This file is a
convenience summary, not legal advice; check each project's license text before
redistributing a bundled environment, built frontend, model files, or binary.

**Nothing in this repository redistributes third-party GPL/LGPL/AGPL code, binaries, or
model weights.** The repository tracks only the app's own source, configuration,
lockfiles/requirements, docs, tests, and build scripts. Dependency packages are
downloaded by `pip`/`npm`; model files are downloaded into gitignored `models/`;
`board/dist/`, `board/node_modules/`, `.venv/`, and `vendor/` are gitignored.

## Python runtime dependencies (`requirements.txt`, plus optional `requirements-gpu.txt`)

| Package(s) | License | Notes |
|---|---|---|
| `PySide6-Essentials`, `PySide6-Addons`, `PySide6-WebEngine`, `shiboken6` | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only (or commercial Qt license) | Qt 6 bindings and Qt WebEngine/Chromium. If you redistribute a bundled app you must comply with LGPL relinking/notices or the applicable GPL/commercial terms. |
| `pynput` | LGPL-3.0 | Global hotkeys (X11). |
| `python-xlib` | LGPL-2.0-or-later | X11 input support. |
| `evdev` | BSD-3-Clause | Linux input support. |
| `phonemizer` | GPL-3.0-or-later | Used by `kokoro-onnx` for phonemization. |
| `espeakng-loader` | MIT (wrapper); bundles eSpeak NG `libespeak-ng` and `espeak-ng-data` | The bundled eSpeak NG library/data are **GPL-3.0-or-later**. Installed as a separate pip package, not tracked here. |
| `kokoro-onnx` | MIT | Kokoro TTS runtime. |
| `faster-whisper` | MIT | Whisper inference wrapper. |
| `ctranslate2` | MIT | Inference backend. |
| `onnxruntime` | MIT | ONNX inference runtime. |
| `tokenizers`, `huggingface-hub`, `hf-xet`, `safetensors`-related tooling | Apache-2.0 (tokenizers, huggingface-hub, hf-xet) | Model download/tokenization. |
| `av` | BSD-3-Clause | Audio/video decoding for faster-whisper. |
| `numpy` | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | Numerical arrays. |
| `opencv-python-headless` | Apache-2.0 | Webcam capture. |
| `pillow` | MIT-CMU | Image handling. |
| `pymupdf`, `pymupdf4llm`, `pymupdf-layout` | **AGPL-3.0** or Artifex commercial license | PDF text extraction. `pymupdf4llm`/`pymupdf-layout` 2.x are compatibility packages for `pymupdf` 2.x under the same license. AGPL obligations apply if you distribute or offer a modified/network service using PyMuPDF; installed as a pip dependency. |
| `requests`, `urllib3`, `certifi`, `charset-normalizer`, `idna` | Apache-2.0 / MIT / MPL-2.0 | HTTP client stack (`certifi` is MPL-2.0). |
| `anyio`, `attrs`, `httpx2`, `httpcore2`, `h11` | MIT / BSD-3-Clause | Async/HTTP dependencies. |
| `nvidia-cublas-cu12`, `nvidia-cuda-nvrtc-cu12`, `nvidia-cudnn-cu12` | NVIDIA proprietary (CUDA redistribution terms) | Optional GPU acceleration for Whisper, listed in `requirements-gpu.txt`; not needed for CPU-only installs. |
| `pynput`-adjacent input and utility packages (`click`, `cloudpickle`, `dlinfo`, `filelock`, `fsspec`, `joblib`, `json-repair`, `langdetect`, `networkx`, `psutil`, `protobuf`, `pyyaml`, `rank-bm25`, `six`, `tqdm`, `truststore`, `typing-extensions`) | MIT / BSD-3-Clause / Apache-2.0 / MPL-2.0 | `tqdm` is MPL-2.0 AND MIT; `typing-extensions` is PSF-2.0; `pymupdf-layout` tooling pulled in by PyMuPDF. |
| `pytest`, `pluggy`, `iniconfig`, `packaging`, `pygments` | MIT / Apache-2.0 OR BSD-2-Clause / BSD-2-Clause | Test tooling (not needed to run the app, but listed in `requirements.txt`). |

## JavaScript dependencies (`board/package.json`)

Built locally with npm; no `node_modules/` or `board/dist/` is tracked.

| Package | License |
|---|---|
| `react`, `react-dom` | MIT |
| `@excalidraw/excalidraw` | MIT (bundled fonts/assets have their own licenses, e.g. OFL/Apache-2.0) |
| `katex` | MIT |
| `mathjax-full` | Apache-2.0 |
| `esbuild` | MIT |

## Model weights and data (downloaded to `models/`, gitignored)

| Model | License | Source |
|---|---|---|
| Kokoro-82M (`kokoro-v1.0.onnx`) | Apache-2.0 | `hexgrad/Kokoro-82M` and the kokoro-onnx release files |
| Kokoro voices (`voices-v1.0.bin`) | Distributed with the Kokoro-82M / kokoro-onnx model-files release; check the release/model card for current terms | kokoro-onnx GitHub release `model-files-v1.0` |
| faster-whisper large-v3-turbo (`faster-whisper-large-v3-turbo/`) | MIT (per the Hugging Face model card; derived from OpenAI Whisper large-v3-turbo, MIT) | `mobiuslabsgmbh/faster-whisper-large-v3-turbo` on Hugging Face |

## System components (not bundled)

PipeWire, PulseAudio/PipeWire-Pulse (`pactl`, `pacat`), EasyEffects, Qt xcb plugins,
X11 libraries, CUDA drivers, OpenCode, OpenCode Go models (DeepSeek Flash/Flash Fast),
and optional Anthropic Claude models are external components/services used at runtime
and are governed by their own licenses and terms.

## Commercial/noncommercial interaction

The PolyForm Noncommercial license restricts this project's own code to noncommercial
use. That does not change the terms of third-party dependencies. If you redistribute a
package that includes GPL/LGPL/AGPL components (for example, an installer bundling a
virtualenv, Qt libraries, eSpeak NG, or PyMuPDF), you are responsible for complying with
those licenses (source/notices, relinking rights for LGPL, and AGPL obligations as
applicable).
