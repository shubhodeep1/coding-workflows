<!-- changelog: fixed -->
- **The scheduled stable auto-release counts failed gate runs on the `stable` tip even when newer `gate_only` runs on `main` fill the shared run page** (Refs #10358, Refs #10324).

`scripts/auto_release_stable.sh` read one unfiltered page of the 30 newest `test-and-mark-stable.yml` runs and counted the tip's failed attempts from it. Once 30 newer promote-cycle `gate_only` runs on `main` pushed the tip's failures out of that page, the tick read 0 attempts, dispatched the gate again past the 3-attempt budget and reported `stable_release_stale`. Now:

- The tick makes one more read of the gate's runs, filtered to the `stable` branch and the tip SHA (newest 100), and uses it for the failed-attempt budget, the `last_gate_failed` reporter and the `stable_release_stale` reporter. The any-branch checks (in-flight guard, fixture cleanup) keep the shared page. The runner-queue back-off and the runner-wait bound also stay on it unchanged: they look only at `stable` runs on that page and skip their wait when none are on it.
- When that read fails, the tick fails closed: it logs `RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=stable_release_stale lookup=gate_runs` and `AUTO_RELEASE_SKIPPED reason=guard_unavailable lookup=gate_runs_on_tip sha=<tip>` and does not dispatch. The next 6-hour tick retries.

The attempt budget, the kill switches, the timeouts and every log prefix are unchanged.

What this means for consumer repos: nothing changes in consumer workflows.
