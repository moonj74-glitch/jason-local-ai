# LAI HANDOFFv4 - Project Handoff

Update to HANDOFFv3, written 2026-12-09 by Claude Code on Jason's laptop. HANDOFFv1 still describes the project and rules; `AGENTS.md` wins over all handoffs.

## Where the code is

| Branch | Commit | State |
| --- | --- | --- |
| `claude/lai-0.1.7-vibe-fixes` | `97cf87c` | On GitHub. |
| `claude/lai-0.1.8-evidence-search` | `63fc12d` + this note | **Local only, not pushed.** |
| `main` | `b562e36` | Unchanged. Merging needs Jason's explicit approval. |

## What changed since HANDOFFv3: the model key (LAI PROMPTv13)

Jason approved the held security repair for this local checkout on 2026-12-09. No source was transferred anywhere; the work was done in the existing checkout.

- **Finding repaired (PROMPTv12):** an unrelated web page on this computer could call llama.cpp on `127.0.0.1:8080` and read the reply.
- **Repair:** each launch makes a fresh random key held only in the app's memory. llama-server receives it through its own environment (`LLAMA_API_KEY`, read from b12211's `--help`), not the command line, a file or a lasting setting. The app sends it as a Bearer header. A model counts as ready only if it answers a keyless `/tokenize` with 401. Otherwise the start fails visibly and the process is stopped. That covers a runtime that ignores the key, or some other server holding the port.
- **Helpers:** the self-check, `tests\baseline_run.py` and `compare-models.cmd` now start their own protected model. Close Jason Local AI before running any of them, which the self-check already required. Model switching inside the app keeps the launch's key.
- **Older manual route still unprotected:** `start-model.cmd` plus `py -3 -m local_ai` still runs the model without a key. The README, `start-model.cmd` and the console now say so, and point to **Start Jason Local AI.cmd**.

## Evidence (TESTv12)

- **170 automated tests pass** (fake model servers that enforce the key the way llama.cpp does).
- **Real runtime, `tests\key_check.py`: 9 of 9.** A page on another origin, in headless Chromium with normal browser security, sent the PROMPTv12 request with and without a CORS preflight. Both got **401 Invalid API Key**, and llama.cpp's log shows no work started for them. The app's key got a real reply. The key was not in anything the app page could read (about 70,000 characters), the model log, or the command line. Port 8080 closed after stopping.
- **Real runtime, Windows self-check: 16 of 16**, including "Model refuses requests without the app's key".

## Limits to know

- The key sits in llama-server's process environment while it runs. Programs running as Jason on this PC could read it, but web pages cannot. Protecting against local programs was not in scope.
- Checked without a key: chat completions and `/tokenize` are refused. Which other llama.cpp routes stay open without a key (such as a status check) was not mapped. They do not generate text.
- The check used headless Chromium, not Jason's own browser.

## Next steps, in order

1. Jason decides whether to push 0.1.8 and whether to merge it into `main`.
2. Disconnected-network checks (TESTv1 checks 1-2).
3. TESTv2 once the candidate model is on the laptop (`baseline_run.py` and `compare-models.cmd` both start their own protected model).

Next file numbers: TESTv13, LAI PROMPTv19, HANDOFFv5.

LAI HANDOFFv4
