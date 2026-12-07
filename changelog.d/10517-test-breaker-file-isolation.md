<!-- changelog: fixed -->
- **Tests no longer share the GitHub rate-limit breaker file.** The test session and the pre-push gate tests now point `GH_RATE_LIMIT_BREAKER_FILE` at a private file, so a breaker entry left by one test can no longer skip another test's GitHub reads (issue #10517). Production behaviour is unchanged.
