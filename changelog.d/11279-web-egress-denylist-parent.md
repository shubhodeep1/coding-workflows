<!-- changelog: fixed -->
- **Web egress: a parent of a denylist entry no longer enters probation.** Issue #11279 (reissue of #11267). The daily review refuses a host such as `afraid.org` (parent of the denylisted `freedns.afraid.org`) with the new reason `denylist_parent` before any lookup, its output revalidation refuses such a list (`invalid_output`), and `scripts/web_egress_config.py validate` fails with `reason=denylisted_host`. The web-broker config build is unchanged, and the tests no longer depend on the live probation file.

What this means for consumer repos: nothing to do.
