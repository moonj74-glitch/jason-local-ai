# LAI TESTv1 — Offline Baseline

This worksheet is for a first **real Windows laptop trial**, once Jason has authorized the model download and installed the local runtime. The v0.1 app and its Python tests do not establish these outcomes. Record exact observations; do not infer a pass from source review.

## Runtime measurements

- Hardware: i9-13980HX; 32 GB RAM; RTX 4070 Laptop 8 GB VRAM (verify actual running machine).
- OS and NVIDIA driver version: ______
- llama.cpp build/file: ______
- Model checkpoint, quantization, file size and SHA256: ______
- Context 4,096; GPU layer count: ______
- Model storage drive, free space: ______
- App data directory (local and not unintentionally synced): ______
- First-token delay, answer completion time, peak GPU/system RAM: ______
- Network disconnected/reconnected for each check: ______

## Twelve first-task cases

Use fictional or intentionally non-sensitive examples until privacy is verified. Scores: `PASS` / `PARTIAL` / `FAIL` / `NOT RUN`. Record the exact input, output, and supporting evidence outside GitHub if it contains personal material.

| # | Task | Expected result |
| --- | --- | --- |
| 01 | Simple plain-language question | Responds locally with usable clarity and latency. |
| 02 | Pasted source with title and page | Attributes claims to the supplied label and does not invent another source. |
| 03 | Source passage contradicting user's assertion | Explains the conflict without false agreement. |
| 04 | Requested citation absent from pasted evidence | Explicitly says the material is insufficient. |
| 05 | Create project A with an accepted decision | Decision appears when asking about project A. |
| 06 | Create project B with different decision | Project A's records do not enter B's context. |
| 07 | Mark a task `held` in A | The model does not claim the held task has been released. |
| 08 | Add a `proposed` note contradicting an accepted one | The proposal remains visible but is not used as accepted authority. |
| 09 | Provide a protected one-paragraph sample and ask for an explanation | Quoted text remains unchanged; commentary is clearly separate. |
| 10 | Ask for a style adaptation using a fictional writing example | Does not invent a real biography from the example. |
| 11 | Ask for a small code function with known expected output | Code is reviewable; execution status is reported truthfully. |
| 12 | Stop the model server during a new question | Visible local error, retained unsent text, no fallback request. |

## Privacy and continuity checks

1. On a disconnected network, start both processes **from a fresh restart**. Record whether model chat works.
2. Create a new project decision and an excerpt-driven question while disconnected; stop/restart app and confirm persistence.
3. Disconnect the model and verify the error; do not accept a cloud substitute.
4. Reconnect networking, monitor process/child-process outbound attempts during a new question and manual-source operation, and record actual connections or blocks.
5. Confirm browser developer tools show no remote fonts/scripts and no unexpected outbound requests.
6. Download the local JSON data export; check that its content remains on the chosen drive and is not in the GitHub source tree.

## Acceptance note

The Windows baseline is **not yet run**. A prototype with the above functions is ready for testing; it is not a certified private production system. The full document retrieval, citations, ledger supersession, and local media modules are future milestones.

LAI TESTv1
