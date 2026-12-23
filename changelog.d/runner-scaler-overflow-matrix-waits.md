<!-- changelog: fixed -->
- **The droplet overflow now notices final CI shards that wait for a GitHub-hosted runner.** The runner scaler ignored every matrix job when it measured the hosted queue, so the overflow turned off while whole test groups were still waiting.

On 2026-12-23 at 07:34 UTC it measured no wait and turned the overflow off while three final CI runs had shards waiting 10 to 45 minutes. A shard now counts from the last moment its matrix filled its own parallel limit; a shard held by that limit still does not count.

What this means for operators: the overflow stays on longer when hosted runners are busy, so more CI runs on droplets.
