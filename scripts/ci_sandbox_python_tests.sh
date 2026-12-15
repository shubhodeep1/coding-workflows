#!/usr/bin/env bash
# Body of the `.github/workflows/ci.yml` tests-sandbox-python step
# "Sandbox-image Python tests", moved out of the workflow verbatim to keep
# ci.yml under its size budget (#11186). The step's env: passes
# CI_SANDBOX_PYTHON_FAMILY, CODEX_VERSION and OPENCODE_VERSION;
# tests/test_sandbox_python_coverage.py pins this body.
#
# Resolve the family's image as its call sites do (sandbox_image.sh:
# GHCR pull by input hash, local build fallback), derive a throwaway
# image with Debian's python3-pytest (no pip), and run the covering
# tests tests/test_sandbox_python_coverage.py registers for the family.
# The test container gets no network, no credential, no capability and
# no root: uid 65534, read-only root and checkout (/src), tmpfs /tmp.
#
# Each phase (image resolution, derived python3-pytest build, pytest
# run) is timed and bounded on its own (#9560: the review leg ran past
# the job's 20-minute timeout in run 43771105041 and was cancelled with
# no message). Budget: 300 + 180 + 480 = 960 s, plus 3 x 10 s kill-after,
# plus about 2 minutes for checkout, setup-python, pip install and the
# coverage guard: about 18 minutes, under timeout-minutes: 20. The step
# env: deliberately maps no repository variable for these limits, so in
# CI they change only by editing the defaults below (keeping the sum
# under the job budget); the env names exist for local runs of this
# body (1-9999 s; anything else falls back to the default).
set -euo pipefail

image_limit="${CI_SANDBOX_PYTHON_IMAGE_TIMEOUT_SECS:-300}"
[[ "${image_limit}" =~ ^[1-9][0-9]{0,3}$ ]] || image_limit=300
derive_limit="${CI_SANDBOX_PYTHON_DERIVE_TIMEOUT_SECS:-180}"
[[ "${derive_limit}" =~ ^[1-9][0-9]{0,3}$ ]] || derive_limit=180
pytest_limit="${CI_SANDBOX_PYTHON_PYTEST_TIMEOUT_SECS:-480}"
[[ "${pytest_limit}" =~ ^[1-9][0-9]{0,3}$ ]] || pytest_limit=480

family="${CI_SANDBOX_PYTHON_FAMILY:-}"
codex_version="${CODEX_VERSION:-v0.171.0}"
opencode_version="${OPENCODE_VERSION:-1.18.23}"
workspace="${GITHUB_WORKSPACE:-$(pwd)}"

case "${family}" in
  clarify|review|codex-isolated-codex) ;;
  *)
    echo "::error::CI_SANDBOX_PYTHON_FAMILY must be clarify, review or codex-isolated-codex (got '${family}')."
    exit 2
    ;;
esac

mapfile -t family_tests < <(python3 tests/test_sandbox_python_coverage.py --print-tests "${family}")
if [ "${#family_tests[@]}" -eq 0 ]; then
  echo "::error::No covering tests registered for sandbox family ${family}."
  exit 1
fi

# One timing line per phase; GNU timeout exits 124 (TERM was enough) or
# 137 (kill-after fired), and either names the family and the phase.
# 137 is also an OOM kill, so it counts as a limit hit only once the
# limit has elapsed (as scripts/run_workspace_hook.sh and
# scripts/review_untrusted_sandbox.sh do); an earlier 137 is reported
# by the caller as an ordinary phase failure with its rc.
ci_sandbox_phase_done()
{
  local phase="$1" start="$2" rc="$3" limit="$4" limit_var="$5"
  echo "sandbox-python timing family=${family} phase=${phase} elapsed_secs=$(( SECONDS - start )) rc=${rc}"
  if [ "${rc}" -eq 124 ] || { [ "${rc}" -eq 137 ] && [ "$(( SECONDS - start ))" -ge "${limit}" ]; }; then
    echo "::error::Sandbox family ${family} phase ${phase} hit its ${limit}s limit (${limit_var}); see the sandbox-python timing lines above."
    return 1
  fi
  return 0
}

# No credential reaches the image helpers; GHCR pulls are anonymous.
# timeout (without --foreground) signals its whole process group, so a
# hanging local-build fallback's docker CLI is stopped too.
image_start="${SECONDS}"
image_rc=0
case "${family}" in
  clarify)
    image_id="$(env -u GH_TOKEN -u GITHUB_TOKEN timeout --signal=TERM --kill-after=10s "${image_limit}s" bash scripts/sandbox_image.sh build --family clarify \
      --build-arg "CODEX_VERSION=${codex_version}" -f scripts/clarify_sandbox/Dockerfile scripts/clarify_sandbox)" || image_rc=$?
    ;;
  review)
    image_id="$(env -u GH_TOKEN -u GITHUB_TOKEN timeout --signal=TERM --kill-after=10s "${image_limit}s" bash scripts/sandbox_image.sh build --family review \
      --build-arg "OPENCODE_VERSION=${opencode_version}" -f scripts/review_sandbox/Dockerfile scripts/review_sandbox)" || image_rc=$?
    ;;
  codex-isolated-codex)
    image_id="$(env -u GH_TOKEN -u GITHUB_TOKEN CODEX_VERSION="${codex_version}" timeout --signal=TERM --kill-after=10s "${image_limit}s" bash scripts/codex_isolated_exec.sh image | tail -n 1)" || image_rc=$?
    ;;
esac
ci_sandbox_phase_done image_resolve "${image_start}" "${image_rc}" "${image_limit}" CI_SANDBOX_PYTHON_IMAGE_TIMEOUT_SECS || exit 1
if [ "${image_rc}" -ne 0 ]; then
  image_id=""
fi
if ! [[ "${image_id}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
  echo "::error::Could not resolve the ${family} sandbox image (got '${image_id}', rc=${image_rc})."
  exit 1
fi
echo "sandbox family=${family} image=${image_id}"

run_tag="${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}-$$"
base_ref="ci-sandbox-python-base:${family}-${run_tag}"
derived_ref="ci-sandbox-python:${family}-${run_tag}"
# Named so a timed-out run is killed on the daemon, not just its CLI.
pytest_container="ci-sandbox-python-${family}-${run_tag}"
cleanup()
{
  docker rm -f "${pytest_container}" >/dev/null 2>&1 || true
  docker image rm -f "${derived_ref}" "${base_ref}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker tag "${image_id}" "${base_ref}"
derive_start="${SECONDS}"
derive_rc=0
printf 'FROM %s\nUSER root\nRUN apt-get update \\\n && apt-get install -y --no-install-recommends python3-pytest \\\n && rm -rf /var/lib/apt/lists/*\n' "${base_ref}" \
  | timeout --signal=TERM --kill-after=10s "${derive_limit}s" docker build -q -t "${derived_ref}" - >/dev/null || derive_rc=$?
ci_sandbox_phase_done derive_build "${derive_start}" "${derive_rc}" "${derive_limit}" CI_SANDBOX_PYTHON_DERIVE_TIMEOUT_SECS || exit 1
if [ "${derive_rc}" -ne 0 ]; then
  echo "::error::Sandbox family ${family} phase derive_build failed (rc=${derive_rc})."
  exit 1
fi

# Git identity and safe.directory live in the throwaway HOME, so tests that
# commit in temp repos or read the read-only /src checkout work as uid 65534.
# faulthandler_timeout (300 s, below the pytest phase limit) and
# --durations name a hanging or slow test, as tests-system-python does
# (run 43085524213); see #9560 / run 43771105041.
pytest_start="${SECONDS}"
set +e
timeout --signal=TERM --kill-after=10s "${pytest_limit}s" \
  docker run --name "${pytest_container}" --rm --network none --user 65534:65534 --cap-drop ALL \
  --security-opt no-new-privileges --read-only \
  --tmpfs /tmp:rw,exec,size=512m \
  -e HOME=/tmp/home -e TMPDIR=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
  --mount "type=bind,src=${workspace},dst=/src,readonly" \
  -w /src "${derived_ref}" \
  sh -c '
    set -e
    mkdir -p /tmp/home
    if command -v git >/dev/null 2>&1; then
      git config --global user.name "ci-sandbox-python"
      git config --global user.email "ci-sandbox-python@example.invalid"
      git config --global init.defaultBranch main
      git config --global --add safe.directory "*"
    fi
    echo "sandbox python: $(command -v python3) $(python3 --version 2>&1)"
    # Template/live-copy parity is not interpreter-specific; the 3.12 jobs and
    # tests-system-python check it with the PR-base drift tolerance this
    # shallow, base-SHA-free container cannot provide.
    python3 -m pytest -q -p no:cacheprovider -o faulthandler_timeout=300 --durations=15 \
      --deselect tests/test_gh_api_write_guard.py::test_template_parity "$@"
  ' _ "${family_tests[@]}"
pytest_rc=$?
set -e
if ! ci_sandbox_phase_done pytest_run "${pytest_start}" "${pytest_rc}" "${pytest_limit}" CI_SANDBOX_PYTHON_PYTEST_TIMEOUT_SECS; then
  docker kill "${pytest_container}" >/dev/null 2>&1 || true
  exit 1
fi
exit "${pytest_rc}"
