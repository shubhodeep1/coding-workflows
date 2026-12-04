<!-- changelog: fixed -->
- **The conflict resolver can no longer keep both sides' copies of the same function.** `scripts/check_resolver_diff.sh` now rejects a resolution that leaves two top-level definitions of one name in a touched Python or shell file, before the `[ai-merge-resolve]` commit. In PR #9442 both copies compiled, the later one silently replaced the earlier one, and the other side's tests failed for hours.

  - Python: `def`, `async def` and `class` directly in the module body. Shell: `name()` and `function name` at column 0. Nested functions, methods, shell heredoc bodies, and `@overload` / singledispatch `@<f>.register` functions are not counted; other registrars such as `@atexit.register` are.
  - A name already defined twice on either merge parent is ignored, so existing duplicates do not block. Each rejected file logs `RESOLVER_DUPLICATE_DEFINITION reason=duplicate_definition file=<path> names=<names>` plus an `::error::` line.
  - Switch: `RESOLVER_DUPLICATE_DEFINITION_CHECK_ENABLED` (default `true`). Set it to `false` to skip only this check.

What this means for consumer repos: after the next `@stable` sync, a resolver run that leaves a duplicate top-level definition fails before committing and names the file and the duplicated names. Set the repository variable to `false` to turn the check off. Refs #10422
