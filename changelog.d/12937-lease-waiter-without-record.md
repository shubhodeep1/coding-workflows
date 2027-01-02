<!-- changelog: fixed -->
- **A pull request waiting in the merge queue of a new project branch no longer gets stuck.** The merge queue now also looks at branches that have a waiting pull request but no queue record yet.

The record for a branch is created when its first pull request gets a turn. A pull request that started waiting before that carried `ai:merge-lease-wait` while the queue only visited branches that already had a record, so nothing picked it up, even with every check green. This happened to #12937 on a new `orchestrator/project-<N>` branch. On its first visit to such a branch the queue now writes an empty, free record, and its first ready waiter gets the turn. A waiter whose final CI is still pending keeps waiting as before, and the idle fallback that grants a long-waiting pull request counts from that first visit.

What this means for operators: the first pull requests of a new orchestrator project merge without a manual push. There is no new setting. The first visit to a branch without a record costs one extra listing read and the write of that record; after that the branch is read like any other.
