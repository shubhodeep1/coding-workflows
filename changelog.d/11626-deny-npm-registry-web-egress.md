<!-- changelog: security -->
- **Pipeline agents can no longer fetch `registry.npmjs.org` through the web broker.** The host is now on `.github/ai/web_egress_denylist.json`.

The daily web-egress review proposed `registry.npmjs.org` for probation (PR #11626) after two runs asked for it. Anyone with an npm account can publish content there, so an agent could read untrusted package text, and the review's gates (denylist, public suffix list, Tranco rank, domain age) cannot tell such a host apart from infrastructure. The denylist entry stops the review from proposing it again. Package installs are unaffected: they go through `scripts/dependency_registry_proxy.py`, which keeps its own allowed hosts.

What this means for operators: nothing to do. A web fetch to the npm registry from an agent is refused with `WEB_EGRESS outcome=dropped reason=denylist`.
