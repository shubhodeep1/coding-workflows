<!-- changelog: fixed -->
- **The unblock judge no longer opens operator steps or fix-ups for an item waiting on a heal release, and the wait resume no longer approves an item sent back to clarification.** Refs #10835 (issue #11007).

  - The unblock judge skips an issue whose newest trusted wait is a pending heal `already-fixed` release wait (`UNBLOCK_JUDGE item=<n> op=heal_release_wait outcome=skip reason=pending|events_unavailable phase=<p>`). Before, an `ai:needs-human` item on such a wait could get an `operator_step` verdict, and its fix-up ran implement again on the old wrapper pin.
  - The unblock scan holds the same items (`skipped["heal_release_wait"]`), so they are not re-dispatched every hour.
  - The judge's behaviour is unchanged when the wait label was removed on purpose, when the wait is older than `DEPENDENCY_WAIT_ESCALATE_DAYS` (default 7), and after a trusted `/approved`, `/answer` or `/reclarify`. When the wait label is missing, the judge makes one extra events read to tell a failed park from a deliberate removal.
  - The "Resume dependency waits" step retires an implement fix wait when the item is back in clarification: a trusted `/reclarify` after the park, or `ai:clarification` on the item. It removes `ai:waiting-on-dependency` and posts no `/approved` (`DEPENDENCY_WAIT_RESUME ... outcome=retired detail=reclarify|clarification`; `outcome=held` when the label removal fails).

What this means for consumer repos: nothing to configure; the change arrives with the next wrapper sync.
