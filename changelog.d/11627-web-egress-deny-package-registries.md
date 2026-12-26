<!-- changelog: security -->
- **Agent web egress: the public npm and yarn package registries stay off the web broker.** Refs #11626 (issue #11627).

  - `.github/ai/web_egress_probation.json` drops the `registry.npmjs.org` entry the daily review added, and `.github/ai/web_egress_denylist.json` lists `registry.npmjs.org` and `registry.yarnpkg.com` as exact `hosts` entries.
  - Why: anyone with an account can upload to these registries, so the package metadata, READMEs and tarballs they serve are publisher-controlled text and code. The web broker's proxy variables reach every process in the agent container, so a probation entry let `curl`, `npm` or `python` fetch from the registry or upload to it, not only WebFetch.
  - The daily review now rejects both hosts with `reason=denylist`, so it cannot put them back on probation. They are exact entries, not suffixes, so the curated `docs.npmjs.com` and `www.npmjs.com` stay allowed.

What this means for consumer repos: agents can no longer reach these registries through the web broker after the next `@stable` sync. Dependency installs that go through the dependency-registry broker are unaffected.
