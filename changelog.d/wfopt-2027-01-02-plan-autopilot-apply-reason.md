<!-- changelog: changed -->
- **An unexpected exception in the plan autopilot apply step now logs a structured reason.** `scripts/plan_autopilot.py apply` prints `PLAN_AUTOPILOT outcome=error reason=unexpected_<class> stage=apply` before it re-raises the exception, so the workflow log collector can see why the step failed. The reason is the exception's class name only, lower-cased, with every character outside `[a-z_]` replaced by `_` and cut to 40 characters. The traceback and exit code are unchanged, and `ApplyError` and `ReadError` keep their existing handling.

Refs #12927
