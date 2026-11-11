LAI PROMPTv4
This goes to Vibe.

Begin your reply with "Received by: [actual AI/service name]" and do the review and testing in the same response.

TARGET
Repository: https://github.com/moonj74-glitch/jason-local-ai
Branch: claude/lai-0.1.2-picker-integration. Review the exact commit named in Claude Code's return, not main. Read AGENTS.md first.
Commits: APPv3 0.1.2 unmodified (45490db), then the picker integration on top. The earlier picker branch, claude/lai-model-picker (41403ab), is evidence only.
Claude's test output: evaluation/LAI TESTv3 - Integration Test Output.txt (36 tests; cloud Linux, Python 3.13, fake llama-server).

TASK
Independently try to break the integrated one-click launcher and model picker. Reproduce each finding with a failing test before proposing any change. Return any warranted repair as a separate patch file. Do not edit the files Claude changed in place on the branch; put new tests in a new file, tests/test_vibe_followup.py.

FOCUS AREAS AND FILES
1. Startup and model-switch failures: local_ai/launcher.py (main, choose_model, offer_fallback, wait_for_model, stop). Check a model that exits, hangs, redirects /health, or vanishes between choice and launch; Ctrl+C during loading; LAI_MODEL_FILE set to a missing file; two launches at once; any path that leaves a llama-server process running or starts two.
2. Settings-write races: local_ai/models.py (ModelCatalog.save/update/select/revert/mark_working). The lock is per process. Test concurrent API requests and a manually started `py -3 -m local_ai` writing model-settings.json at the same time as the launcher. Check a corrupt or partly written settings file, and Windows os.replace PermissionError when another program holds the file open.
3. Source isolation: local_ai/server.py routes /api/project/<code>/source/<id>, /api/sources and /api/chat; local_ai/storage.py. Try cross-project source IDs, odd project codes in the path, and whether any model route can read or leak source text.
4. Preserved memory: confirm that selecting, reverting or failing a model never changes projects, instructions, ledger, chats or sources (storage.py, server.py), and that old blank exchanges stay saved but excluded from context (model.build_context).
5. Note, not caused by this integration: the new-project dialog's code pattern `[A-Za-z][A-Za-z0-9-]{1,19}` in local_ai/web/index.html is rejected by current Chromium (the `v` regex flag), so the browser skips that field check and only the server validates the code. Confirm it, and propose a fix only as a separate patch.

Existing helpers to reuse: tests/test_model_picker.py (write_gguf, FakeModel) and tests/test_launcher_integration.py (FakeLlama, FakeProcess, Client, DisposableDataTests).

LIMITS
Synthetic data only. Keep inference local and loopback-only. No model downloads, Windows GPU claims, web access, outside AI services or iPhone work. Do not merge to main. State your exact environment and which results are fake-backend versus real.

RETURN
Your complete test output, each finding with its reproducing test, and any repair as a separate patch. Keep your full output for reconciliation. Stop there.

LAI PROMPTv4
This goes to Vibe.
