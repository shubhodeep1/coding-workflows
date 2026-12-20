<!-- changelog: security -->
- **Agent web egress: `github.com` and its user-content companion hosts are now on the denylist.** Refs #11267 (issue #11268).

  - `.github/ai/web_egress_denylist.json` gains exact `hosts` entries: `github.com`, `www.github.com`, `api.github.com`, `codeload.github.com` and `raw.github.com`. Any GitHub user can write the pages these hosts serve (repository files, READMEs, issues, PR threads, wikis), so the daily allowlist review could otherwise put them on probation and let agents fetch attacker-written content.
  - The daily review now rejects these hosts with `reason=denylist`, `scripts/web_egress_config.py build` drops them from every tier, and `validate` fails with `denylisted_host` when the allowlist or probation file lists them.
  - They are exact entries, not suffixes, so the curated `docs.github.com` stays allowed.

What this means for consumer repos: agents can no longer fetch these GitHub hosts through the web broker after the next `@stable` sync; nothing else changes.
