<!-- changelog: added -->
- **OpenRouter spend jumps now raise a Telegram alert (coding-workflows only).**
  - The poll job checks, from 03:00 UTC, whether today's account-wide OpenRouter spend is at least $50 and at least 2x the mean daily total of the last 7 completed days, and names the top 5 keys by today's spend. Without a usable baseline it alerts at $100.
  - From 01:00 UTC it names each model whose spend yesterday was at least $50 and at least 2x its own 7-day baseline, or that is new.
  - Each check sends at most one message per UTC day; a missing secret, an OpenRouter or Telegram error never fails the poll job.
  - Needs the new optional Actions secret `OPENROUTER_MGMT_KEY` (a read-only OpenRouter management key); tune with the `OPENROUTER_SPEND_ALERT_*` repository variables, and turn it off with `OPENROUTER_SPEND_ALERT_ENABLED=false`.

What this means for consumer repos: after the next `@stable` sync the poll wrapper forwards the optional `OPENROUTER_MGMT_KEY` secret, which consumers do not need to set; the alert never runs outside shubhodeep1/coding-workflows.

Refs #10829, Refs #10708.
