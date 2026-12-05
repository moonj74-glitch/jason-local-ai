# LAI HANDOFFv3 - Project Handoff

Update to HANDOFFv2, written 2026-12-05 by Claude Code on Jason's laptop. HANDOFFv1 still describes the project, rules and layout; HANDOFFv2's real-model evidence (self-check 14/14, TESTv1 12/12) still stands. `AGENTS.md` wins over all of them.

## Where the code is

| Branch | Commit | State |
| --- | --- | --- |
| `claude/lai-0.1.7-vibe-fixes` | `97cf87c` | On GitHub. |
| `claude/lai-0.1.8-evidence-search` | `6c0ca9c` + this note | **Local only, not pushed.** |
| `main` | `b562e36` | Unchanged. Merging needs Jason's explicit approval. |

## What changed since HANDOFFv2

1. **Backup queue (082f911).** Restore is validate-first: the backup is copied and upgraded beside the live database, and the live data is only replaced once that copy is good. If replacing still fails, the safety copy taken just before is put back. Backups and restores run one at a time; no reply can start during a restore, and a restore cannot start during a reply. Backups are written under a `.part` name and renamed when complete. Tests: `tests/test_backup_queue.py` (7).
   - The master's own separately tested candidates and the Playtest Library's "Local AI Backup Queue Test" were **not found** on this computer (Game-QA-Local, iCloud, Dropbox, Desktop, Rebuilt Work Conversations) or in the GPT Work chat. This is an independent implementation against the same goals, not a copy of them. If those files turn up, compare them with `tests/test_backup_queue.py`.
2. **Local handoff packet (6c0ca9c, LAI PROMPTv18).** "Add to handoff" on passage search results, then "Prepare handoff packet": owner, question, accepted checkpoint, optional changes and acceptance check, Preview, Copy. Built in memory; no model call, nothing saved or sent. Tests: `tests/test_handoff.py` (11) and seven new checks in `tests/browser_check.py`.

## Evidence (TESTv11)

- Full suite: **163 tests pass** on Windows (`evaluation/LAI TESTv11 - Backup Queue and Handoff Test Output.txt`).
- Browser check: **20 of 20** in headless Chromium with a fake model, including Copy putting exactly the preview on the clipboard and a blocked clipboard leaving the packet selected for Ctrl+C.
- Not tested: the handoff dialog in Jason's own browser, and the restore failure paths with a real damaged disk (they are simulated).

## Not done, and why

- **Model endpoint security repair (LAI PROMPTv13).** Still open: the launcher starts llama-server with no `--api-key`, and the CORS finding from PROMPTv12 stands. PROMPTv16 holds it for Jason's exact approval, and PROMPTv18 says to keep that gate. It was not started.
- Disconnected-network checks (TESTv1 checks 1-2) and TESTv2 model comparison, as in HANDOFFv2.

## Next steps, in order

1. Jason decides on the PROMPTv13 security repair (approve it for this local checkout, or keep holding).
2. Jason decides whether to push 0.1.8 and whether to merge it into `main`.
3. Disconnected-network checks; TESTv2 once the candidate model is on the laptop.

Next file numbers: TESTv12, LAI PROMPTv19, HANDOFFv4.

LAI HANDOFFv3
