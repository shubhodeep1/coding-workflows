<!-- changelog: fixed -->
- **The clarify workflow's inline prompt now states the no-work option sentence.** Refs #11930, #12153 (issue #12201).

  - `.github/workflows/clarify.yml` writes its own inline prompt and never sends `prompts/mode-clarify.txt`, so its `Clarification format requirements (MANDATORY):` list now tells the model that an option meaning "this issue needs no change" starts with exactly `Build nothing; close this issue as not planned.`, followed by a past-tense reason and no work word. A "build nothing" answer can then close the issue as not planned. Consumers get it with the next `@stable` release.
