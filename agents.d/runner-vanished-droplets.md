<!-- agents: section="Workflow architecture" -->
- **Runner scaler: vanished droplets.** While short of capacity DigitalOcean accepts creates whose droplet then never shows up, or disappears, in its list. The scaler replaces one that has been missing for `UNLISTED_SECONDS` (60), measured from the first listing without it, because a long pass can make a droplet's recorded age too high. The replacement goes to the fallback region when there is one, once per vanished droplet and size; if that region refuses it, the main region is used. The vanished droplet keeps its cap slot until `create_lost`, so one that shows up late is still used.

<!-- agents: section="Stable log prefixes (contractual)" -->
- `RUNNER_SCALER` adds `outcome=droplet_vanished droplet=<name> repo=<r> size=<slug> region=<fallback, only when created there>`, and `outcome=region_fallback` gains `reason=vanished` when it replaces such a droplet.
