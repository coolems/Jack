"""Constants - verified against HuggingFace + GitHub APIs."""

MIN_PYTHON = (3, 12)

HF_MODEL_REPO = "unsloth/Qwen3.8-27B-GGUF"
# Faster sibling of the same Qwen3.8-27B weights: Dirk's UD quants keep the MTP head and
# ship a leaner chat template (measured faster generation). Verified 2026-10-05 via the HF
# tree API; used for the Q4_K_S / Q4_K_XL / Q5_K_XL / Q6_K menu points.
HF_DIRK_REPO = "peculiar-ragdoll/Dirk-Qwen3.8-27B-GGUF"
HF_OCR_REPO = "ggml-org/GLM-OCR-GGUF"

# Vision projector (mmproj) for the main model - lives in the SAME HF repo as each GGUF
# (both repos ship mmproj-F16.gguf, byte-identical size). Verified 2026-10-03 via the HF
# tree API; mmproj-F16.gguf is what our discovery code (_find_generic_mmproj) prefers when
# it sits NEXT TO the model file (the model's own folder is searched first), so init places
# it there.
HF_MMPROJ_FILE = "mmproj-F16.gguf"
MMPROJ_SIZE = 927_607_488

LLAMA_BUILD = "b10441"   # PINNED build this codebase is written against (see providers/llama/code/ docs)
GH_RELEASE_BASE = f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_BUILD}"
# All llama.cpp binaries live FLAT inside providers/llama/code/ (the updater uses the same URLs).
CODE_DIRNAME = "code"    # subfolder of providers/llama holding every downloaded llama file
# NOTE (verified 2026-09-19 via the GitHub releases API): the Windows CUDA asset is
# versioned per CUDA toolkit - b10441 ships "cuda-12.4", NOT a bare "cuda" name (that one 404s).
LLAMA_ZIP_CUDA = f"{GH_RELEASE_BASE}/llama-b10441-bin-win-cuda-12.4-x64.zip"
LLAMA_ZIP_CUDA_SIZE = 250_792_863
# CPU fallback (used only when nvidia-smi finds no NVIDIA card on the machine).
LLAMA_ZIP_CPU = f"{GH_RELEASE_BASE}/llama-b10441-bin-win-cpu-x64.zip"
LLAMA_ZIP_CPU_SIZE = 18_477_134
CUDART_ZIP_124 = f"{GH_RELEASE_BASE}/cudart-llama-bin-win-cuda-12.4-x64.zip"
CUDART_ZIP_SIZE = 391_443_627

# Default init model (NO menu at init - picked automatically from the detected GPU tier).
DEFAULT_QUANT_MIN_VRAM_GB = 8   # >= this VRAM -> DEFAULT_QUANT, below it -> smallest usable quant
DOWNLOAD_OCR_DEFAULT = True     # GLM-OCR (+mmproj) is fetched by default on every init

# (quant label, exact HF filename, size in bytes, HF repo "owner/name") - sizes verified via the HF tree API.
QUANTS: list[tuple[str, str, int, str]] = [
    # NOTE: IQ1_S is NOT offered - it is not smart enough to drive our agentic code.
    ("IQ1_M",   "Qwen3.8-27B-UD-IQ1_M.gguf",    6_729_166_848, HF_MODEL_REPO),
    ("IQ2_XXS", "Qwen3.8-27B-UD-IQ2_XXS.gguf",  7_266_070_528, HF_MODEL_REPO),
    ("IQ2_S",   "Qwen3.8-27B-UD-IQ2_S.gguf",    8_371_970_048, HF_MODEL_REPO),
    ("Q2_K_XL", "Qwen3.8-27B-UD-Q2_K_XL.gguf",  9_828_981_664, HF_MODEL_REPO),
    ("IQ3_XXS", "Qwen3.8-27B-UD-IQ3_XXS.gguf", 10_934_860_704, HF_MODEL_REPO),
    ("IQ3_S",   "Qwen3.8-27B-UD-IQ3_S.gguf",   12_040_883_104, HF_MODEL_REPO),
    ("Q3_K_XL", "Qwen3.8-27B-UD-Q3_K_XL.gguf", 13_146_393_504, HF_MODEL_REPO),
    ("IQ4_XS",  "Qwen3.8-27B-UD-IQ4_XS.gguf",  14_252_845_984, HF_MODEL_REPO),
    # Q4 / Q5 / Q6 points below use Dirk's UD quants (faster - leaner template + MTP head).
    ("Q4_K_S",  "Dirk-Qwen3.8-27B-UD-Q4_K_S.gguf",   15_358_232_096, HF_DIRK_REPO),
    ("Q4_K_M",  "Qwen3.8-27B-UD-Q4_K_M.gguf",       16_464_440_224, HF_MODEL_REPO),
    ("Q4_0",    "Qwen3.8-27B-Q4_0.gguf",            16_056_478_688, HF_MODEL_REPO),
    ("Q4_K_XL", "Dirk-Qwen3.8-27B-UD-Q4_K_XL.gguf", 17_559_197_216, HF_DIRK_REPO),
    ("Q4_1",    "Qwen3.8-27B-Q4_1.gguf",            17_540_705_248, HF_MODEL_REPO),
    ("Q5_K_S",  "Qwen3.8-27B-UD-Q5_K_S.gguf",       18_665_753_504, HF_MODEL_REPO),
    ("Q5_K_M",  "Qwen3.8-27B-UD-Q5_K_M.gguf",       19_771_509_664, HF_MODEL_REPO),
    ("Q5_K_XL", "Dirk-Qwen3.8-27B-UD-Q5_K_XL.gguf", 20_876_957_216, HF_DIRK_REPO),
    ("Q6_K",    "Dirk-Qwen3.8-27B-UD-Q6_K.gguf",    21_983_696_416, HF_DIRK_REPO),
    ("Q6_K_M",  "Qwen3.8-27B-UD-Q6_K_M.gguf",       23_088_409_504, HF_MODEL_REPO),
    ("Q6_K_L",  "Qwen3.8-27B-UD-Q6_K_L.gguf",       24_193_919_904, HF_MODEL_REPO),
    ("Q8_0",    "Qwen3.8-27B-Q8_0.gguf",            29_047_086_048, HF_MODEL_REPO),
]
OCR_FILES: list[tuple[str, int]] = [
    ("GLM-OCR-Q8_0.gguf",        950_433_408),
    ("mmproj-GLM-OCR-Q8_0.gguf", 484_403_648),
]

# ---- Basalt provider (providers/basalt/) -----------------------------------
# Same layout contract as llama: ALL runtime files live FLAT-ish under a "code" subfolder
# (code/bin/basalt.exe keeps the archive's own structure), models go into "models".
BASALT_PROVIDER_DIRNAME = "basalt"
BASALT_GH_REPO = "jesdga95/basalt"
BASALT_CODE_DIRNAME = CODE_DIRNAME          # "code" - same name as the llama one
BASALT_MODELS_DIRNAME = "models"
# Folders mirrored from a release archive into code/ (the upstream tree itself).
BASALT_CODE_FOLDERS = ("bin", "serve", "tools", "data", "docs")
# Default packs downloaded by init into providers/basalt/models/ (resumable, HF resolve URLs).
# (label, repo, filename, size_bytes) - sizes verified against the HF tree API.
BASALT_PACKS: list[tuple[str, str, str, int]] = [
    ("qwen4-35b-a3b-nvfp4", "jesdga/Qwen4-35B-A3B-Basalt", "Qwen4-35B-A3B-NVFP4.basalt", 34_384_266_479),
]


def basalt_release_zip_url(tag: str) -> str:
    """Windows x64 release-archive URL for a basalt tag like 'v0.7.0'."""
    return f"https://github.com/{BASALT_GH_REPO}/releases/download/{tag}/basalt-{tag.lstrip('v')}-windows-x64.zip"


# ---- Engine choice -----------------------------------------------------------
# Init detects the GPU via nvidia-smi and decides WHICH engine to set up automatically:
#   - RTX 5090-class card (>= BASALT_MIN_VRAM_GB VRAM) -> Basalt (its NVFP4 pack above);
#     no llama model is downloaded on such machines.
#   - every other NVIDIA card / CPU-only               -> llama.cpp + its default quant.
BASALT_MIN_VRAM_GB = 24      # >= this VRAM -> Basalt path; below it -> llama path
# Known local copies of a Basalt pack that init may reuse instead of re-downloading
# (exact byte-size match required before anything is copied). First hit wins.
BASALT_LOCAL_PACK_SOURCES: tuple[str, ...] = (
    r"D:\AI\ZZ_models\Basalt070_qwen4_nvfp4\Qwen4-35B-A3B-NVFP4.basalt",
)

# ---- ripgrep (search_tools: grep + glob_files) -------------------------------------
# Same upstream as deepseek-harness: @vscode/ripgrep 1.18.0, whose optional platform
# package ships the binary. Verified 2026-11-06 by fetching the tarball, extracting
# package/bin/rg.exe and running it (ripgrep 15.0.0, features:+pcre2). npm ships a
# .tgz (gzip tar), NOT a zip - see downloads.extract_member().
RG_PKG = "@vscode/ripgrep-win32-x64"
RG_VERSION = "1.18.0"
# npm's tarball path uses the package name WITHOUT the scope after the '-' separator
# (verified 2026-11-06 by downloading it): .../@vscode/ripgrep-win32-x64/-/ripgrep-win32-x64-<ver>.tgz
RG_TARBALL_URL = f"https://registry.npmjs.org/{RG_PKG}/-/ripgrep-win32-x64-{RG_VERSION}.tgz"
RG_TARBALL_SIZE = 2_111_160
RG_TARBALL_SHA256 = "725006b9662fa0f73cb0dc7d62b666524b80cfe125214ca75dab5293ef9e4203"
RG_MEMBER = "package/bin/rg.exe"          # the only file we take out of the tarball
RG_BINARY_SIZE = 5_429_760
RG_BINARY_SHA256 = "f9dde63498b3193f098355dbec97af99dc4f6b8fa0df5ed04114a03012c042cb"
RG_RUNTIME_NAME = "search_tool"           # name used by tools/tool_bootstrap/runtime_paths.py