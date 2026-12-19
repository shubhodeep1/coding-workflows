<!-- changelog: added -->
- **Runner scaler: a job cancelled with its log unuploaded leaves its last output in the scaler log.** TFMS validation jobs on `do-runner` hung in "Run validation process" until the job timeout cancelled them after 3 hours. GitHub then had no log for them (`BlobNotFound`). When the runner exits and job log pages remain unuploaded in `_diag/pages`, `runner-boot.sh` now sends a second boot report, `job_log_unuploaded`. It carries the last 40 lines of the newest page, the kernel's OOM and hung-task lines, and the free memory and disk. The scaler logs it whole as `outcome=job_log_tail`.

What this means for consumer repos: nothing to change. A job that hangs on a droplet can now be diagnosed from the runner scaler's log.
