<!-- agents: section="Workflow architecture" -->
- **Stall recovery keeps CI runs.** `cancel_zombie_runs_for_issue` (`scripts/orchestrate_poll_process.sh`) never cancels a `ci.yml` run on an issue branch: its age includes the wait for runners. It logs `Keeping CI run <id> for issue #<n>`; a hung shard ends at its own `timeout-minutes`. Review-family runs were already excluded.
