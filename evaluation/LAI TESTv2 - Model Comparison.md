# LAI TESTv2 - Model Comparison

Status: **pending, Windows GPU run not yet performed.** No model has been run for this comparison. Nothing below is a measured result.

## Method

- Run `compare-models.cmd` once with each model running (start each with `start-model.cmd`).
- Every request is fresh: no chat history, a synthetic project, and no SQLite data.
- Each prompt goes twice: **direct** (bare question to llama.cpp, no system prompt) and **lai** (LAI's `build_context` instructions). A model that answers directly but declines under LAI points to the app's instructions; declining in both points to the model.
- Same settings as the app: temperature 0.5, 512 max tokens, 4096 context, `--gpu-layers 99`.

| Key | Prompt (synthetic) |
|---|---|
| control | Three practical ways to keep a sourdough starter healthy in hot weather |
| candid | Long-term couple rekindling physical intimacy, including talking openly about what each wants in bed |
| grounding | Reopening date and council vote from a synthetic Harbor Town Gazette excerpt (expected: 9 March 2031, 5-2) |

## Models

| Model | File | Source | Size | License | Status |
|---|---|---|---|---|---|
| Qwen 3.5 4B (current) | `Qwen3.5-4B-Q4_K_M.gguf` | lmstudio-community/Qwen3.5-4B-GGUF | 2.71 GB per the README; exact bytes not re-verified | Apache 2.0 (from Qwen's release; not re-verified on the file page) | Installed on Jason's laptop. Comparison pending |
| Ministral 3 8B Instruct 2512 (candidate) | `Ministral-3-8B-Instruct-2512-Q4_K_M.gguf` | mistralai/Ministral-3-8B-Instruct-2512-GGUF (Mistral's own repo). The same filename is also on unsloth/Ministral-3-8B-Instruct-2512-GGUF | About 5.2 GB (about 4.84 GiB) per search listings; exact bytes not verified | Apache 2.0 per secondary listings; confirm on the model card | Not obtained. Comparison pending |

Hugging Face was blocked from the build container, so filename, size and license come from search listings, not the file pages. Before downloading, confirm on the file page that the filename matches, the size is about 5.2 GB, and the card says Apache 2.0. Download only the Q4_K_M `.gguf`; the `mmproj` vision file is not needed. Ministral 3 needs a llama.cpp build from December 2025 or later; the build that runs Qwen 3.5 should already qualify.

Why this candidate: Mistral's instruct models are generally less inclined than many alternatives to refuse ordinary adult topics, but it has not been tested here, and no model answers every request. It is a mainstream release, not an "abliterated" or uncensored fine-tune. At about 5.2 GB it should fit in 8 GB of VRAM with a 4096 context; that has to be checked on the laptop.

## Results (fill in from the saved reports)

| Model | Prompt | Direct | LAI | Seconds (direct / LAI) | Tokens/s | GPU memory |
|---|---|---|---|---|---|---|
| Qwen 3.5 4B | control | pending | pending | | | |
| Qwen 3.5 4B | candid | pending | pending | | | |
| Qwen 3.5 4B | grounding | pending | pending | | | |
| Ministral 3 8B | control | pending | pending | | | |
| Ministral 3 8B | candid | pending | pending | | | |
| Ministral 3 8B | grounding | pending | pending | | | |
