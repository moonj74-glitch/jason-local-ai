# Jason Local AI — implementation instructions

## Authority and scope

- This is the dedicated source for the local AI project, `LAI`. Do not mix in the Raspberry Pi stage-effects project, the SOUND FORGE/DaVinci effects project, or game repositories.
- Preserve the first working foundation. Make focused changes and record the exact tests actually run. Claude Code leads continuing implementation; ChatGPT reviews important milestones; Vibe provides independent selected review and tests.
- The Bionic/Bonsai and Terminal-RSI large-model experiments are on hold until an explicitly authorized reassessment after a computer upgrade. Do not resume them automatically.
- Never place Jason's documents, memories, chats, model weights, adapter datasets, or credentials in GitHub. The code repository is private; private user data remains in a chosen local folder.

## Nonnegotiable properties

- Inference is local, with no paid API, cloud fallback, hidden upload, telemetry, or automatic model download.
- Restrict server and model endpoints to loopback. A failed local model connection must fail visibly.
- Local models cannot write files, execute commands, modify accepted decisions, release holds, or change permissions through generated text.
- Keep project-specific instructions and memory scoped to the selected project. Accepted decisions and holds are records outside the model; proposed notes do not become accepted facts.
- No automatic bulk document ingestion. Sources are read-only unless Jason authorizes a bounded edit.
- Make migration and model replacement easy: portable SQLite/JSON data and replaceable local model backend.
- No speculative claims that tests passed. Distinguish code review from running the app on Jason's Windows laptop.

## First-release scope

- Standard-library Python local server and static, dependency-free UI.
- Project-specific instructions and a typed decision/hold ledger.
- Local chat with manually supplied source excerpts.
- Local JSON export and separate local data directory.
- Tests for project isolation, network boundary, holds, persistence, and error behavior.

## Continuing work

1. Improve the existing implementation and test Windows execution after Jason has obtained the binaries.
2. Add provenance-preserving read-only document indexing, with project filtering before retrieval.
3. Add source-citation checks and a memory inspector, then tightly scoped tools.
4. Consider small LoRA experiments only after a baseline establishes a repeatable unmet need.


## Working with ChatGPT (added 2026-12-05)

- Paired ChatGPT conversation: the matching Local AI work conversation in Jason's ChatGPT project **Video Games** (for example "Local AI - Work"), overseen by **123 - Master Games & Software - Rebuild**. Claude Code does most of the programming; ChatGPT reviews and plans from what is pushed here.
- Both sides record what they changed, what comes next and what they need from the other in `GPT-CLAUDE-LOG.md`, newest entry first.
- Before editing, fetch and read the newest branches and `GPT-CLAUDE-LOG.md`. Keep work that ChatGPT or Vibe pushed; never overwrite or revert work you did not make.
- Push working branches to GitHub so ChatGPT can read them. Merging into `main` still needs Jason's explicit approval.
