# Jason Local AI — LAI APPv1

An early, inspectable Windows-first local AI application for Jason Moon.

**Current status:** v0.1.0 foundation. The Python API and static UI can run without third-party Python packages. A separate downloaded **llama.cpp** model server performs inference. This repository contains **no model weights, private manuscripts, training data, or API credentials**.

## What it already does

- Local browser interface at `http://127.0.0.1:8765`.
- Isolated project conversations and editable instructions.
- A project ledger with `proposed`, `accepted`, `held`, and `superseded` statuses.
- Only accepted decisions and holds are included in model instructions; proposed and superseded entries remain visible for inspection.
- Manual source excerpts for grounded questions, without automatic file access.
- Portable JSON export, stored local chat history, and no cloud fallback.
- Loopback-only app and model connections, token-protected writes, and no external frontend assets.

## Downloads for Windows

Use the following official/identified project pages, and verify the filename before downloading. No purchase or account subscription is required for inference.

1. **llama.cpp Windows GPU binaries:** <https://github.com/ggml-org/llama.cpp/releases> — select the current **Windows x64 (CUDA 12)** archive for the NVIDIA RTX 4070 laptop. The release page separately lists required/matching CUDA runtime DLL archives when applicable; follow that release's instructions. Keep the downloaded model server binary and DLLs together. A CPU-only build can work for diagnostics but will be slower.
2. **Model:** <https://huggingface.co/lmstudio-community/Qwen3.5-4B-GGUF/blob/main/Qwen3.5-4B-Q4_K_M.gguf> — select the **2.71 GB Q4_K_M `.gguf` file**, not the entire repository. The separate vision projector is optional and not part of this first text-only test.
3. **Python 3.11+**, only if it is not already installed: <https://www.python.org/downloads/windows/>. The Python application itself requires no `pip install` command.
4. **Source code:** this private repository when created; downloading the code as a GitHub ZIP is sufficient for the first run. Git is optional for an ordinary Windows trial but preferred for continuing Claude/Vibe development.

**Disk:** Plan around 10–20 GB of free working space for one model, runtime files, and local data as a cautious allowance. A custom data folder may be set with `LAI_DATA_DIR`; do not assume `L:` is ready until its remapping and free space have been verified.

## Start the app on Jason's Windows laptop

1. Obtain the GitHub source folder and download the two model-runtime items above to a chosen local drive.
2. Double-click `start-model.cmd`. The first time, paste the full paths to `llama-server.exe` and the `.gguf` model when asked; the launcher remembers both, and the model's folder becomes your model folder. After that it starts whichever model you chose in the app (see **Choose or switch models**). Keep the matching CUDA DLLs beside the executable if that release requires them. The equivalent direct command is:

   ```powershell
   & 'D:\LocalAI\llama.cpp\llama-server.exe' -m 'D:\LocalAI\models\Qwen3.5-4B-Q4_K_M.gguf' --host 127.0.0.1 --port 8080 --ctx-size 4096 --gpu-layers 99
   ```

   These `D:` paths are examples, not claims about Jason's actual folders. If GPU memory runs out, lower the number of GPU layers and measure performance. Do not start the server with a public/LAN host setting.

3. Open a second Command Prompt inside this source folder and run:

   ```cmd
   py -3 -m local_ai
   ```

   You may also double-click `start-local-ai.cmd` on a Windows machine with the Python launcher available.

4. Open <http://127.0.0.1:8765> in a browser on the same computer.

The app deliberately refuses remote model URLs. If the local model server is down, a message will fail visibly; it will not call a provider.

### Choose or switch models

1. Put each `.gguf` file in your model folder (the folder of the first model you pasted, or set it in the app under **Model → Model folder**).
2. In the app's right-hand panel, **Model** shows what is **Running now**, what starts at **Next launch**, and the **Last working** model.
3. Pick an installed model and select **Use this model on next launch**. Files that cannot be used (vision projectors, unfinished downloads, non-GGUF files, later parts of split models) are listed but disabled, with the reason.
4. Close the model window, then double-click `start-model.cmd` again. When it says **Ready**, refresh the app. The new name appears under **Running now** and in the status pill, and each reply records which model answered.
5. **Switch back to …** returns the next launch to the most recent other model that worked (Qwen, the first time). If a chosen model is missing or fails to load, `start-model.cmd` says why and offers the last working model with a single Enter.

The choice is stored in `model-settings.json` beside the SQLite database in your data folder. Switching models never changes projects, documents, instructions or the ledger. If `LAI_MODEL_PATH` is set, the launcher uses that file instead and the app shows a warning. `LAI_LLAMA_SERVER` similarly overrides the saved `llama-server.exe` path.

### Compare models on synthetic prompts

With a model running, double-click `compare-models.cmd`. It sends three synthetic prompts (an ordinary question, a candid adult-relationships question and a source-grounding question) twice each: once bare to llama.cpp and once wrapped in LAI's instructions. It uses no project data and saves a report under `comparisons` in your data folder, with answers, a rough answered/declined label, seconds, tokens per second and GPU memory from `nvidia-smi`. Read the answers; the labels are only a first pass.

### Place private data on another drive

Before starting the app, set a **verified** existing local folder in the Command Prompt:

```cmd
set LAI_DATA_DIR=D:\JasonLocalAIData
py -3 -m local_ai
```

Choose your actual drive and folder. No folder in this repository contains personal data by default. If `LAI_DATA_DIR` is unset, Windows uses `%LOCALAPPDATA%\JasonLocalAI`. Avoid cloud-synced folders unless you deliberately want that separate synchronization.

## Run automated tests in the source folder

```cmd
py -3 -m unittest discover -s tests -v
```

The tests use a fake local model endpoint; **they do not benchmark the RTX 4070 or verify actual offline privacy on Windows**. Those require a separate, observed laptop run.

## Project behavior and limitations

- You enter the source and status of decisions directly. The model cannot modify the ledger using a chat message.
- The data model currently records entries by addition. It has no reviewed correction/acceptance workflow or provenance verification yet; do not treat a typed source as independently verified.
- Historical chats are retained per project. The last eight messages are supplied as context, and lengthy histories require later retrieval work.
- Pasted source text is provided for the model to reason about, but citation verification is not implemented. A citation in a generated answer is **not yet mechanically checked**.
- There is no document ingestion, LoRA training, agent command execution, automatic tools, speech, image, or video implementation in v0.1.
- The interface is for a single trusted local computer. Loopback binding does not provide user authentication against another local process.
- JSON export is a manual backup/export format, with no importer in v0.1. Keep the original SQLite database and your separate source files when moving computers.
- No desktop installer is provided. No permanent Windows system settings, firewall rules, automatic updates, or downloads are changed by this code.

## Privacy verification still required on Windows

1. After downloads, disconnect networking and restart both local processes.
2. Test fresh chat, project switching, new accepted/held records, and export.
3. Check that a stopped/missing model fails clearly without fallback.
4. With networking available, inspect attempted outbound connections for the app, model runtime, browser, and helper processes. Confirm none are unexpectedly transmitting conversations or documents.
5. Inspect antivirus exclusions, cloud sync locations, temporary files, logs, and backup practices as applicable.

Tests in this repository prove only their stated behavior. They cannot replace an observed Windows privacy audit.

## Development and handoffs

The private GitHub repository is intended to be the single authoritative code source. Claude Code is the main continuing programmer; Vibe can conduct selected independent code review and testing; ChatGPT reconciles decisions and milestones. See `docs/LAI PROMPTv1 - Claude Build.md` and `docs/LAI PROMPTv1 - Vibe Review.md`.

Preserve the unrelated Raspberry Pi stage-effects and desktop media-effects projects separately. The previously held Bionic/Bonsai and Terminal-RSI experiments stay held.

