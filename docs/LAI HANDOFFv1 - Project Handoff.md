# LAI HANDOFFv1 - Project Handoff

Handoff for continuing **Jason Local AI (LAI)** in a new Claude Code conversation on Jason's own computer, moving from the cloud session where versions 0.1.3 to 0.1.6 were built.

Written 2026-11-21 by Claude Code (cloud). Every commit, test count and status below was checked against GitHub on that date. Anything marked **not verified** has not been observed.

**Read first:** `AGENTS.md` in the repository root. It holds the project's binding rules and wins over this document if the two ever differ.

---

## 1. What LAI is

Jason Local AI is a private AI workspace that runs entirely on Jason's Windows laptop. Jason Moon is an author; LAI is meant to help with his book projects and other writing without anything leaving his computer.

- A small **standard-library Python** web server (no `pip install`), with a static, dependency-free browser interface at `http://127.0.0.1:8765`.
- A separately downloaded **llama.cpp** `llama-server.exe` runs a local GGUF model on the GPU at `127.0.0.1:8080`.
- **Projects** are isolated workspaces. Each has its own instructions, a **decision ledger** of records marked proposed, accepted, held or superseded, chats, and saved source documents.
- Only **accepted** and **held** records, plus the project instructions, are sent to the model. The model can never change records, files or settings.

Jason is not a programmer. Everything he runs should be a **double-click `.cmd` file**, and anything he must do should be stated as one plain action.

## 2. Nonnegotiable rules

These are summarized from `AGENTS.md`, which is authoritative.

- **Local only.** No paid API, no cloud fallback, no hidden upload, no telemetry, no automatic model download. Server and model endpoints are loopback only (`127.0.0.1`). A failed model connection must fail visibly.
- **No private data in GitHub.** That covers Jason's documents, chats, memories, model weights, datasets and credentials. The repository is private; data lives in a local data folder.
- **Project isolation.** Instructions, memory and sources stay inside their project. Proposed notes never become accepted facts on their own.
- **No automatic bulk document ingestion.** Sources are read-only.
- **Easy migration and model replacement:** portable SQLite and JSON data, and a replaceable model backend.
- **No speculative claims that tests passed.** Always separate automated or cloud tests from observed runs on Jason's Windows laptop.
- **Held work stays held:**
  - The Bionic/Bonsai and Terminal-RSI large-model experiments, until an explicitly authorized reassessment after a computer upgrade.
  - The handoff-packet pilot, web access, outside AI services and iPhone access are kept **separate** from this work.
  - Other repositories are separate projects and must not be mixed in: the Raspberry Pi stage-effects project, the SOUND FORGE/DaVinci effects project, and Jason's games.
- **Main is gated.** Merging to `main`, or any public deployment, needs Jason's explicit approval.

**Working on Jason's own computer adds one rule.** Do not open, read or copy his real data folder (`%LOCALAPPDATA%\JasonLocalAI`: the database, backups or documents), and do not read his manuscripts. Test with synthetic data. The self-check (section 7) is designed so you never need to look at his data.

## 3. Where everything is

### GitHub
Repository: https://github.com/moonj74-glitch/jason-local-ai (private; Jason's account `moonj74-glitch`).

| Branch | Commit | What it is |
|---|---|---|
| `main` | `b562e36` | LAI APPv1 (0.1.0) foundation. **Nothing since has been merged.** |
| `claude/lai-model-picker` | `41403ab` | First model-picker draft on 0.1.0 (evidence only, superseded) |
| `claude/lai-0.1.2-picker-integration` | `7858391` | APPv3 0.1.2 source, unmodified (`45490db`), plus the picker integrated (0.1.3) |
| `vibe/lai-promptv5-followup` | `2c10b1b` | Vibe's review of 0.1.3: tests plus a fix patch (draft PR #3) |
| `claude/lai-0.1.4-reliability` | `c85664f` | 0.1.4. Includes Vibe's PR #3 work and its patch applied (`d5ee52d`) |
| `claude/lai-0.1.5-streaming-switching` | `44a2ed1` | 0.1.5 |
| `claude/lai-0.1.6-workspace` | `00458cb`, plus this handoff document as a later docs-only commit | **0.1.6: the current candidate** |
| `vibe/lai-promptv7-workspace` | `9093d9b` | Vibe's review of 0.1.6: 23 tests plus an **unapplied** fix patch (draft PR #4) |

Each version branch is built on the one before it, in a straight line: `b562e36` → `45490db` → `7858391` → `2c10b1b` → `d5ee52d` → `c85664f` → `44a2ed1` → `00458cb`.

**Pull requests and issues**
- **PR #3** (draft): Vibe's 0.1.3 follow-up. It is **already contained** in 0.1.4 and later and can be closed when Jason agrees.
- **PR #4** (draft): Vibe's 0.1.6 review. See section 6; this is the next code step.
- **Issues #1 and #2:** the original APPv1 build and review milestones. They are open, have no comments, and are stale.

### Jason's laptop (reported by Jason and the APPv3 materials; not observed by Claude)
- **Hardware:** Windows, NVIDIA **RTX 4070 Laptop GPU, 8 GB VRAM**, 32 GB system RAM.
- **Runtime folder:** `Desktop\LOCAL AI`. It holds one extracted CUDA build at `llama-…-bin-win-cuda-…-x64\llama-server.exe` with its DLLs, and the model `Qwen3.5-4B-Q4_K_M.gguf` beside it. Qwen 3.5 4B, Q4_K_M quantization, is the current and only verified model.
- **Data folder:** `%LOCALAPPDATA%\JasonLocalAI`, or wherever `LAI_DATA_DIR` points. It contains:
  - `local-ai.sqlite3`: projects, ledger, chats and sources
  - `model-settings.json`: the model choice
  - `backups\`
  - `comparisons\`: model-comparison reports
- **APPv3:** Jason's extracted APPv3 (0.1.2) folder exists somewhere on the laptop. The 0.1.6 code is meant to be downloaded into a **new** folder beside it.

## 4. Version history

| Version | Commit | Main additions |
|---|---|---|
| 0.1.0 APPv1 | `b562e36` | Server, UI, projects, ledger, manual excerpts, JSON export (ChatGPT/Codex) |
| 0.1.2 APPv3 | `45490db` | One double-click launcher (`Start Jason Local AI.cmd`) that starts the model and the app; Word, txt and md source import; Enter to send; empty-reply protection (ChatGPT/Codex; supplied as a ZIP in LAI PROMPTv4) |
| 0.1.3 | `7858391` | **Model picker:** chooses an installed GGUF, checks file headers, offers fallback to the last working model, and passes `--alias` so the exact running model name is shown. Also a comparison harness (`compare-models.cmd`). |
| (Vibe) | `2c10b1b`, `d5ee52d` | Browser regex fix, cross-process settings lock, OSError returned as a JSON error |
| 0.1.4 | `c85664f` | **Working-memory budgeting** using llama.cpp `/props` and `/tokenize`, dropping the oldest whole exchanges and never overflowing; replies up to 1,024 tokens; cut-off replies flagged; real model errors passed through; optional 8,192 or 16,384 context; **`Check Jason Local AI.cmd` self-check** |
| 0.1.5 | `44a2ed1` | **Streamed replies with a Stop button** (partial text kept); **model switching inside the app** via `ModelRunner`, with one model at a time and automatic fallback to the previous model |
| 0.1.6 | `00458cb` | Separate **chats** per project with New chat; **Regenerate** (the old reply is hidden, not deleted); **formatted replies** built from DOM nodes only, with **Copy**; **memory-record changes with history**; **passage search** within a project (BM25, accent folding, light word-ending matching); **citation check**; **preview of what will be sent** and a memory-only "what the model was told" view; **backup and restore** |

The full plain-language feature description is in `README.md`.

## 5. How the code is organized

| File | Role |
|---|---|
| `local_ai/server.py` | HTTP API and static UI; token and Origin checks on every write; streaming (`/api/chat/stream`, NDJSON lines); stop; chats; regenerate; preview; backups |
| `local_ai/model.py` | Loopback-only llama.cpp client: no proxy, redirects refused, context fitting (`fit_context`), `/props`, `/tokenize`, streaming (`StreamControl`), `build_context()` (the system prompt) |
| `local_ai/storage.py` | SQLite store with schema upgrade (`setup()`, `_upgrade()`); projects, ledger and `ledger_changes`, conversations, messages (`conversation_id`, `hidden`), sources and `source_passages`, search, backup and restore |
| `local_ai/launcher.py` | One-click start: finds `llama-server.exe`, chooses the model, `ModelRunner` owns the process, waits for `/health`, opens the browser, stops the model on exit |
| `local_ai/models.py` | Model catalog: GGUF header check, `model-settings.json` (locks, retries), working history, context size choice |
| `local_ai/documents.py` | Reads .docx, .txt and .md (APPv3; unchanged since) |
| `local_ai/search.py` | Passage chunking and BM25 ranking |
| `local_ai/citations.py` | Checks quotes and saved-source numbers against the supplied excerpts |
| `local_ai/selfcheck.py` | Windows self-check that writes a redacted report |
| `local_ai/compare.py` | Synthetic model comparison: each prompt sent bare and with LAI's instructions |
| `local_ai/web/` | `index.html`, `app.js`, `style.css`. No external assets; strict CSP. |

**Launch flags (unchanged from APPv3 except `--alias` and the optional context size):**
```
--model <file> --alias <file name> --host 127.0.0.1 --port 8080 --ctx-size 4096 --device CUDA0 --gpu-layers 99 --reasoning off
```

**Environment overrides:**
- `LAI_SERVER_EXE`: the exact `llama-server.exe`
- `LAI_MODEL_FILE`: pins one model and turns off in-app switching
- `LAI_RUNTIME_DIR`: default `Desktop\LOCAL AI`
- `LAI_DATA_DIR`
- `LAI_PORT`
- `LAI_MODEL_URL`

## 6. Where we are

### Verified
- **Automated tests:** 121 tests pass on `00458cb` (cloud Linux, Python 3.13, fake llama-server). Output: `evaluation/LAI TESTv6 - Workspace Test Output.txt`.
- **Browser checks:** 70 of 70 checks in headless Chromium, using the real app and real `ModelRunner` with a fake model. These were ad-hoc Playwright scripts in the cloud scratch folder and are **not in the repository**; recreating them is optional.
- **Vibe's 0.1.6 review (PR #4)** found four real problems, each with a failing test:
  1. A held or accepted record can be released or demoted **without a reference**. This conflicts with AGENTS.md's "a held task stays held".
  2. Two simultaneous Regenerates can leave two visible replies, because the check and the replace are not atomic.
  3. A message the person types that contains the line `[Supplied evidence]` is split wrongly by Regenerate and the citation check.
  4. Very deep nesting in a model reply (thousands of `>` or list levels) crashes reply rendering with a JavaScript stack overflow.

  Claude reran Vibe's branch on 2026-11-21: **144 tests, 6 failing without Vibe's patch; all 144 passing with `patches/lai-promptv7-vibe-workspace-fix.patch` applied.** The patch is **not yet applied** to any Claude branch.

### Not verified
**Nothing has run on Jason's laptop.** Specifically:
- the double-click launchers on Windows;
- real llama.cpp behavior: `--alias`, `/props` context size, `/tokenize`, the streaming format, refusing over-long prompts, stopping when the connection closes, `--reasoning off` with models other than Qwen;
- GPU memory and speed;
- a real Chromium or Edge browser on Windows;
- Windows file locking on backups;
- `evaluation/LAI TESTv1 - Offline Baseline.md` (never run);
- `evaluation/LAI TESTv2 - Model Comparison.md` (pending; candidate model not obtained);
- the disconnected privacy audit in README.

### Model comparison
Qwen 3.5 4B is the working default and must stay available. One candidate was named for testing: `Ministral-3-8B-Instruct-2512-Q4_K_M.gguf`, about 5.2 GB, listed as Apache 2.0, from `mistralai/Ministral-3-8B-Instruct-2512-GGUF`. **Its filename, exact size, license, behavior and GPU fit are all unverified.** Hugging Face was blocked from the cloud container. It is a candidate to test, not a recommendation. Jason's original goal was fewer unnecessary refusals on ordinary questions about sex and adult relationships, compared using the synthetic harness.

### Known minor items (from Vibe, not fixed)
- If the **evidence box** itself contains the marker line, the split can still go wrong. The proper fix is to store the prompt and the evidence in separate columns.
- Rendering about 75,000 characters of `[a](b)` links takes about 650 ms. Acceptable, but noted.

## 7. Next steps, in order

1. **Apply Vibe's PR #4 fix.**
   - Make a new branch from `claude/lai-0.1.6-workspace`, for example `claude/lai-0.1.7-vibe-fixes`.
   - Bring in Vibe's commit `9093d9b`, which adds `tests/test_vibe_workspace.py` and the patch file.
   - Apply `patches/lai-promptv7-vibe-workspace-fix.patch` unchanged, run the tests (expect 144 passing), and commit as 0.1.7.
   - The reference rule for releasing holds is a policy choice that Vibe recommended and that matches AGENTS.md. Tell Jason it is being applied.
   - Leave both Vibe PRs as drafts; closing them is Jason's call.
2. **First real Windows evidence.** Jason should:
   - copy `local-ai.sqlite3` from his data folder somewhere safe;
   - put the newest branch into a new folder;
   - close LAI;
   - double-click **`Check Jason Local AI.cmd`**;
   - share the report it saves in `reports\`.

   The report contains no chat or document text. On his computer, the new conversation can run the self-check itself, with his permission, instead of asking him to.
3. **Fix whatever the report shows.** The most likely problems are llama.cpp version differences in `/props`, `/tokenize`, streaming or `--alias`.
4. **Ask Jason** whether to merge the verified version into `main`. Only with his explicit approval.
5. **Then:**
   - the offline baseline (TESTv1);
   - the model comparison (TESTv2), with Jason obtaining the candidate file himself after verifying it on its page;
   - the privacy audit.
6. **Later, if wanted:**
   - store prompt and evidence separately;
   - commit a browser test suite;
   - meaning-based search;
   - close stale issues #1 and #2.

## 8. How the team works, and conventions

- **Roles:**
  - **Claude Code** leads implementation.
  - **ChatGPT** reconciles decisions and reviews important milestones.
  - **Vibe** does independent review and testing, adds a new test file, and returns fixes as a **separate patch**, never editing Claude's files in place.
  - Keep simultaneous edits out of the same files.
- **Prompt labels:**
  - Prompts carry a short identifier `LAI PROMPTvN`.
  - Two plain-text lines go above and below each copy box: the identifier, then `This goes to [actual destination].`
  - The same two lines are repeated as the final two lines **inside** the box, with the destination line last.
  - Receiving AIs begin with `Received by: [actual AI/service name]`.
  - The last label used was **LAI PROMPTv8** (Vibe's return to Jason), so the next prompt is **LAI PROMPTv9**.
  - Unchanged resends keep their number.
- **File names:**
  - Test outputs: `evaluation/LAI TESTvN - Short Title.txt`. TESTv6 is the latest.
  - Prompts: `docs/LAI PROMPTvN - Title.md`.
  - No underscores, and no words like FINAL, LOCKED or DRAFT.
  - Branches: `claude/lai-<version>-<topic>`.
- **Commits:** use the attribution lines your own Claude Code session specifies. Keep model identifiers out of code, documents and pull request text.
- **Every checkpoint report** gives:
  - the exact branch and commit;
  - which results are automated or cloud, and which were observed on Windows;
  - full test output saved in `evaluation/`;
  - **one** next action for Jason.
  Keep each reply short; Jason does not want lengthy plans or repeated apologies.
- **How to talk to Jason:** plain, conversational, practical language. He prefers double-click tools over typed commands.

## 9. Running things

- **Tests:** in the source folder run `py -3 -m unittest discover -s tests -v` (Windows) or `python -m unittest discover -s tests -v`. Tests use temporary folders and fake loopback servers; they never touch real data or a GPU.
- **Jason's double-click files:**
  - `Start Jason Local AI.cmd`: model and app
  - `Check Jason Local AI.cmd`: self-check
  - `compare-models.cmd`: synthetic comparison
  - `start-model.cmd` and `start-local-ai.cmd`: the older manual route
- **GitHub from the cloud:** the connection sometimes returned "credential service temporarily unavailable (503)". Retrying after a few seconds worked.

## 10. First steps for the new conversation

1. Clone or open the repository, then check out `claude/lai-0.1.6-workspace`. Fetch to see whether anything newer exists, and **preserve any newer work** found.
2. Read `AGENTS.md`, then this document, then `README.md`.
3. Confirm with Jason which folder on his computer to use, without reading his data folder, and start at step 1 of section 7.
