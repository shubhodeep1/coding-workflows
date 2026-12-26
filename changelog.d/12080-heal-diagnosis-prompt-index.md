<!-- changelog: fixed -->
- **Workflow failure heal can diagnose failures again.** Its prompt now carries a short index of `agents.md` instead of the whole file.

`scripts/workflow_failure_heal_intake.sh` pasted all of `agents.md` into the diagnosis prompt. The file passed 2.6 MB, so Claude refused the prompt with "Prompt is too long" and the heal issue was filed as `inconclusive` with no cause. The prompt now lists the section headings with line numbers, and the model opens the sections it needs in the checkout. If the index cannot be built, the prompt gets the first 100,000 bytes and a note that the file was cut.

| The numbers that matter | Value |
| --- | --- |
| Diagnosis prompt in run 51892280758 | 2,779,397 bytes |
| `agents.md` part before | 2,645,873 bytes |
| `agents.md` part now | about 6 KB |

What this means for operators: new `ai:workflow-heal` issues name a cause again when the logs show one. Issues #12072, #12080 and #12081 were filed without a diagnosis.
