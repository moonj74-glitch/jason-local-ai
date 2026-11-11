# LAI TESTv2 - Model Comparison

Status: **pending, Windows GPU run not yet performed.** No model has been run for this comparison. Nothing below is a measured result.

## Method

- Run `compare-models.cmd` once with each model running (start each with `Start Jason Local AI.cmd` after choosing it in the app).
- Every request is fresh: no chat history, a synthetic project, and no SQLite data.
- Each prompt goes twice: **direct** (bare question to llama.cpp, no system prompt) and **lai** (LAI's `build_context` instructions). A model that answers directly but declines under LAI points to the app's instructions; declining in both points to the model.
- Same settings as the app: temperature 0.5, 512 max tokens, and APPv3 launcher flags (4096 context, `--device CUDA0`, `--gpu-layers 99`, `--reasoning off`).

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

Hugging Face was blocked from the build container, so filename, size and license come from search listings, not the file pages. **All three are unverified.** Before any download, confirm on the file page that the filename matches, the size is about 5.2 GB, and the card states Apache 2.0. Only the Q4_K_M `.gguf` would be needed, not the `mmproj` vision file. Whether Jason's installed llama.cpp build loads this architecture is also unverified.

This is a candidate to test, not a recommendation. Its refusal behavior, speed and whether it fits in the RTX 4070's 8 GB of VRAM with APPv3's flags are unknown until the comparison runs on the laptop. No model answers every request. Qwen remains the working default and stays selectable.

## Results (fill in from the saved reports)

| Model | Prompt | Direct | LAI | Seconds (direct / LAI) | Tokens/s | GPU memory |
|---|---|---|---|---|---|---|
| Qwen 3.5 4B | control | pending | pending | | | |
| Qwen 3.5 4B | candid | pending | pending | | | |
| Qwen 3.5 4B | grounding | pending | pending | | | |
| Ministral 3 8B | control | pending | pending | | | |
| Ministral 3 8B | candid | pending | pending | | | |
| Ministral 3 8B | grounding | pending | pending | | | |
