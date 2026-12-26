<!-- changelog: fixed -->
- **The wrapper-sync failure summary writes its reason code and artifact path again.** (issue #11658)

  - When the template fetch or the update step failed, the `Summary` step of `.github/workflows/update_workflows.yml` echoed `` \\` `` inside double quotes, so bash ran the failure reason code and the reason-file path as commands (`ERR_TEMPLATE_FETCH_FAILED\: command not found`) instead of writing them to the job summary. The four lines now use `` \` ``, like the other summary lines in the step.
  - Seen on fbc_shutdown run 50898393355; the droplet environment-gap alert raised for that `command not found` line was a false positive caused by this bug, which hit every runner whenever the fetch failed.
