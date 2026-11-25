# LAI HANDOFFv2 - Project Handoff

Update to `LAI HANDOFFv1 - Project Handoff.md`, written 2026-11-25 by Claude Code on Jason's laptop. HANDOFFv1 still describes the project, rules, code layout and team conventions; this note records what changed since and what comes next. `AGENTS.md` wins over both.

## Where the code is

| Branch | Commit | State |
| --- | --- | --- |
| `claude/lai-0.1.7-vibe-fixes` | `97cf87c` | On GitHub. 0.1.6 plus Vibe's PR #4 patch, a Windows-only test fix, linear-time reply formatting. |
| `claude/lai-0.1.8-evidence-search` | `4a7fe20` | **Local only, not pushed.** 0.1.7 plus the items below. |
| `main` | `b562e36` | Unchanged. Merging needs Jason's explicit approval. |

Local clone: `C:\Users\jason\Claude-Plugin-Test\jason-local-ai`, `core.autocrlf=false`. Vibe's draft PRs #3 and #4 are still open; both are contained in 0.1.7.

## What 0.1.8 adds

- Evidence is stored in its own `evidence` column (added in place by the schema upgrade), so an excerpt containing the `[Supplied evidence]` line no longer confuses Regenerate, the citation check or chat titles. Older messages fall back to the old split.
- Passage search is about ten times faster with identical results (1 MB source: under 1 s instead of 6.5-12.8 s).
- The model gets up to 300 s to start instead of 90 s, because a cold first start on the laptop took over 90 s.
- `tests\browser_check.py`: 13 checks in headless Chromium with a fake model (needs Playwright; not part of the unittest run).
- `tests\baseline_run.py`: the twelve TESTv1 tasks with the real model and fictional text.

## Evidence observed on Jason's laptop (not cloud)

- 145 automated tests pass (TESTv8). Timing tests can fail when the PC is busy; rerun before debugging.
- **Self-check with the real model: 14 of 14 pass** (TESTv9): llama.cpp b12211 CUDA, Qwen3.5-4B-Q4_K_M, RTX 4070, driver 596.36. `--alias`, `/props` (4,096 tokens), `/tokenize`, streaming, Stop and working-memory fitting all behave as designed. About 3.1 GB of GPU memory, 20-40 tokens per second.
- **TESTv1 twelve tasks: 12 of 12 PASS, in two runs** (TESTv10). No outbound connections were seen from the app or model processes, and the page requests nothing outside 127.0.0.1.
- All of this used a throwaway data folder; Jason's real data folder was never read.

## Not done, and why

- The **disconnected-network** parts of the privacy audit (TESTv1 checks 1-2). They need Jason to take the laptop offline; other work on the PC depends on the network.
- **TESTv2 model comparison.** Jason needs to obtain the candidate model file himself; nothing downloads models automatically. Then run `py -3 tests\baseline_run.py results.json <model file>` for each model, plus `compare-models.cmd`.
- Meaning-based search would need an extra local model; not started.
- Closing stale issues #1 and #2 and Vibe's PRs is Jason's call.

## Next steps, in order

1. Jason decides whether to push 0.1.8 and whether to merge it into `main`.
2. Jason runs the disconnected-network checks (TESTv1 checks 1-2) or approves a time to do it.
3. TESTv2 once the candidate model is on the laptop.

## Practical notes for the next session

- Tests: `py -3 -m unittest discover -s tests -v` (about 5-8 min here). One module: set `PYTHONPATH` to the repo and run from `tests`.
- Self-check without touching real data: set `LAI_DATA_DIR` to a scratch folder and `LAI_CHECK_NO_OPEN=1`, then `py -3 -m local_ai.selfcheck`. Port 8080 must be free.
- The Claude desktop browser pane cannot show LAI: the app accepts only `127.0.0.1` as its host (deliberately), and the pane refuses `127.0.0.1`. Use `tests\browser_check.py` with `PLAYWRIGHT_BROWSERS_PATH=C:\Users\jason\pw-browsers`.
- Windows PowerShell 5.1 garbles UTF-8 files read with `Get-Content -Raw`; use .NET file calls with UTF-8.
- Next file numbers: test output TESTv11, prompt LAI PROMPTv10, handoff HANDOFFv3.

LAI HANDOFFv2
