"""Paths, model tiers, and persistent user settings."""
from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
BOARD_DIR = ROOT / "board"
DIST_BOARD_DIR = BOARD_DIR / "dist"
WORKSPACE_DIR = ROOT / "workspace"
MODELS_DIR = ROOT / "models"
KOKORO_MODEL = MODELS_DIR / "kokoro" / "kokoro-v1.0.onnx"
KOKORO_VOICES = MODELS_DIR / "kokoro" / "voices-v1.0.bin"
WHISPER_DIR = MODELS_DIR / "faster-whisper-large-v3-turbo"
DATA_DIR = Path(os.environ.get("DSV_DATA_DIR") or (ROOT / "data")).expanduser().resolve()
DOCS_DIR = DATA_DIR / "docs"
DOC_FILES_DIR = DOCS_DIR / "files"
CAPTURES_DIR = DATA_DIR / "captures"
BOARD_IMAGES_DIR = DATA_DIR / "board_images"
LOG_DIR = ROOT / "logs"
SAMPLES_DIR = ROOT / "samples"

SETTINGS_PATH = DATA_DIR / "settings.json"
STATE_PATH = DATA_DIR / "state.json"

# DeepSeek Flash (OpenCode Go) is the default; Claude Sonnet is selectable and runs
# through the "claude-agent" provider (the user's Claude login). All traffic goes
# through the local OpenCode service. "balanced" is the main Flash chat workhorse
# (including deep reasoning); "fast" is Flash Fast (used sparingly). Research and
# board drawings follow their own settings (drawings default to Sonnet).
TIER_MODELS: dict[str, dict[str, str]] = {
    "fast": {
        "providerID": "opencode-go",
        "id": "deepseek-v4.1-flash-fast",
        "label": "Flash Fast",
        "full": "DeepSeek V4.1 Flash Fast",
        "short": "Fast",
    },
    "balanced": {
        "providerID": "opencode-go",
        "id": "deepseek-v4.1-flash",
        "label": "Flash",
        "full": "DeepSeek V4.1 Flash",
        "short": "Flash",
    },
    "sonnet": {
        "providerID": "claude-agent",
        "id": "sonnet",
        "label": "Sonnet",
        "full": "Claude Sonnet",
        "short": "Sonnet",
    },
}

TIER_IDS = ("fast", "balanced", "sonnet")
MODE_OVERRIDES = ("auto", "fast", "balanced", "sonnet")
# Model for research/drawing sub-agents: follow the chat model, or force one.
AGENT_MODELS = ("follow", "flash", "sonnet")

TUTOR_AGENT = "voice-tutor"
RESEARCH_AGENT = "voice-research"
VISUAL_AGENT = "voice-visual"
REPORTER_AGENT = "voice-reporter"


def ensure_dirs() -> None:
    for p in (DATA_DIR, DOCS_DIR, DOC_FILES_DIR, CAPTURES_DIR, BOARD_IMAGES_DIR, LOG_DIR, SAMPLES_DIR):
        p.mkdir(parents=True, exist_ok=True)


@dataclass
class Settings:
    # --- voice / TTS -------------------------------------------------------
    voice: str = "af_heart"
    speed: float = 1.05
    volume: float = 0.75             # gentle default so the first spoken line cannot startle
    auto_language_voice: bool = True

    # --- conversation / STT ------------------------------------------------
    stt_language: str = "en"          # "auto" lets Whisper detect
    # Slightly longer pause before ending a turn: dictating a research question or
    # thinking mid-sentence shouldn't send a cut-off fragment as a full request.
    endpoint_silence: float = 0.80    # seconds of silence that ends your turn
    barge_in: bool = True             # let you interrupt by speaking
    speaker_safe: bool = False        # half duplex: ignore mic while assistant talks

    # --- audio routing -----------------------------------------------------
    echo_cancel: bool = True          # use PipeWire echo cancel (requires restart)
    mic_source: str = ""              # optional Pulse/PipeWire source name; blank = system default
    sink: str = ""                    # optional Pulse/PipeWire sink name; blank = system default

    # --- OpenCode / workspace ---------------------------------------------
    workspace: str = str(WORKSPACE_DIR)
    webcam_device: int = 0

    # --- study behaviour ---------------------------------------------------
    budget_saver: bool = True         # conserve OpenCode Go credits: Flash-Fast only for tiny chit-chat in Auto
    max_doc_chunks: int = 4           # passages pulled from the document library per turn
    docs_enabled: bool = True
    study_memory: bool = True         # remember struggled topics locally for later quizzes/review
    auto_show_board: bool = True      # pop the study board open when a visual is ready
    always_on_top: bool = True
    # --- chat reasoning effort (Flash balanced turns) ---------------------
    # "high": stronger answers by default (the default)
    # "auto": high only for hard, factual-precision, or grounded (docs/image/research) turns
    # "max": strongest reasoning effort for every chat turn (slower)
    # "standard": model default effort (fastest; explicit "think hard" still escalates once)
    chat_effort: str = "high"
    agent_model: str = "follow"       # research/drawing sub-agents: see AGENT_MODELS
    drawing_agent: str = "sonnet"     # board drawings model: "sonnet", "flash" or "follow" (= agent_model)
    # --- drawing sub-agent quality policy ---------------------------------
    # "best": every drawing uses drawing_best_variant reasoning effort (high or max).
    # "auto": simple cards/formulas -> low effort; complex diagrams/plots -> best variant.
    # "on_request": low effort unless the request explicitly asks to be careful / use the best model.
    # "standard": low effort, the default (an explicit best/careful request still wins).
    drawing_model: str = "standard"
    drawing_best_variant: str = "max"         # "high" or "max" reasoning effort for the better drawing model
    drawing_escalate_keywords: list[str] = field(default_factory=list)  # extra phrases that trigger best in auto mode

    # --- UI ----------------------------------------------------------------
    window_x: int | None = None
    window_y: int | None = None
    window_w: int = 446
    window_h: int = 760
    board_w: int = 620
    board_h: int = 720

    def validate(self) -> None:
        if self.voice not in VOICE_LABELS:
            self.voice = "af_heart"
        self.speed = min(1.35, max(0.7, float(self.speed)))
        self.volume = min(1.0, max(0.5, float(self.volume)))
        self.endpoint_silence = min(1.5, max(0.3, float(self.endpoint_silence)))
        self.max_doc_chunks = min(8, max(1, int(self.max_doc_chunks)))
        self.webcam_device = int(self.webcam_device)
        self.study_memory = bool(self.study_memory)
        if self.chat_effort not in ("high", "auto", "standard", "max"):
            self.chat_effort = "high"
        if self.agent_model not in AGENT_MODELS:
            self.agent_model = "follow"
        if self.drawing_agent not in AGENT_MODELS:
            self.drawing_agent = "sonnet"
        if self.drawing_model not in ("auto", "on_request", "best", "standard"):
            self.drawing_model = "standard"
        if self.drawing_best_variant not in ("high", "max"):
            self.drawing_best_variant = "max"
        if not isinstance(self.drawing_escalate_keywords, list):
            self.drawing_escalate_keywords = []
        else:
            self.drawing_escalate_keywords = [
                str(k).strip() for k in self.drawing_escalate_keywords if str(k).strip()
            ][:80]


# Friendly labels for the Kokoro v1.0 voices bundled with the app.
VOICE_GROUPS: dict[str, list[tuple[str, str]]] = {
    "English (US) — female": [
        ("af_heart", "heart · warm"),
        ("af_bella", "bella · bright"),
        ("af_nova", "nova · clear"),
        ("af_sarah", "sarah · friendly"),
        ("af_sky", "sky · light"),
        ("af_aoede", "aoede · calm"),
        ("af_kore", "kore · confident"),
        ("af_nicole", "nicole · soft"),
        ("af_river", "river · relaxed"),
        ("af_jessica", "jessica · gentle"),
        ("af_alloy", "alloy · neutral"),
    ],
    "English (US) — male": [
        ("am_michael", "michael · warm"),
        ("am_fenrir", "fenrir · deep"),
        ("am_echo", "echo · clear"),
        ("am_eric", "eric · steady"),
        ("am_liam", "liam · easy"),
        ("am_onyx", "onyx · rich"),
        ("am_puck", "puck · playful"),
        ("am_adam", "adam · direct"),
        ("am_santa", "santa · avuncular"),
    ],
    "English (UK)": [
        ("bf_emma", "emma · female"),
        ("bf_alice", "alice · female"),
        ("bf_isabella", "isabella · female"),
        ("bf_lily", "lily · female"),
        ("bm_george", "george · male"),
        ("bm_fable", "fable · male"),
        ("bm_lewis", "lewis · male"),
        ("bm_daniel", "daniel · male"),
    ],
    "Spanish": [("ef_dora", "dora · female"), ("em_alex", "alex · male"), ("em_santa", "santa · male")],
    "French": [("ff_siwis", "siwis · female")],
    "Italian": [("if_sara", "sara · female"), ("im_nicola", "nicola · male")],
    "Portuguese (BR)": [("pf_dora", "dora · female"), ("pm_alex", "alex · male"), ("pm_santa", "santa · male")],
    "Hindi": [("hf_alpha", "alpha · female"), ("hf_beta", "beta · female"), ("hm_omega", "omega · male"), ("hm_psi", "psi · male")],
    "Japanese": [("jf_alpha", "alpha · female"), ("jm_kumo", "kumo · male")],
    "Chinese (Mandarin)": [
        ("zf_xiaoxiao", "xiaoxiao · female"),
        ("zf_xiaoyi", "xiaoyi · female"),
        ("zm_yunxi", "yunxi · male"),
        ("zm_yunjian", "yunjian · male"),
    ],
}

VOICE_LABELS: dict[str, str] = {
    voice: f"{voice} — {label}"
    for group in VOICE_GROUPS.values()
    for voice, label in group
}

# Verified-sounding language voices used when the assistant answers in another language.
AUTO_LANGUAGE_VOICE: dict[str, tuple[str, str]] = {
    "es": ("ef_dora", "es"),
    "fr": ("ff_siwis", "fr-fr"),
    "it": ("if_sara", "it"),
    "pt": ("pf_dora", "pt-br"),
    "hi": ("hf_alpha", "hi"),
}

VOICE_LANG: dict[str, str] = {"en": "en-us"}
for _v in VOICE_GROUPS["English (UK)"]:
    VOICE_LANG[_v[0]] = "en-gb"
for _group, _lang in (("Spanish", "es"), ("French", "fr-fr"), ("Italian", "it"),
                      ("Portuguese (BR)", "pt-br"), ("Hindi", "hi"), ("Japanese", "ja"),
                      ("Chinese (Mandarin)", "zh")):
    for _v, _ in VOICE_GROUPS[_group]:
        VOICE_LANG[_v[0]] = _lang


_settings_lock = threading.Lock()


def load_settings(path: Path | None = None) -> Settings:
    path = path or SETTINGS_PATH
    s = Settings()
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        valid = {f.name for f in fields(Settings)}
        for k, v in raw.items():
            if k in valid and v is not None or (k in valid and v is None and k in ("window_x", "window_y")):
                setattr(s, k, v)
    except Exception:
        pass
    s.validate()
    return s


def save_settings(settings: Settings, path: Path | None = None) -> None:
    path = path or SETTINGS_PATH
    with _settings_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
        tmp.replace(path)
