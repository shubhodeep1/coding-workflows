#!/usr/bin/env bash
# Body of the `.github/workflows/ci.yml` static-checks step
# "Install actionlint", moved out of the workflow verbatim to keep ci.yml
# under its size budget (#11186). The step's env: pins ACTIONLINT_VERSION and
# ACTIONLINT_SHA256; ACTIONLINT_CACHE_DIR comes from the job env:.
# tests/test_ci_actionlint_install_retry.py and tests/test_ci_actionlint_cache.py
# pin the retry flags, the cache-hit branch and the sha256 check.
set -euo pipefail
# Dogfood gate: actionlint catches GitHub Actions schema errors that
# yamllint cannot (bad action refs, invalid contexts, unresolved
# `uses:` targets, etc.). Pinned to a specific upstream release
# with sha256 verification for supply-chain safety and reproducible
# CI (no `bash <(curl ...)` or moving-target `latest` refs).
: "${ACTIONLINT_CACHE_DIR:?}" "${ACTIONLINT_VERSION:?}" "${ACTIONLINT_SHA256:?}"
mkdir -p "${ACTIONLINT_CACHE_DIR}"
cd "${ACTIONLINT_CACHE_DIR}"
tarball="actionlint_${ACTIONLINT_VERSION}_linux_amd64.tar.gz"
if [ -s "${tarball}" ]; then
  echo "actionlint: ${tarball} restored from cache; verifying sha256"
else
  # Bounded retries cover transient 5xx and connection resets (CI run
  # 35615284953 failed on an HTTP 504 here). CI run 42465389350
  # (PR #9038) hit HTTP 504 again and used up the old 1s/2s/4s
  # exponential backoff in about 7 seconds, so curl now makes up to 5
  # retries (6 attempts in total) a fixed 15 seconds apart. When each
  # attempt fails fast, that rides out an outage of about 75 seconds.
  # `--retry-max-time 300` only caps the total time spent retrying, so
  # slow attempts (each bounded by `--max-time 120`) get fewer retries.
  # The sha256 check below still guards integrity. Runs 42465084748
  # and 42469096786 also failed on 504s after one curl run gave up, so
  # an outer loop runs curl up to 4 times with a 20-second pause
  # between runs to ride out a longer outage.
  actionlint_rc=1
  for actionlint_attempt in 1 2 3 4; do
    actionlint_rc=0
    curl -sSLf --retry 5 --retry-all-errors --retry-delay 15 --retry-max-time 300 \
      --connect-timeout 20 --max-time 120 -o "${tarball}" \
      "https://github.com/rhysd/actionlint/releases/download/v${ACTIONLINT_VERSION}/${tarball}" || actionlint_rc=$?
    if [ "${actionlint_rc}" -eq 0 ]; then
      break
    fi
    echo "actionlint download run ${actionlint_attempt}/4 failed (curl exit ${actionlint_rc})."
    if [ "${actionlint_attempt}" -lt 4 ]; then
      sleep 20
    fi
  done
  if [ "${actionlint_rc}" -ne 0 ]; then
    echo "::error::actionlint download failed after 4 curl runs (curl exit ${actionlint_rc})."
    exit "${actionlint_rc}"
  fi
fi
# Runs on a cache hit and on a miss: a corrupt or poisoned cache entry fails closed.
echo "${ACTIONLINT_SHA256}  ${tarball}" | sha256sum -c -
tar -xzf "${tarball}" actionlint
sudo mv actionlint /usr/local/bin/actionlint
# The tarball stays in ACTIONLINT_CACHE_DIR so the cache step's
# post-job save stores it.
actionlint -version
