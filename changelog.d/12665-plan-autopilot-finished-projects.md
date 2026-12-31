<!-- changelog: fixed -->
- **A finished project whose tracking issue is still open no longer stops the plan autopilot.** An open tracking issue that carries `ai:validated`, has no open sub-issue, has no open pull request into its integration branch and has the pipeline's own "Final merge complete" comment now logs `PLAN_AUTOPILOT_PROJECT_WAIT ... verdict=finished reason=project_complete`. It no longer blocks and no longer counts toward the 3 open projects. Its plan is still never started a second time, and the status issue lists it under "Finished projects still open" so a person can close it. Any other case, or any failed read, blocks as before.

Refs #12665
