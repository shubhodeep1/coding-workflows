<!-- changelog: added -->
- **The daily issue/PR audit now flags pull requests merged while `ai:acceptance-unmet` was set.** A new Tier 1 signal, `acceptance_unmet_at_merge`, in `scripts/issue_pr_audit.py` reads the labels at close, so relabelling after the merge neither adds nor hides it. The label stays advisory: no merge path changes, and `failure_label_at_close` keeps its meaning. Refs #12466
