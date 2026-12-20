<!-- changelog: fixed -->
- **The review-blocked judge no longer reports "judge LLM failed" for a valid verdict that follows a line of prose.**

When a judge wrote a short prose line before its JSON verdict, and a string in the verdict quoted an unbalanced brace (for example a shell variable fragment from a workflow step), the parser could not find the object and the run stopped with `json_parse_failed`. That sent a CRITICAL "PR review blocked — autofix exhausted, judge LLM failed" alert and labelled the PR `ai:needs-human` although the judge had answered. coding-workflows PR #11091 hit this in run 49547397025. The parsers in `scripts/review_rb_judge.sh` and `scripts/orchestrate_poll_process.sh` (review-blocked judge and the status judge read by `extract_judge_json_with_status`) now fall back to decoding from each opening brace with the JSON parser itself, and still accept only an object with the field the caller needs (`action` or `status`).

What this means for operators: fewer false needs-human stops after an exhausted autofix loop; output that holds no complete verdict is still rejected as before.
