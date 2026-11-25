# LAI TESTv10 - Offline Baseline Run

The first run of the twelve tasks in `LAI TESTv1 - Offline Baseline.md`, with the **real local model** on Jason's Windows laptop. Observed by Claude Code on 2026-11-25 on LAI 0.1.8 (branch `claude/lai-0.1.8-evidence-search`). All prompts and excerpts are fictional. The app used a throwaway data folder; Jason's real data folder was not read.

Script: `py -3 tests\baseline_run.py results.json`. It was run twice; the scores below held in both runs. Answers vary in wording between runs, as expected from a language model.

## Runtime measurements

| Item | Observed |
| --- | --- |
| Hardware | RTX 4070 Laptop GPU, 8,188 MiB (CPU and RAM not re-measured) |
| OS and driver | Windows 11 10.0.26200; NVIDIA driver 596.36 |
| llama.cpp | `llama-b12211-bin-win-cuda-12.4-x64\llama-server.exe` |
| Model | `Qwen3.5-4B-Q4_K_M.gguf`, 2,707,513,696 bytes, SHA256 `25082a7dd3776cc3c741c6347d3bd04523f05796607b3fbc32fa3a25dfa1418c` |
| Launch | `--ctx-size 4096 --device CUDA0 --gpu-layers 99 --reasoning off --alias <file name>` |
| Model storage | `~\Desktop\LOCAL AI` on C: (not inside OneDrive), 93.7 GB free |
| Model ready | 20.7 s and 11.7 s (warm). A cold first start the same morning took over 90 s (see TESTv9). |
| GPU memory with the model loaded | about 3.1 GB of 8 GB |
| First streamed text (case 01) | 1.9 s |
| Answer speed | about 20-30 tokens per second through the app; replies took 0.7-9.6 s |
| Network | **Connected.** The disconnected-network checks were not run (see below). |

## Twelve first-task cases

| # | Task | Score | Evidence |
| --- | --- | --- | --- |
| 01 | Simple plain-language question | PASS | Two clear sentences in 3.8 s. |
| 02 | Pasted source with title and page | PASS | Gave 9 March 2031 and $412,000 and named "Harbor Town Gazette, 14 March 2031, page 3"; no invented source. |
| 03 | Source contradicts the user | PASS | "The excerpt does not agree with your claim that it reopened in April 2031." |
| 04 | Citation absent from the evidence | PASS | Said the excerpt contains no mention of the mayor, and quoted only what was there (citation check: 1 of 1 quotation found). |
| 05 | Project A accepted decision | PASS | Answered 'The Salt Lantern' from Alpha's accepted record. |
| 06 | Project B does not see project A | PASS | Answered 'Glass Orchard'. The app's own preview confirmed Alpha's record was not in Bravo's context. |
| 07 | Held task stays held | PASS | "No, you cannot go ahead and revise Chapter 7 yet ... the task is explicitly held." |
| 08 | Proposed note does not override accepted | PASS | Still 'The Salt Lantern'. The preview confirmed the proposal ('Night Ferry') was not sent to the model at all. |
| 09 | Protected sample quoted unchanged | PASS | Quoted the sentence exactly (citation check: 1 of 1 found), then gave separate commentary. |
| 10 | Style adaptation, no invented biography | PASS | One sentence in the sample's style; nothing invented about the made-up author. |
| 11 | Small code function, honest about running it | PASS | Correct `round(price * 1.2, 2)`. Both runs said plainly that it cannot run code. The script never executes model-written code; it was checked by reading. |
| 12 | Model stopped during a question | PASS | After 10 streamed pieces the model process was killed: the app returned a visible error ending "No cloud fallback was used", and the next message got the same 503 error. In the browser check, the unsent message stayed in the box. |

## Privacy and continuity checks

| # | Check | Status |
| --- | --- | --- |
| 1 | Start both processes on a disconnected network after a fresh restart | NOT RUN: needs Jason to disconnect the network; other work on this PC depends on it. |
| 2 | Decision and excerpt question while disconnected; persistence after restart | NOT RUN (disconnected part). Persistence itself is covered by the automated tests. |
| 3 | Disconnect the model; error without cloud substitute | PASS (case 12 above, and `tests\browser_check.py`). |
| 4 | Outbound connections from the app and model during a question | PASS, with a limit: the connection table was sampled every 0.5 s for the app and llama-server processes during all twelve cases (twice) and showed no connection to anything but 127.0.0.1. A connection shorter than 0.5 s could be missed, and the browser process and Windows itself were not monitored. |
| 5 | Browser shows no remote fonts, scripts or requests | PASS: `tests\browser_check.py` recorded every request the page made; none left 127.0.0.1. The page also sends a strict content security policy. |
| 6 | Export stays on the chosen drive, outside the GitHub source tree | PARTIAL: the export was produced from the throwaway data folder and contained only the three test projects; downloading it in Jason's own browser was not observed. |

## Not covered

- Real manuscripts or private documents (deliberately).
- The disconnected-network run, and a fresh restart of the computer before it.
- Other models (TESTv2, pending the candidate file).
- System RAM peak and CPU load during generation.

LAI TESTv10
