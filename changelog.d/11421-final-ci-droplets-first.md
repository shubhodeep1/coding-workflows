<!-- changelog: changed -->
- **coding-workflows' final CI now starts on DigitalOcean droplets straight away.** It no longer waits for GitHub-hosted runners to be backed up for 15 minutes first.

`scripts/final_ci_overflow.sh` decides where each final CI run of a pull request in this repository goes. With `CI_OVERFLOW_MINUTES` unset it now picks droplets as soon as the runner scaler's `/ci-overflow` page gives a fresh reading. If the scaler does not answer, or its reading is more than 15 minutes old, the run goes to GitHub-hosted runners as before. Pull requests from forks and docs-only runs are not affected.

| The numbers that matter | Value |
| --- | --- |
| Default wait before droplets | 0 minutes (was 15) |
| Median final CI time on droplets | 54 minutes (3 runs) |
| Median final CI time on GitHub-hosted runners | 80 minutes (16 runs) |
| Cost per run on droplets | about $0.63 |

What this means for consumer repos: nothing changes, because only coding-workflows' own `ci.yml` uses this script.

### For contributors

The script still honours `CI_OVERFLOW_MINUTES` in its job environment: `1` to `9999` waits that long for hosted runners first, and `0` means droplets with no reading at all. Every workflow step that dispatches final CI also passes it the `CI_OVERFLOW_MINUTES` repository variable (#11616), so setting that variable to `15` brings back the old wait without a code change; left unset, the default above applies.
