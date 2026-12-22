<!-- changelog: changed -->
- **Workflow log selection now downloads logs for failures that actually ran first.** Both log selectors in `scripts/collect_workflow_logs.py` put failures that ran ahead of 0-second failures with no job (which have no log and return HTTP 404), keeping recency order within each group. Job-less failures still take any slots left over. Nothing to configure. Refs #11684.
