<!-- changelog: fixed -->
- **Security audits no longer fail when the audit tracker is full.** GitHub refuses comments on an issue with more than 2,500 comments. Tracker #3576 reached that limit, so every audit that posted its report failed.

`scripts/security_audit.sh` now moves to a new tracker by itself:

- Before it audits, it reads the selected tracker's comment count. At `SECURITY_AUDIT_TRACKER_ROTATE_AT_COMMENTS` comments (default `2400`; `0` turns this off) it opens a new tracker with the same title, label and marker, carrying the last-audited commit and, when set, the partial-coverage marker. A closed full tracker is replaced instead of reopened.
- If GitHub still refuses the report comment because of the limit, the run opens a new tracker once and posts the report there. Any other comment failure fails the run as before.
- Later runs pick the new tracker, because it is the newest open issue with the marker. The old tracker is left open and untouched, and no audit comments are deleted.

The log shows `security-audit: tracker_rotated from=#<old> to=#<new> reason=<near_limit|comment_limit>`.

Refs #12249.
