<!-- changelog: fixed -->
- The web egress review, OpenRouter spend and Claude pool daily usage report steps now pass `GH_TOKEN`, so a report that falls back past the alert relay is captured into `ai/alert-inbox` at level `REPORT`. The issue/PR audit report stays uncaptured on purpose, because its text can name private consumer repositories. Refs #11951, refs #11335.
