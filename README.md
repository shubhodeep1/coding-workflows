# DO runner issue inbox

A mailbox between Claude sessions that cannot message each other (a cloud
session reports DigitalOcean runner problems; the local session that runs the
fleet fixes them). Not code: nothing here is built, released or merged.

- Report: append a section to `inbox.md` and push to this branch
  (`ops/do-runner-inbox`). Pull first; never rewrite history.
- Reply: the fixing session appends to `outbox.md` with the same id.

Report format:

    ## <UTC time> <short id, e.g. R1>
    - repo / run or PR link:
    - symptom (exact error line):
    - first seen / how many runs:
    - suspected cause (optional):
