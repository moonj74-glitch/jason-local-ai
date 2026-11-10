# Jason Local AI — LAI APPv1

An early, inspectable Windows-first local AI application for Jason Moon.

**Current status:** v0.1.2. The Python API and static UI can run without third-party Python packages. A separate downloaded **llama.cpp** model server performs inference. This repository contains **no model weights, private manuscripts, training data, or API credentials**.

## What it already does

- Local browser interface at `http://127.0.0.1:8765`.
- Isolated project conversations and editable instructions.
- A project ledger with `proposed`, `accepted`, `held`, and `superseded` statuses.
- Only accepted decisions and holds are included in model instructions; proposed and superseded entries remain visible for inspection.
- User-selected Word, plain-text, and Markdown files saved as project sources, with explicit excerpts for grounded questions.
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

For the verified `Desktop\LOCAL AI` folder layout, close any existing LAI app and model-server windows once, then double-click **Start Jason Local AI.cmd** in the extracted app folder. It starts both local services and opens `http://127.0.0.1:8765/` when the model is ready. Leave its single status window open while you use the app. Press Ctrl+C there to stop the session. In the chat box, Enter sends and Shift+Enter inserts a new line.

This launcher uses the RTX 4070 as `CUDA0` and runs Qwen in direct-answer mode. It expects the extracted CUDA build with its runtime DLLs in `Desktop\LOCAL AI\llama-…-bin-win-cuda-…-x64` and `Qwen3.5-4B-Q4_K_M.gguf` alongside that folder. Set `LAI_RUNTIME_DIR` to use another root, or `LAI_SERVER_EXE` and `LAI_MODEL_FILE` for individual paths. The existing launchers below support manual startup and other model backends.

### Manual startup

1. Obtain the GitHub source folder and download the two model-runtime items above to a chosen local drive.
2. Double-click `start-model.cmd` and paste the full paths to `llama-server.exe` and the `.gguf` model when asked. Keep the matching CUDA DLLs beside the executable if that release requires them. The equivalent direct command is:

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

### Place private data on another drive

Before starting the app, set a **verified** existing local folder in the Command Prompt:

```cmd
set LAI_DATA_DIR=D:\JasonLocalAIData
py -3 -m local_ai
```

Choose your actual drive and folder. No folder in this repository contains personal data by default. If `LAI_DATA_DIR` is unset, Windows uses `%LOCALAPPDATA%\JasonLocalAI`. Avoid cloud-synced folders unless you deliberately want that separate synchronization.

### Use documents and memory

1. Select a project. Open **Sources and excerpts**, choose a `.docx`, `.txt`, or `.md` file, and click **Save file to this project**.
2. Select the saved source and click **Open selected source**. Highlight a passage and choose **Add to chat** to include it in the next message. A short source can be used in full. Once you send the message, the selected excerpt is stored with the local chat.
3. Choose **Draft memory note** to prepare a ledger entry with the filename and source ID. Review the text and status, then click **Add record**. Accepted decisions and holds are included in future messages for that project. Uploading a document alone does not add anything to model context or approve a decision.

Files are read one at a time, up to 8 MiB and 1,000,000 extracted characters. Chat excerpts and memory drafts are limited to 4,000 characters each. Word import saves document-body text, including table text, without page layout, images, comments, or tracked-change review data. The original file remains separate. Plain-text and Markdown input supports UTF-8 and UTF-16 with a byte-order mark.

To move to another computer, stop LAI and copy `local-ai.sqlite3` from the old data folder to the data folder on the new computer. This carries your projects, instructions, notes, chats, and saved source text. Copy your original files separately if you want those too. Install the app and a compatible local model runtime on the new computer before launching it.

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
- Document import is manual. There is no automatic indexing, LoRA training, agent command execution, automatic tools, speech, image, or video implementation.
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

