<!-- changelog: changed -->
- **The runner scaler now says why DigitalOcean refused a droplet.** On 29 December DigitalOcean refused 49 droplet creates with HTTP 422, and neither the log nor the alert had the reason. The `create_failed` log line now carries DigitalOcean's message as `detail`, and the `do_api_error` alert shows it.
