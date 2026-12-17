# models\ — where the Strata provider reads its weights

Nothing in this folder is downloaded by itself. A launcher (`ZZZ_STRATA_GGUF.bat`) refuses to
start when it finds no model file here, and says what to do instead. That is on purpose: which
model you run is a decision about VRAM, not something a script should make for you.

## What Strata reads

| Kind | Shape | Named by |
|---|---|---|
| GGUF | one `.gguf`, or a folder of shards `…-00001-of-00002.gguf` | `--model-path <file or folder>` |
| Strata pack | one `.strata` file | `--model-path <file>` |
| A whole family folder | several model folders side by side | `strata.cmd launch` without `--model-path` (it lists what it scans) |

A split GGUF is one model in several files: all shards must be in the same folder, and the
launcher is pointed at the folder, not at a single shard.

## Getting one

```
..\STRATA_GET_GGUF.bat unsloth/Qwen4-35B-A3B-GGUF UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL.gguf
..\STRATA_GET_GGUF.bat <repo> <file> -Check      # header only, writes nothing
```

curl saves it as `models\<file>` and resumes a short file on the next run. A browser download
into this folder works just as well - the folder is the only thing that matters.

## Before you run it

`ZZZ_STRATA_GGUF.bat check` prints the plan without starting anything. The real start is the
same command without `check`. Whatever model you pick, Strata decides the split between VRAM and
RAM itself; if it does not fit, it says so at load instead of swapping the machine to death.

The sizes that matter for this box are the file size (disk) and roughly the same number in GPU
memory plus the KV cache for the context you ask for.
