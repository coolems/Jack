"""Runtime-tab behavior settings: consent auto-approve + image-gen defaults + question-card tint.

The Settings UI "Runtime" tab stores these in settings.json via POST /api/settings. All are
read LIVE on every access, so a save applies to the very next dialog/image generation - no
restart needed. Bad stored values fall back to the defaults below (fail-closed).
"""

from ._base import load_settings

# --- python_exec approval ---
PYTHON_EXEC_AUTO_APPROVE_DEFAULT = "manual"
PYTHON_EXEC_AUTO_APPROVE_SECONDS_DEFAULT = 5

# --- Image generation defaults ---
IMAGE_GEN_TIER_DEFAULT = "auto"
IMAGE_GEN_TIERS = ("auto", "high", "mid", "low")
IMAGE_GEN_WIDTH_DEFAULT = 600
IMAGE_GEN_HEIGHT_DEFAULT = 400
#: Inclusive pixel bounds accepted by POST /api/settings.
IMAGE_GEN_SIZE_MIN, IMAGE_GEN_SIZE_MAX = 32, 4096

# --- Consent cards ---
#: Consent kinds with a card. 'desktop' gates Computer Use (binding an app handle,
#: listing apps, capturing a window, sending input). 'question' is the
#: ask_user_question card: listed so every kind-driven loop stays complete, but it has
#: NO Settings row and its pair is pinned to 'manual' - auto-answering a question would
#: invent an answer the user never gave.
CONSENT_KINDS = ("python", "url", "file", "network", "subprocess", "desktop", "question")
#: settings.json key names per kind (python keeps its historical python_exec_* keys).
CONSENT_SETTING_KEYS = {
    "python":  ("python_exec_auto_approve",        "python_exec_auto_approve_seconds"),
    "url":     ("url_consent_auto_approve",        "url_consent_auto_approve_seconds"),
    "file":    ("file_consent_auto_approve",       "file_consent_auto_approve_seconds"),
    "network": ("network_consent_auto_approve",    "network_consent_auto_approve_seconds"),
    "subprocess": ("subprocess_consent_auto_approve", "subprocess_consent_auto_approve_seconds"),
    "desktop": ("desktop_consent_auto_approve",    "desktop_consent_auto_approve_seconds"),
    "question": ("question_consent_auto_approve",  "question_consent_auto_approve_seconds"),  # pinned manual
}
#: Kinds that can NEVER be auto-answered, whatever settings.json says (fail-closed).
CONSENT_NEVER_AUTO_KINDS = frozenset({"question"})
CONSENT_AUTO_APPROVE_DEFAULT = "manual"
CONSENT_AUTO_APPROVE_SECONDS_DEFAULT = 5

# --- ask_user_question card tint ---
#: Default tint of the ask_user_question card ('#rrggbb', stored as
#: 'question_dialog_color'; the UI applies it live as --question-accent).
QUESTION_DIALOG_COLOR_DEFAULT = "#22c55e"
#: The one accepted shape: '#' + exactly six hex digits.
QUESTION_DIALOG_HEX_LEN = 6
_HEX_DIGITS = "0123456789abcdefABCDEF"


def is_question_dialog_color(raw) -> bool:
    """True when *raw* is exactly '#rrggbb'. POST /api/settings rejects anything else."""
    s = str(raw or "").strip()
    return (len(s) == 1 + QUESTION_DIALOG_HEX_LEN and s[0] == "#"
            and all(c in _HEX_DIGITS for c in s[1:]))


def coerce_question_dialog_color(value) -> str:
    """A stored question-card colour lowercased, or the default when not '#rrggbb'."""
    return str(value).strip().lower() if is_question_dialog_color(value) else QUESTION_DIALOG_COLOR_DEFAULT


def coerce_image_gen_size(value, default: int) -> int:
    """Coerce a stored image-gen dimension to an int inside IMAGE_GEN_SIZE_MIN..MAX.

    A non-int or out-of-range value degrades to the default instead of reaching generation."""
    try:
        v = int(str(value or "").strip())
    except (TypeError, ValueError):
        return default
    if not (IMAGE_GEN_SIZE_MIN <= v <= IMAGE_GEN_SIZE_MAX):
        return default
    return v


def get_runtime_settings() -> dict:
    """Return the live Runtime-tab values from settings.json with safe defaults.

    Keys: python_exec_auto_approve(_seconds), image_gen_tier, image_gen_width,
    image_gen_height, question_dialog_color, approvals[kind] = {"mode", "seconds"}
    for every CONSENT_KIND. Bad stored values fall back to the defaults."""
    settings = load_settings()

    mode = str(settings.get("python_exec_auto_approve") or "").strip().lower()
    if mode not in ("manual", "auto"):
        mode = PYTHON_EXEC_AUTO_APPROVE_DEFAULT

    try:
        seconds = int(str(settings.get("python_exec_auto_approve_seconds") or "").strip())
    except (TypeError, ValueError):
        seconds = 0
    if not (1 <= seconds <= 3600):
        seconds = PYTHON_EXEC_AUTO_APPROVE_SECONDS_DEFAULT

    tier = str(settings.get("image_gen_tier") or "").strip().lower()
    if tier not in IMAGE_GEN_TIERS:
        tier = IMAGE_GEN_TIER_DEFAULT

    width = coerce_image_gen_size(settings.get("image_gen_width"), IMAGE_GEN_WIDTH_DEFAULT)
    height = coerce_image_gen_size(settings.get("image_gen_height"), IMAGE_GEN_HEIGHT_DEFAULT)

    question_color = coerce_question_dialog_color(settings.get("question_dialog_color"))

    # Per-kind auto-approve settings, fully detached: the frontend starts a countdown
    # from THAT kind's values when rendering the card; manual = wait forever.
    approvals = {}
    for _kind in CONSENT_KINDS:
        _mode_key, _sec_key = CONSENT_SETTING_KEYS[_kind]
        if _kind == "python":  # historical defaults keep their values
            _def_mode, _def_sec = PYTHON_EXEC_AUTO_APPROVE_DEFAULT, PYTHON_EXEC_AUTO_APPROVE_SECONDS_DEFAULT
        else:
            _def_mode, _def_sec = CONSENT_AUTO_APPROVE_DEFAULT, CONSENT_AUTO_APPROVE_SECONDS_DEFAULT
        _mode = str(settings.get(_mode_key) or "").strip().lower()
        if _mode not in ("manual", "auto"):
            _mode = _def_mode
        # 'question' is pinned manual no matter what settings.json says.
        if _kind in CONSENT_NEVER_AUTO_KINDS:
            _mode = "manual"
        try:
            _sec = int(str(settings.get(_sec_key) or "").strip())
        except (TypeError, ValueError):
            _sec = 0
        if not (1 <= _sec <= 3600):
            _sec = _def_sec
        approvals[_kind] = {"mode": _mode, "seconds": _sec}
    return {
        "python_exec_auto_approve": mode,
        "python_exec_auto_approve_seconds": seconds,
        "image_gen_tier": tier,
        "image_gen_width": width,
        "image_gen_height": height,
        "question_dialog_color": question_color,
        "approvals": approvals,
    }