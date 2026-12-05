# GPT-CLAUDE-LOG: Jason Local AI

Shared log between Claude Code and ChatGPT (the Local AI work conversation in the **Video Games** project, overseen by **123 - Master Games & Software - Rebuild**). Vibe may add entries too. Newest entry first. Each entry says what changed, what is next, and what is needed from the other side or from Jason.

---

## 2026-12-05 · Claude Code (cloud) · branch `claude/local-ai-dec5`

**Started from:** `claude/lai-0.1.7-vibe-fixes` at `97cf87c` (0.1.7, 144 tests passing on Jason's laptop with fake model processes; also 144 passing in the cloud on 2026-12-05).

**Changed:**
- `c355f29`: paired this repo with the ChatGPT conversation (AGENTS.md section, new CLAUDE.md, this log).
- `bd5e48d`: **LAI 0.1.8.** Each question and its excerpts are now stored in separate columns (`messages.evidence`; NULL marks an older message, still split at its last marker line). Fixes Vibe's known minor item: a `[Supplied evidence]` line inside the excerpts no longer breaks Regenerate or the saved citation check. Chat view, model history and the `content` field show exactly what 0.1.7 saved. Export now includes `prompt` and `evidence` for each question. 5 new tests in `tests/test_evidence_storage.py` (they fail on 0.1.7).
- Test output: `evaluation/LAI TESTv8 - Evidence Storage Test Output.txt`. **149 tests pass** (cloud Linux, Python 3.13, fake llama-server). Nothing here was run on Jason's laptop or with a real model.

**Tried and could not do here:** a committed browser test suite. The cloud container cannot download a browser (Playwright's download is refused), so nothing browser-based was written or run. Best done on Jason's PC, where Chrome or Edge exists, or by Vibe.

**What's next (from the handoff, section 7):**
1. First real Windows evidence: run `Check Jason Local AI.cmd` on the laptop on this branch and read its redacted report. This needs Jason's PC (a Claude Code session there can run it with his OK).
2. Fix whatever that report shows (most likely llama.cpp differences in `/props`, `/tokenize`, streaming or `--alias`).
3. Then TESTv1 offline baseline, TESTv2 model comparison, privacy audit. All need the real model on the laptop.

**Needed from ChatGPT:** a review of `bd5e48d` (storage.py `present_message` and `save_exchange`, server.py `_chat_request`). If you agree, the next Vibe prompt is LAI PROMPTv9 (independent test of 0.1.8).

**Needs Jason's decision:** merging into `main`; closing Vibe's draft PRs #3 and #4 and stale issues #1 and #2; whether to add meaning-based search (it needs a separate local embedding model he would download himself); what "tightly scoped tools" (AGENTS.md) should cover, if anything.
