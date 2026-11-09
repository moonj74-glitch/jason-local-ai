LAI PROMPTv1

Reviewer: Vibe.

Conduct an independent, bounded review and targeted tests of **Jason Local AI** from the current authoritative private GitHub repository, once its URL is supplied. The v0.1 foundation and the pending Claude changes are the scope. Read `AGENTS.md` and preserve all holds and independent project boundaries.

Check these independently:

1. Can the app or its model connector send a request to a non-loopback host, follow a redirect, or invoke a proxy? Look for concrete security failures and reproduce them when possible.
2. Are separate projects, accepted decisions, held decisions, proposals, and conversation histories isolated? Test both normal and adversarial inputs.
3. Does a missing model produce a visible error without cloud fallback? Does the UI keep unsent user text after failure?
4. Do pasted excerpts show as evidence rather than changing permissions or project authority?
5. Is the Windows setup documentation precise about required downloads, filenames, paths, DLLs, local ports, and disk requirements? Clearly identify anything unverified.
6. Review keyboard usability, text wrapping, small-screen layout, the project ledger interface, and local export.
7. Run tests only where you actually have execution access. Distinguish static review, browser interaction, automated tests, and real Windows GPU inference.

Report findings with severity, exact file/line or UI location, reproduction steps, observed results, and recommended bounded repair. Do not represent an unexecuted test as passed. Make no unrelated code changes and do not trigger continuous enhancement loops. Keep Jason's private material out of GitHub and out of any unapproved cloud handoff.

LAI PROMPTv1
This goes to Vibe.
