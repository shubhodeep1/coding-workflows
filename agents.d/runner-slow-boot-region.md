<!-- agents: section="Workflow architecture" -->
- **Runner scaler: slow boots are replaced in the fallback region.** Slow boots come in batches when the main region's hosts are overloaded, so the replacement that starts after `RUNNER_SCALER_BOOT_SPARE_SECONDS` goes to the fallback region when there is one: once per slow main-region droplet, for a replacement of the same size created within `VANISHED_CREDIT_SECONDS` (600). It shares the credits of vanished droplets (`vanished_credits`, `_credit_slow_boot`), so the same refusal and retry rules apply. A slow droplet that registers first gives up its unused credit. The replacement of a slow fallback-region droplet goes to the main region.

<!-- agents: section="Stable log prefixes (contractual)" -->
- `RUNNER_SCALER` `outcome=region_fallback` and `outcome=region_fallback_refused` gain `reason=slow_boot`, no new prefix: the create replaces a main-region droplet that did not register within `RUNNER_SCALER_BOOT_SPARE_SECONDS`.
