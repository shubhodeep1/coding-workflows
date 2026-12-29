#!/usr/bin/env bash
# rebake.sh: rebuild the runner scaler's prebuilt droplet snapshot when it is
# stale, check it, and point the scaler at it.
#
# Run by .github/workflows/runner-image-rebake.yml (daily); runs anywhere with
# doctl authenticated (DIGITALOCEAN_ACCESS_TOKEN) and python3. Steps:
#   1. Read the scaler app's spec: the git ref it deploys, region, size (its
#      RUNNER_SCALER_BAKE_SIZE when set, else RUNNER_SCALER_DROPLET_SIZE) and the
#      current RUNNER_SCALER_IMAGE.
#   2. Take runner-boot.sh from that ref (the script the scaler renders) and
#      compute its bake_fingerprint. Stop if the current image is a snapshot
#      named for that fingerprint and younger than REBAKE_MAX_AGE_HOURS, unless
#      REBAKE_FORCE=true. Also stop (outcome=held reason=rollback) when a
#      runner-bake-* snapshot newer than the current image exists: the app was
#      rolled back on purpose, and a rebake would redeploy over that.
#   3. Bake: a droplet from REBAKE_BASE_IMAGE runs the script in bake mode
#      (JIT_CONFIG=BAKE) and powers off; snapshot it as
#      runner-bake-<UTC time>-<fingerprint>, delete the droplet. Meanwhile
#      this script clones every repository in RUNNER_SCALER_REPOS (with
#      GH_TOKEN, which never leaves this machine), and sends each to the bake
#      droplet as a git bundle over SSH with a one-time key that only that
#      droplet trusts; the bake clones them where actions/checkout looks, so a
#      job's checkout fetches only what changed since the bake.
#   4. Verify: a droplet from the snapshot runs the script's own self-check on
#      the baked image (marker, runner, Codex CLI, Docker image) and powers
#      off only if everything passes; otherwise the snapshot is deleted and
#      the run fails, leaving the scaler on its current image.
#   5. Copy the snapshot to RUNNER_SCALER_FALLBACK_REGION when the app sets one
#      (never fatal: without the copy the scaler only loses its fallback).
#   6. Set RUNNER_SCALER_IMAGE to the new snapshot id (the app redeploys) and
#      delete runner-bake-* snapshots beyond the newest REBAKE_KEEP_SNAPSHOTS
#      (the previous one stays, for rollback).
# Bake and verify droplets are tagged runner-bake (never gh-runner, which the
# scaler owns) and are deleted on every exit path.
#
# Environment: RUNNER_SCALER_APP_ID (required), GH_TOKEN (required while
# REBAKE_PRELOAD_REPOS=true, the default: reads the consumer repositories),
# REBAKE_BASE_IMAGE (ubuntu-26-04-x64), REBAKE_MAX_AGE_HOURS (20: the preloaded
# repositories go stale, so the daily run rebakes), REBAKE_KEEP_SNAPSHOTS (2),
# REBAKE_FORCE (false), REBAKE_BOOT_SCRIPT (path; default: fetched from the
# ref the app deploys, which needs a git checkout of this repository).

set -euo pipefail

APP_ID="${RUNNER_SCALER_APP_ID:?RUNNER_SCALER_APP_ID is required}"
BASE_IMAGE="${REBAKE_BASE_IMAGE:-ubuntu-26-04-x64}"
MAX_AGE_HOURS="${REBAKE_MAX_AGE_HOURS:-20}"
PRELOAD="${REBAKE_PRELOAD_REPOS:-true}"
KEEP_SNAPSHOTS="${REBAKE_KEEP_SNAPSHOTS:-2}"
FORCE="${REBAKE_FORCE:-false}"
BAKE_TIMEOUT_SECONDS=3600
SSH_READY_TIMEOUT_SECONDS=1800
VERIFY_TIMEOUT_SECONDS=600
TRANSFER_TIMEOUT_SECONDS=900
BOOT_SCRIPT_PATH="tools/runner_scaler/bootstrap/runner-boot.sh"
RENDER_PY="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/rebake_render.py"

WORK="$(mktemp -d)"
CREATED_DROPLETS=()
# A snapshot made this run but not yet verified; cleanup() deletes it so an
# unverified runner-bake-* snapshot never makes later runs hold as a rollback.
PENDING_SNAPSHOT=""
# Its name, set before the snapshot is taken, so cleanup() can still find it
# when the run fails before the id is known (snapshot action or list failed).
PENDING_SNAPSHOT_NAME=""

log()
{
	printf 'REBAKE %s\n' "$*"
	if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
		printf -- '- %s\n' "$*" >> "${GITHUB_STEP_SUMMARY}"
	fi
}

cleanup()
{
	local id
	for id in "${CREATED_DROPLETS[@]+"${CREATED_DROPLETS[@]}"}"; do
		doctl compute droplet delete "${id}" --force > /dev/null 2>&1 || log "outcome=cleanup_failed droplet=${id}"
	done
	# A create whose --wait failed never recorded its id; the runner-bake tag is
	# this script's alone and the workflow's concurrency group runs one rebake
	# at a time, so deleting by tag catches that droplet too. Best effort.
	doctl compute droplet delete --tag-name runner-bake --force > /dev/null 2>&1 || true
	if [ -z "${PENDING_SNAPSHOT}" ] && [ -n "${PENDING_SNAPSHOT_NAME}" ]; then
		PENDING_SNAPSHOT="$(doctl compute snapshot list --resource droplet --format ID,Name --no-header 2> /dev/null \
			| awk -v n="${PENDING_SNAPSHOT_NAME}" '$2 == n { print $1 }' || true)"
		[[ "${PENDING_SNAPSHOT}" =~ ^[0-9]+$ ]] || PENDING_SNAPSHOT=""
	fi
	if [ -n "${PENDING_SNAPSHOT}" ]; then
		doctl compute snapshot delete "${PENDING_SNAPSHOT}" --force > /dev/null 2>&1 || log "outcome=cleanup_failed snapshot=${PENDING_SNAPSHOT}"
	fi
	rm -rf "${WORK}"
}
trap cleanup EXIT

spec_field()
{
	python3 "${RENDER_PY}" spec-field "${WORK}/spec.json" "$1"
}

wait_powered_off()
{
	# wait_powered_off <droplet id> <timeout seconds>
	local id="$1" deadline=$((SECONDS + $2)) status
	while [ "${SECONDS}" -lt "${deadline}" ]; do
		status="$(doctl compute droplet get "${id}" --format Status --no-header 2> /dev/null || true)"
		[ "${status}" = "off" ] && return 0
		sleep 15
	done
	return 1
}

create_droplet()
{
	# create_droplet <name> <image> <user data file>; sets DROPLET_ID. Not in a
	# subshell, so cleanup sees the id.
	local id
	id="$(doctl compute droplet create "$1" --region "${REGION}" --size "${SIZE}" --image "$2" \
		--user-data-file "$3" --tag-name runner-bake --wait --format ID --no-header)"
	[[ "${id}" =~ ^[0-9]+$ ]] || { log "outcome=failed reason=droplet_create name=$1"; exit 1; }
	CREATED_DROPLETS+=("${id}")
	DROPLET_ID="${id}"
}

send_repos()
{
	# send_repos <droplet id>: clone, bundle and copy every repository in REPOS
	# into the bake droplet's inbox, then mark it done.
	local id="$1" ip repo name deadline count=0
	local ssh_opts=(-i "${WORK}/bake_key" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR)
	mkdir -p "${WORK}/repos"
	for repo in ${REPOS}; do
		name="${repo#*/}"
		# The token goes in through git's environment config, not argv or a URL,
		# and only for this clone.
		GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader \
			GIT_CONFIG_VALUE_0="Authorization: basic $(printf 'x-access-token:%s' "${GH_TOKEN}" | base64 | tr -d '\n')" \
			git clone --quiet --bare "https://github.com/${repo}" "${WORK}/repos/${name}.git" || return 1
		git -C "${WORK}/repos/${name}.git" bundle create --quiet "${WORK}/repos/${name}.bundle" --all || return 1
		rm -rf "${WORK}/repos/${name}.git"
		count=$((count + 1))
	done
	ip="$(doctl compute droplet get "${id}" --format PublicIPv4 --no-header)"
	# The bake opens its inbox (and installs the key) once the packages are in.
	deadline=$((SECONDS + SSH_READY_TIMEOUT_SECONDS))
	until ssh "${ssh_opts[@]}" "root@${ip}" test -d /root/bake-repos 2> /dev/null; do
		[ "${SECONDS}" -lt "${deadline}" ] || return 1
		sleep 15
	done
	scp -q "${ssh_opts[@]}" "${WORK}"/repos/*.bundle "root@${ip}:/root/bake-repos/" || return 1
	# Stream the rest of the bake's RUNNER_BOOT lines into this log (the session
	# ends when the bake powers off), so a failed bake says why: in bake mode a
	# failure also powers off and only the verify step notices, with no reason.
	ssh "${ssh_opts[@]}" -o ServerAliveInterval=15 -o ServerAliveCountMax=4 "root@${ip}" \
		"tail -n +1 -F /var/log/cloud-init-output.log 2> /dev/null | grep --line-buffered '^RUNNER_BOOT '" \
		2> /dev/null | sed -u 's/^/REBAKE bake_log /' &
	ssh "${ssh_opts[@]}" "root@${ip}" touch /root/bake-repos/.done || return 1
	rm -rf "${WORK}/repos"
	log "outcome=repos_sent count=${count}"
}

delete_droplet()
{
	local id="$1" kept=() other
	doctl compute droplet delete "${id}" --force > /dev/null
	for other in "${CREATED_DROPLETS[@]}"; do
		[ "${other}" = "${id}" ] || kept+=("${other}")
	done
	CREATED_DROPLETS=("${kept[@]+"${kept[@]}"}")
}

main()
{
	# 0 or a non-number would make the prune select every runner-bake snapshot.
	[[ "${KEEP_SNAPSHOTS}" =~ ^[1-9][0-9]*$ ]] || { log "outcome=failed reason=keep_snapshots value=${KEEP_SNAPSHOTS}"; exit 1; }
	# A hard-killed earlier run skips the EXIT trap; the workflow's concurrency
	# group means any runner-bake droplet left now is such an orphan.
	doctl compute droplet delete --tag-name runner-bake --force > /dev/null 2>&1 || log "outcome=orphan_sweep_skipped"
	doctl apps spec get "${APP_ID}" --format json > "${WORK}/spec.json"
	# Fail before baking when the spec cannot take the new image (set-image
	# needs exactly one RUNNER_SCALER_IMAGE), so no snapshot is left behind.
	python3 "${RENDER_PY}" set-image "${WORK}/spec.json" 0 > /dev/null || { log "outcome=failed reason=spec_image_key"; exit 1; }
	REGION="$(spec_field RUNNER_SCALER_REGION)"
	SIZE="$(spec_field RUNNER_SCALER_DROPLET_SIZE)"
	local current_image ref
	current_image="$(spec_field RUNNER_SCALER_IMAGE)"
	ref="$(spec_field git_ref)"
	REGION="${REGION:-nyc3}"
	SIZE="${SIZE:-s-4vcpu-8gb}"
	# A snapshot only starts droplets with at least the disk it was baked on, so
	# with size labels (RUNNER_SCALER_SIZE_LABELS) the app sets
	# RUNNER_SCALER_BAKE_SIZE to its smallest-disk size.
	local bake_size
	bake_size="$(spec_field RUNNER_SCALER_BAKE_SIZE)"
	SIZE="${bake_size:-${SIZE}}"
	# The same slug check the scaler applies (config.py SLUG_RE) before the droplet create.
	[[ "${SIZE}" =~ ^[a-z0-9-]{1,63}$ ]] || { log "outcome=failed reason=bake_size"; exit 1; }
	REPOS=""
	if [ "${PRELOAD}" = "true" ]; then
		REPOS="$(spec_field RUNNER_SCALER_REPOS | tr ',' ' ')"
		[ -n "${GH_TOKEN:-}" ] || { log "outcome=failed reason=no_github_token (set GH_TOKEN, or REBAKE_PRELOAD_REPOS=false)"; exit 1; }
		ssh-keygen -q -t ed25519 -N "" -C runner-bake -f "${WORK}/bake_key"
		export REBAKE_REPOS="${REPOS}" REBAKE_SSH_KEY
		REBAKE_SSH_KEY="$(cat "${WORK}/bake_key.pub")"
	fi

	local boot_script="${REBAKE_BOOT_SCRIPT:-}"
	if [ -z "${boot_script}" ]; then
		# Same resolution as App Platform: a tag wins over a branch of the same name.
		git fetch --quiet --no-tags --depth=1 origin "${ref}"
		boot_script="${WORK}/runner-boot.sh"
		git show "FETCH_HEAD:${BOOT_SCRIPT_PATH}" > "${boot_script}"
	fi
	for mode in bake verify fingerprint; do
		python3 "${RENDER_PY}" render "${boot_script}" "${mode}" > "${WORK}/${mode}.sh"
	done
	local fingerprint
	fingerprint="$(bash "${WORK}/fingerprint.sh")"
	[[ "${fingerprint}" =~ ^[0-9a-f]{16}$ ]] || { log "outcome=failed reason=fingerprint"; exit 1; }
	log "ref=${ref} region=${REGION} size=${SIZE} image=${current_image} fingerprint=${fingerprint}"

	if [ "${FORCE}" != "true" ] && [[ "${current_image}" =~ ^[0-9]+$ ]]; then
		local name created age_hours
		name="$(doctl compute snapshot get "${current_image}" --format Name --no-header 2> /dev/null || true)"
		created="$(doctl compute snapshot get "${current_image}" --format CreatedAt --no-header 2> /dev/null || true)"
		# Fail closed: an unreadable current image would skip the freshness and
		# rollback-hold checks below and rebake over a deliberate rollback. The
		# failure alerts; a run with REBAKE_FORCE=true bakes regardless.
		[ -n "${created}" ] || { log "outcome=failed reason=snapshot_lookup image=${current_image}"; exit 1; }
		if [ -n "${created}" ]; then
			age_hours="$(python3 "${RENDER_PY}" age-hours "${created}")"
			if [[ "${name}" == runner-bake-*-"${fingerprint}" ]] && [ "${age_hours}" -lt "${MAX_AGE_HOURS}" ]; then
				log "outcome=fresh snapshot=${name} age_hours=${age_hours}"
				return 0
			fi
			log "outcome=stale snapshot=${name} age_hours=${age_hours}"
			# A runner-bake snapshot newer than the deployed one means the app was
			# moved back on purpose (the README's rollback) or a deploy did not
			# land. Rebaking the same boot script would redeploy over that, so
			# hold until a run with REBAKE_FORCE=true. A failed listing fails the
			# run (alert) rather than rebaking blind.
			local newer
			newer="$(doctl compute snapshot list --resource droplet --format ID,Name,CreatedAt --no-header \
				| awk -v c="${created}" -v cur="${current_image}" \
					'$2 ~ /^runner-bake-/ && $1 != cur && $3 > c { if (!n++) first = $2 } END { print first }')" \
				|| { log "outcome=failed reason=snapshot_list"; exit 1; }
			if [ -n "${newer}" ]; then
				log "outcome=held reason=rollback snapshot=${name} newer=${newer}"
				echo "::warning::Runner image rebake held: the scaler runs ${name}, older than ${newer} (rollback?). Run the workflow with force to bake and deploy again."
				return 0
			fi
		fi
	fi

	local snapshot_name droplet snapshot
	snapshot_name="runner-bake-$(date -u +%Y%m%d%H%M)-${fingerprint}"
	create_droplet "${snapshot_name}" "${BASE_IMAGE}" "${WORK}/bake.sh"
	droplet="${DROPLET_ID}"
	log "outcome=baking droplet=${droplet}"
	if [ -n "${REPOS}" ]; then
		send_repos "${droplet}" || { log "outcome=failed reason=repos_not_sent"; exit 1; }
	fi
	wait_powered_off "${droplet}" "${BAKE_TIMEOUT_SECONDS}" || { log "outcome=failed reason=bake_timeout"; exit 1; }
	PENDING_SNAPSHOT_NAME="${snapshot_name}"
	doctl compute droplet-action snapshot "${droplet}" --snapshot-name "${snapshot_name}" --wait > /dev/null
	# Record the id before deleting the bake droplet, so a failed delete still
	# leaves cleanup() able to remove the unverified snapshot.
	snapshot="$(doctl compute snapshot list --resource droplet --format ID,Name --no-header | awk -v n="${snapshot_name}" '$2 == n { print $1 }')"
	[[ "${snapshot}" =~ ^[0-9]+$ ]] || { log "outcome=failed reason=snapshot_missing"; exit 1; }
	log "outcome=snapshot id=${snapshot} name=${snapshot_name}"
	PENDING_SNAPSHOT="${snapshot}"
	delete_droplet "${droplet}"

	create_droplet "runner-bake-verify-${fingerprint}" "${snapshot}" "${WORK}/verify.sh"
	droplet="${DROPLET_ID}"
	if ! wait_powered_off "${droplet}" "${VERIFY_TIMEOUT_SECONDS}"; then
		# The verify droplet stays on after a failure and holds the bake key in
		# authorized_keys2: print its RUNNER_BOOT lines, which name the check.
		if [ -n "${REPOS}" ]; then
			local vip
			vip="$(doctl compute droplet get "${droplet}" --format PublicIPv4 --no-header 2> /dev/null || true)"
			[ -z "${vip}" ] || ssh -i "${WORK}/bake_key" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "root@${vip}" \
				"grep '^RUNNER_BOOT ' /var/log/cloud-init-output.log | tail -n 15" 2> /dev/null | sed 's/^/REBAKE verify_log /' || true
		fi
		# A failed bake also powers off, so the snapshot is only trusted after this.
		# Clear the pending state only once deleted, so cleanup() neither retries a
		# gone snapshot (a false cleanup_failed) nor skips one still present.
		if doctl compute snapshot delete "${snapshot}" --force > /dev/null; then
			PENDING_SNAPSHOT=""
			PENDING_SNAPSHOT_NAME=""
		fi
		log "outcome=failed reason=verify_failed snapshot=${snapshot} (deleted; scaler stays on ${current_image})"
		exit 1
	fi
	delete_droplet "${droplet}"
	PENDING_SNAPSHOT=""
	PENDING_SNAPSHOT_NAME=""
	log "outcome=verified snapshot=${snapshot}"

	# Copy before the spec re-read below, so the re-read, the image_changed check
	# and the write-back stay back to back (the copy can take up to 15 minutes).
	# The fallback settings come from the spec read at the start; the scaler uses
	# the fallback only with both set, so the copy needs both too.
	local fallback_region fallback_vpc transfer_rc
	fallback_region="$(spec_field RUNNER_SCALER_FALLBACK_REGION)"
	fallback_vpc="$(spec_field RUNNER_SCALER_FALLBACK_VPC_UUID)"
	if [[ "${fallback_region}" =~ ^[a-z0-9-]{1,63}$ ]] && [ -n "${fallback_vpc}" ] && [ "${fallback_region}" != "${REGION}" ]; then
		transfer_rc=0
		if timeout "${TRANSFER_TIMEOUT_SECONDS}" doctl compute image-action transfer "${snapshot}" --region "${fallback_region}" --wait > /dev/null; then
			log "outcome=transferred snapshot=${snapshot} region=${fallback_region}"
		else
			transfer_rc=$?
			log "outcome=transfer_failed snapshot=${snapshot} region=${fallback_region} rc=${transfer_rc}"
			if [ "${transfer_rc}" -eq 124 ]; then
				echo "::warning::The runner image copy to ${fallback_region} did not finish within ${TRANSFER_TIMEOUT_SECONDS}s; the scaler cannot use that region until the copy completes."
			else
				echo "::warning::The runner image was not copied to ${fallback_region}; the scaler cannot use that region until it is (the token needs image update)."
			fi
		fi
	fi

	# Re-read the spec: the bake and verify took up to 40 minutes, and writing
	# back the copy from the start would revert any change made meanwhile.
	doctl apps spec get "${APP_ID}" --format json > "${WORK}/spec.json"
	# An operator rollback (or any image change) during the bake wins: do not
	# deploy over that choice. No later run reuses the verified snapshot; it
	# stays until a later deploy prunes it (deploy it by setting
	# RUNNER_SCALER_IMAGE to its id), and while it is newer than the app's
	# image later runs hold (outcome=held reason=rollback).
	local now_image
	now_image="$(spec_field RUNNER_SCALER_IMAGE)"
	if [ "${now_image}" != "${current_image}" ]; then
		log "outcome=skipped reason=image_changed image=${now_image} was=${current_image} snapshot=${snapshot}"
		return 0
	fi
	python3 "${RENDER_PY}" set-image "${WORK}/spec.json" "${snapshot}" > "${WORK}/spec-new.json"
	doctl apps update "${APP_ID}" --spec "${WORK}/spec-new.json" --wait > /dev/null
	log "outcome=deployed image=${snapshot} previous=${current_image}"

	doctl compute snapshot list --resource droplet --format ID,Name,CreatedAt --no-header \
		| awk '$2 ~ /^runner-bake-/' | sort -k3b,3r | tail -n +"$((KEEP_SNAPSHOTS + 1))" \
		| while read -r id name _; do
			# Never prune the new image or the one it replaced (the rollback
			# target), even when orphaned newer snapshots fill the keep window.
			{ [ "${id}" = "${snapshot}" ] || [ "${id}" = "${current_image}" ]; } && continue
			# The new image is already deployed: a failed prune is logged, not fatal.
			if doctl compute snapshot delete "${id}" --force > /dev/null; then
				log "outcome=pruned snapshot=${name}"
			else
				log "outcome=prune_failed snapshot=${name}"
			fi
		done || log "outcome=prune_failed reason=list"
}

main "$@"
