<!-- agents: section="Stable log prefixes (contractual)" -->
- `CS_REPLY_SHAPE` (`scripts/cs_verdict.py classify|validate`, on stderr as `CS_REPLY_SHAPE stage=<classify|validate> outcome=<accepted|not_json> form=<bare|fence|last_fence|last_object|none> bytes=<n> fenced=<true|false> bridge_requests=<true|false> first_char=<none|brace|bracket|backtick|quote|letter|digit|other>`; `classify` logs one line per round, `validate` only on `not_json`; never carries reply, ticket or bridge text. Issue #11691)
LOG_PREFIX.name=CS_REPLY_SHAPE
