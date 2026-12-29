<!-- changelog: fixed -->
- **An unblock judge re-issue or close of a conflicted pull request now closes the pull request's own issue.** Refs #11932, #11312, #11941 (issue #11958).

  - GitHub starts no Issue-PR Status Sync run for a pull request with a merge conflict, so the original issue stayed open and stall recovery built it again next to the replacement.
  - For a trusted pull request on this repository's `ai/issue-<n>` branch, opened by the pipeline login, the judge now comments on issue `<n>` (`Superseded by #<new>`, or a no-replacement note for `close`) and closes it as not planned, after the replacement and the pull request close.
  - Tracking issues, issues already closed or with another open pull request, security findings whose marker was not carried, and unreadable facts are left alone; orchestrator-managed issues only get the comment. Log: `UNBLOCK_JUDGE item=<pr> op=source_issue_close issue=<n|none> outcome=closed|skip|failed reason=<token>`.

What this means for consumer repos: nothing to do.
