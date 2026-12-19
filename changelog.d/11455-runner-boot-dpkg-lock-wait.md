<!-- changelog: fixed -->
- **DO runner droplets wait for the dpkg lock while installing the runner's dependencies.** Refs #11455. The runner's own `installdependencies.sh` runs plain `apt-get`, which fails at once while cloud-init or unattended-upgrades holds the dpkg lock; on 2026-12-18 two droplets failed their boot with `runner_install_failed` ("Could not get lock /var/lib/dpkg/lock-frontend") after all three retries. `tools/runner_scaler/bootstrap/runner-boot.sh` now writes `/etc/apt/apt.conf.d/90-runner-lock-timeout` (`DPkg::Lock::Timeout "300"`) first, so that script, and `apt-get` in jobs, wait for the lock instead.

What this means for consumer repos: nothing to change; fewer droplets fail to boot while the image is being rebuilt.
