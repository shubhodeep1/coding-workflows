<!-- changelog: fixed -->
- Runner scaler: when DigitalOcean has sold out of a droplet size in the main region, the droplet is created in a second region (`RUNNER_SCALER_FALLBACK_REGION` and `RUNNER_SCALER_FALLBACK_VPC_UUID`, off by default). The daily image rebake copies each new image there.
