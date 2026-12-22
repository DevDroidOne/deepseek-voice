#!/usr/bin/env bash
# Launch the DeepSeek Voice desktop companion with its bundled virtualenv.
set -euo pipefail
cd "$(dirname "$0")"

# Qt's xcb platform plugin needs libxcb-cursor.so.0. Install the system package
# (e.g. libxcb-cursor0) or place the library under vendor/qtlibs (gitignored).
export LD_LIBRARY_PATH="$PWD/vendor/qtlibs${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
# Qt WebEngine is most reliable with software GL; the GPU is left to Whisper.
export QT_OPENGL="${QT_OPENGL:-software}"
_extra="--no-sandbox --disable-gpu --disable-dev-shm-usage"
if [[ "${QTWEBENGINE_CHROMIUM_FLAGS:-}" != *"--disable-gpu"* ]]; then
  export QTWEBENGINE_CHROMIUM_FLAGS="${QTWEBENGINE_CHROMIUM_FLAGS:+$QTWEBENGINE_CHROMIUM_FLAGS }$_extra"
fi
exec .venv/bin/python -m app "$@"
