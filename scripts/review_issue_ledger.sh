#!/usr/bin/env bash
set -Eeuo pipefail

export LC_ALL=C
review_log()
{
	printf 'stage=ledger %s\n' "$*" >&2
}

trim()
{
	local value="$1"
	value="${value#"${value%%[![:space:]]*}"}"
	value="${value%"${value##*[![:space:]]}"}"
	printf '%s' "${value}"
}

lower_file_ext()
{
	local file="$1"
	if [[ "${file}" != *.* ]]; then
		printf '%s' ""
		return
	fi
	printf '%s' "${file##*.}" | tr '[:upper:]' '[:lower:]'
}

normalize_stream_lines()
{
	local ext="$1"
	awk -v ext="${ext}" '
		function trim(s) {
			sub(/^[[:space:]]+/, "", s)
			sub(/[[:space:]]+$/, "", s)
			return s
		}
		function strip_comments(s, out) {
			out = s
			if (ext ~ /^(py|sh|bash|yml|yaml|rb|pl|ini|cfg|toml|make|mk)$/) {
				sub(/#.*/, "", out)
			}
			if (ext ~ /^(js|ts|jsx|tsx|java|go|c|cc|cpp|h|hpp|cs|swift|kt|kts|scala|php|rs)$/) {
				sub(/\/\/.*$/, "", out)
			}
			while (match(out, /\/\*[^*]*\*\//)) {
				out = substr(out, 1, RSTART - 1) substr(out, RSTART + RLENGTH)
			}
			return out
		}
		{
			line = strip_comments($0)
			line = trim(line)
			if (line == "") {
				next
			}
			gsub(/[[:space:]]+/, " ", line)
			print tolower(line)
		}
	'
}

read_anchor_context()
{
	local file_path="$1"
	local line_spec="$2"
	local fallback_current_code="$3"
	local line_start anchor_line ext range_start range_end
	if [ -z "${file_path}" ]; then
		printf '%s\n' ""
		return
	fi
	if [[ "${file_path}" == /* ]] || [[ "${file_path}" =~ (^|/)\.\.(/|$) ]] || [[ "${file_path}" =~ [[:cntrl:]] ]]; then
		printf '%s\n' ""
		return
	fi
	if [[ "${file_path}" == .git ]] || [[ "${file_path}" == .git/* ]] || [[ "${file_path}" == */.git ]] || [[ "${file_path}" == */.git/* ]]; then
		printf '%s\n' ""
		return
	fi
	if [[ "${line_spec}" =~ ^([0-9]+)(-([0-9]+))?$ ]]; then
		line_start="${BASH_REMATCH[1]}"
	else
		line_start=""
	fi
	if [ -z "${line_start}" ]; then
		line_start=1
	fi
	anchor_line="${line_start}"
	if [ "${anchor_line}" -lt 1 ]; then
		anchor_line=1
	fi
	range_start=$((anchor_line - 2))
	if [ "${range_start}" -lt 1 ]; then
		range_start=1
	fi
	range_end=$((anchor_line + 2))
	ext="$(lower_file_ext "${file_path}")"
	if [ -f "${file_path}" ]; then
		sed -n "${range_start},${range_end}p" -- "${file_path}" | normalize_stream_lines "${ext}"
		return
	fi
	local object_type
	object_type="$(git cat-file -t "HEAD:${file_path}" 2>/dev/null || true)"
	if [ "${object_type}" = "blob" ]; then
		git show "HEAD:${file_path}" | sed -n "${range_start},${range_end}p" | normalize_stream_lines "${ext}"
		return
	fi
	if [ -n "${fallback_current_code}" ]; then
		printf '%s\n' "${fallback_current_code}" | normalize_stream_lines "${ext}"
		return
	fi
	printf '%s\n' ""
}

hash_issue_id_base()
{
	local file_path="$1"
	local anchor_fp="$2"
	local lens="$3"
	local severity_floor="$4"
	local joined
	joined="${file_path}"$'\x1f'"${anchor_fp}"$'\x1f'"${lens}"$'\x1f'"${severity_floor}"
	printf '%s' "iss_$(printf '%s' "${joined}" | sha256sum | awk '{print $1}' | cut -c1-16)"
}

capture_floor_map()
{
	local floor_file="$1"
	local out_file="$2"
	: > "${out_file}"
	if [ ! -s "${floor_file}" ]; then
		return
	fi
	awk -F '\t' '
		function strongest(a, b) {
			if (a == "") {
				return b
			}
			if (a ~ /^SECURITY$/ || b ~ /^SECURITY$/) {
				if (a ~ /^SECURITY$/) {
					return a
				}
				return b
			}
			return a
		}
		{
			anchor = $1
			tags = $2
			if (anchor == "" || tags == "") {
				next
			}
			n = split(tags, arr, ",")
			best = ""
			for (i = 1; i <= n; i++) {
				tag = arr[i]
				gsub(/^[[:space:]]+|[[:space:]]+$/, "", tag)
				if (tag ~ /^FLOOR_CRITICAL_KEYWORD:/) {
					cat = tag
					sub(/^FLOOR_CRITICAL_KEYWORD:/, "", cat)
					gsub(/[^A-Za-z0-9_]+/, "_", cat)
					cat = toupper(cat)
					if (cat == "") {
						cat = "UNCATEGORIZED"
					}
					best = strongest(best, cat)
				}
			}
			if (best != "") {
				print anchor "\t" best
			}
		}
	' "${floor_file}" > "${out_file}"
}

parse_review_issues()
{
	local review_issues_file="$1"
	local out_file="$2"
	: > "${out_file}"
	if [ ! -s "${review_issues_file}" ]; then
		return
	fi
	gawk -v out_file="${out_file}" '
		function trim(s) {
			sub(/^[[:space:]]+/, "", s)
			sub(/[[:space:]]+$/, "", s)
			return s
		}
		function flush_block(    code) {
			if (block_id == "") {
				return
			}
			file = trim(file)
			lines = trim(lines)
			lens = trim(lens)
			severity = trim(severity)
			classification = trim(classification)
			if (lens == "") {
				lens = "UNKNOWN_LENS"
			}
			if (severity == "") {
				severity = "low"
			}
			if (classification == "") {
				classification = "unclassified"
			}
			code = current_code
			gsub(/\r/, "", code)
			gsub(/\\/, "\\\\", code)
			gsub(/\t/, "\\t", code)
			gsub(/\n/, "\\n", code)
			print block_id "\t" file "\t" lines "\t" lens "\t" severity "\t" classification "\t" code >> out_file
		}
		BEGIN {
			in_block = 0
			collect_code = 0
			block_id = ""
			file = ""
			lines = ""
			lens = ""
			severity = ""
			classification = ""
			current_code = ""
		}
		{
			line = $0
			if (match(line, /^=== ISSUE[[:space:]]+(.+)[[:space:]]+===$/, m)) {
				flush_block()
				in_block = 1
				collect_code = 0
				block_id = trim(m[1])
				file = ""
				lines = ""
				lens = ""
				severity = ""
				classification = ""
				current_code = ""
				next
			}
			if (match(line, /^=== END ISSUE[[:space:]]+(.+)[[:space:]]+===$/, m)) {
				flush_block()
				in_block = 0
				collect_code = 0
				block_id = ""
				next
			}
			if (!in_block) {
				next
			}
			if (line ~ /^FILE:[[:space:]]*/) {
				file = trim(substr(line, index(line, ":") + 1))
				collect_code = 0
				next
			}
			if (line ~ /^LINES:[[:space:]]*/) {
				lines = trim(substr(line, index(line, ":") + 1))
				collect_code = 0
				next
			}
			if (line ~ /^LENS:[[:space:]]*/) {
				lens = trim(substr(line, index(line, ":") + 1))
				collect_code = 0
				next
			}
			if (line ~ /^SEVERITY:[[:space:]]*/) {
				severity = trim(substr(line, index(line, ":") + 1))
				collect_code = 0
				next
			}
			if (line ~ /^CLASSIFICATION:[[:space:]]*/) {
				classification = trim(substr(line, index(line, ":") + 1))
				collect_code = 0
				next
			}
			if (line ~ /^CURRENT_CODE:[[:space:]]*$/) {
				collect_code = 1
				next
			}
			if (line ~ /^(EVIDENCE|SUGGESTED_APPROACH|NOTES|PARSER_TAGS|UNRECOGNISED):/) {
				collect_code = 0
				next
			}
			if (collect_code) {
				t = line
				sub(/^  /, "", t)
				if (current_code == "") {
					current_code = t
				} else {
					current_code = current_code "\n" t
				}
			}
		}
		END {
			flush_block()
		}
	' "${review_issues_file}"
}

normalize_ledger_status()
{
	local status="$1"
	case "${status}" in
		NEW|PERSISTING|FIXED|RESURGENT|accepted-residual)
			printf '%s' "${status}"
			;;
		unreachable)
			# Issue #10057: sticky only while the switch is on; switched off
			# it maps to PERSISTING, exactly as code without the status did.
			if [ "${REVIEW_UNREACHABLE_ACTIVE:-0}" = "1" ]; then
				printf '%s' "${status}"
			else
				printf '%s' "PERSISTING"
			fi
			;;
		*)
			printf '%s' "PERSISTING"
			;;
	esac
}

format_editor_outcomes_for_status()
{
	local editor_outcomes="$1"
	printf '%s\n' "${editor_outcomes}" | awk '
		{
			gsub(/\t/, " ", $0)
			gsub(/^[[:space:]]+|[[:space:]]+$/, "", $0)
			if ($0 == "") {
				next
			}
			if (count > 0) {
				printf ", "
			}
			printf "%s", $0
			count++
		}
		END {
			if (count == 0) {
				printf "none"
			}
		}
	'
}

write_current_entry()
{
	local entry_file="$1"
	local issue_id="$2"
	local file_path="$3"
	local lines="$4"
	local lens="$5"
	local severity="$6"
	local status="$7"
	local first_seen="$8"
	local last_seen="$9"
	local persist_count="${10}"
	local editor_outcomes="${11}"
	local unreachable_reason="${12:-}"
	local unreachable_security="${13:-}"
	local unreachable_followup="${14:-}"
	local convergence_value="${15:--}"
	# Issue #11985 review: optional note kind (only `non_blocking` today),
	# written only on accepted-residual entries, so other ledgers stay
	# byte-identical to the format before the key.
	local note_kind_value="${16:--}"
	{
		echo "=== ENTRY ${issue_id} ==="
		echo "FILE: ${file_path}"
		echo "LINES: ${lines}"
		echo "LENS: ${lens}"
		echo "SEVERITY: ${severity}"
		echo "STATUS: ${status}"
		echo "FIRST_SEEN_ITERATION: ${first_seen}"
		echo "LAST_SEEN_ITERATION: ${last_seen}"
		echo "PERSIST_COUNT: ${persist_count}"
		# Issue #10057: written only for unreachable entries, so a ledger
		# without them stays byte-identical to the format before the feature.
		if [ "${status}" = "unreachable" ]; then
			echo "UNREACHABLE_REASON: ${unreachable_reason:-unknown}"
			echo "UNREACHABLE_SECURITY: ${unreachable_security:-false}"
			echo "UNREACHABLE_FOLLOWUP: ${unreachable_followup:-pending}"
		fi
		if [ "${status}" = "accepted-residual" ] && [ "${note_kind_value}" = "non_blocking" ]; then
			echo "NOTE_KIND: non_blocking"
		fi
		if [ -n "${convergence_value}" ] && [ "${convergence_value}" != "-" ]; then
			echo "CONVERGENCE: advisory-lone"
			echo "CONVERGENCE_ROUND: ${convergence_value%%|*}"
			echo "CONVERGENCE_REVIEWERS: ${convergence_value#*|}"
		fi
		echo "EDITOR_OUTCOMES:"
		while IFS= read -r outcome_line || [ -n "${outcome_line}" ]; do
			echo "  ${outcome_line}"
		done < <(printf '%s\n' "${editor_outcomes}" | sed '/^[[:space:]]*$/d')
		echo "=== END ENTRY ==="
	} >> "${entry_file}"
}

parse_prior_ledger()
{
	local ledger_file="$1"
	local out_file="$2"
	local header_file="$3"
	: > "${out_file}"
	: > "${header_file}"
	if [ ! -s "${ledger_file}" ]; then
		return 0
	fi
	if ! awk -v out_file="${out_file}" -v header_file="${header_file}" '
		function trim(s) {
			sub(/^[[:space:]]+/, "", s)
			sub(/[[:space:]]+$/, "", s)
			return s
		}
		function dash(v) {
			return (v == "") ? "-" : v
		}
		function flush_entry(    encoded_outcomes, conv, nk) {
			if (entry_id == "") {
				return
			}
			if (file == "" || lens == "" || severity == "" || status == "" || first_seen == "" || last_seen == "" || persist_count == "") {
				err = 1
				return
			}
			encoded_outcomes = editor_outcomes
			gsub(/\r/, "", encoded_outcomes)
			gsub(/\\/, "\\\\", encoded_outcomes)
			gsub(/\t/, "\\t", encoded_outcomes)
			gsub(/\n/, "\\n", encoded_outcomes)
			# Convergence column (issue #10056) is never empty, so tab-IFS
			# reads cannot shift the outcomes column.
			conv = "-"
			if (conv_flag == "advisory-lone" && conv_round ~ /^[0-9]+$/) {
				gsub(/[^A-Za-z0-9_.,-]/, "", conv_reviewers)
				if (conv_reviewers == "") {
					conv_reviewers = "none"
				}
				conv = conv_round "|" conv_reviewers
			}
			# Issue #11985 review: note-kind column, never empty ("-").
			nk = (note_kind == "non_blocking") ? note_kind : "-"
			print entry_id "\t" file "\t" lines "\t" lens "\t" severity "\t" status "\t" first_seen "\t" last_seen "\t" persist_count "\t" dash(u_reason) "\t" dash(u_security) "\t" dash(u_followup) "\t" conv "\t" nk "\t" encoded_outcomes >> out_file
		}
		BEGIN {
			err = 0
			state = "start"
			in_editor_outcomes = 0
			entry_id = ""
			file = ""
			lines = ""
			lens = ""
			severity = ""
			status = ""
			first_seen = ""
			last_seen = ""
			persist_count = ""
			editor_outcomes = ""
			pr_number = ""
			first_seen_iteration = ""
			last_updated_iteration = ""
			unreachable_followup_issue = ""
			u_reason = ""
			u_security = ""
			u_followup = ""
		}
		{
			line = $0
			if (line ~ /^=== LEDGER v1 ===$/) {
				state = "header"
				next
			}
			if (state == "start") {
				if (trim(line) == "") {
					next
				}
				err = 1
				next
			}
			if (state == "header") {
				if (line ~ /^PR_NUMBER:[[:space:]]*/) {
					pr_number = trim(substr(line, index(line, ":") + 1))
					next
				}
				if (line ~ /^FIRST_SEEN_ITERATION:[[:space:]]*/) {
					first_seen_iteration = trim(substr(line, index(line, ":") + 1))
					next
				}
				if (line ~ /^LAST_UPDATED_ITERATION:[[:space:]]*/) {
					last_updated_iteration = trim(substr(line, index(line, ":") + 1))
					next
				}
				if (line ~ /^UNREACHABLE_FOLLOWUP_ISSUE:[[:space:]]*/) {
					unreachable_followup_issue = trim(substr(line, index(line, ":") + 1))
					next
				}
				if (line ~ /^=== END HEADER ===$/) {
					state = "body"
					next
				}
				if (trim(line) == "") {
					next
				}
				err = 1
				next
			}
			if (line ~ /^=== ENTRY /) {
				flush_entry()
				entry_id = line
				sub(/^=== ENTRY /, "", entry_id)
				sub(/ ===$/, "", entry_id)
				file = ""
				lines = ""
				lens = ""
				severity = ""
				status = ""
				first_seen = ""
				last_seen = ""
				persist_count = ""
				editor_outcomes = ""
				u_reason = ""
				u_security = ""
				u_followup = ""
				in_editor_outcomes = 0
				conv_flag = ""
				conv_round = ""
				conv_reviewers = ""
				note_kind = ""
				next
			}
			if (line ~ /^=== END ENTRY ===$/) {
				flush_entry()
				entry_id = ""
				in_editor_outcomes = 0
				next
			}
			if (entry_id == "") {
				if (trim(line) == "") {
					next
				}
				err = 1
				next
			}
			if (line ~ /^FILE:[[:space:]]*/) {
				file = trim(substr(line, index(line, ":") + 1))
				next
			}
			if (line ~ /^LINES:[[:space:]]*/) {
				lines = trim(substr(line, index(line, ":") + 1))
				next
			}
			if (line ~ /^LENS:[[:space:]]*/) {
				lens = trim(substr(line, index(line, ":") + 1))
				next
			}
			if (line ~ /^SEVERITY:[[:space:]]*/) {
				severity = trim(substr(line, index(line, ":") + 1))
				next
			}
			if (line ~ /^STATUS:[[:space:]]*/) {
				status = trim(substr(line, index(line, ":") + 1))
				next
			}
			if (line ~ /^FIRST_SEEN_ITERATION:[[:space:]]*/) {
				first_seen = trim(substr(line, index(line, ":") + 1))
				next
			}
			if (line ~ /^LAST_SEEN_ITERATION:[[:space:]]*/) {
				last_seen = trim(substr(line, index(line, ":") + 1))
				next
			}
			if (line ~ /^PERSIST_COUNT:[[:space:]]*/) {
				persist_count = trim(substr(line, index(line, ":") + 1))
				in_editor_outcomes = 0
				next
			}
			if (line ~ /^UNREACHABLE_REASON:[[:space:]]*/) {
				u_reason = trim(substr(line, index(line, ":") + 1))
				in_editor_outcomes = 0
				next
			}
			if (line ~ /^UNREACHABLE_SECURITY:[[:space:]]*/) {
				u_security = trim(substr(line, index(line, ":") + 1))
				in_editor_outcomes = 0
				next
			}
			if (line ~ /^UNREACHABLE_FOLLOWUP:[[:space:]]*/) {
				u_followup = trim(substr(line, index(line, ":") + 1))
				in_editor_outcomes = 0
				next
			}
			if (line ~ /^CONVERGENCE:[[:space:]]*/) {
				conv_flag = trim(substr(line, index(line, ":") + 1))
				in_editor_outcomes = 0
				next
			}
			if (line ~ /^CONVERGENCE_ROUND:[[:space:]]*/) {
				conv_round = trim(substr(line, index(line, ":") + 1))
				in_editor_outcomes = 0
				next
			}
			if (line ~ /^CONVERGENCE_REVIEWERS:[[:space:]]*/) {
				conv_reviewers = trim(substr(line, index(line, ":") + 1))
				in_editor_outcomes = 0
				next
			}
			if (line ~ /^NOTE_KIND:[[:space:]]*/) {
				note_kind = trim(substr(line, index(line, ":") + 1))
				in_editor_outcomes = 0
				next
			}
			if (line ~ /^EDITOR_OUTCOMES:[[:space:]]*$/) {
				editor_outcomes = ""
				in_editor_outcomes = 1
				next
			}
			if (line ~ /^EDITOR_OUTCOMES:[[:space:]]*/) {
				editor_outcomes = trim(substr(line, index(line, ":") + 1))
				in_editor_outcomes = 0
				next
			}
			if (in_editor_outcomes && line ~ /^  /) {
				line = substr(line, 3)
				if (editor_outcomes == "") {
					editor_outcomes = line
				} else {
					editor_outcomes = editor_outcomes "\n" line
				}
				next
			}
			in_editor_outcomes = 0
			if (trim(line) == "") {
				next
			}
			err = 1
		}
		END {
			flush_entry()
			if (pr_number == "" || first_seen_iteration == "" || last_updated_iteration == "") {
				err = 1
			}
			if (err != 0) {
				exit 2
			}
			print "PR_NUMBER=" pr_number >> header_file
			print "FIRST_SEEN_ITERATION=" first_seen_iteration >> header_file
			print "LAST_UPDATED_ITERATION=" last_updated_iteration >> header_file
			if (unreachable_followup_issue != "") {
				print "UNREACHABLE_FOLLOWUP_ISSUE=" unreachable_followup_issue >> header_file
			}
		}
	' "${ledger_file}"; then
		return 1
	fi
	return 0
}

rewrite_review_issues_without_residuals()
{
	local review_issues_file="$1"
	local keep_ids_file="$2"
	local residual_ids_file="$3"
	local out_file="$4"
	# Issue #10057: optional unreachable stubs (block<TAB>issue_id<TAB>followup)
	# and security-hold block ids. Both default to empty, which leaves the
	# output exactly as before.
	local unreachable_ids_file="${5:-/dev/null}"
	local hold_ids_file="${6:-/dev/null}"
	gawk -v keep_file="${keep_ids_file}" -v residual_file="${residual_ids_file}" -v unreach_file="${unreachable_ids_file}" -v hold_file="${hold_ids_file}" '
		function trim(s) {
			sub(/^[[:space:]]+/, "", s)
			sub(/[[:space:]]+$/, "", s)
			return s
		}
		function reset_block_meta() {
			file_value = ""
			lines_value = ""
			lens_value = ""
		}
		function emit_residual_stub(    issue_id) {
			issue_id = residual[block_id]
			if (issue_id == "") {
				return
			}
			if (file_value == "") {
				file_value = "unknown"
			}
			if (lines_value == "") {
				lines_value = "unknown"
			}
			if (lens_value == "") {
				lens_value = "UNKNOWN_LENS"
			}
			printf "=== RESIDUAL ISSUE %s ===\n", block_id
			printf "FILE: %s\n", file_value
			printf "LINES: %s\n", lines_value
			printf "LENS: %s\n", lens_value
			print "STATUS: accepted-residual"
			printf "LEDGER_ISSUE_ID: %s\n", issue_id
			printf "=== END RESIDUAL ISSUE %s ===\n", block_id
		}
		function emit_unreachable_stub(    issue_id) {
			issue_id = unreach[block_id]
			if (issue_id == "") {
				return
			}
			if (file_value == "") {
				file_value = "unknown"
			}
			if (lines_value == "") {
				lines_value = "unknown"
			}
			if (lens_value == "") {
				lens_value = "UNKNOWN_LENS"
			}
			printf "=== UNREACHABLE ISSUE %s ===\n", block_id
			printf "FILE: %s\n", file_value
			printf "LINES: %s\n", lines_value
			printf "LENS: %s\n", lens_value
			print "STATUS: unreachable"
			printf "LEDGER_ISSUE_ID: %s\n", issue_id
			printf "FOLLOWUP: %s\n", unreach_followup[block_id]
			printf "=== END UNREACHABLE ISSUE %s ===\n", block_id
		}
		BEGIN {
			while ((getline line < keep_file) > 0) {
				line = trim(line)
				if (line != "") {
					keep[line] = 1
				}
			}
			close(keep_file)
			while ((getline line < residual_file) > 0) {
				n = split(line, fields, "\t")
				if (n >= 2) {
					block = trim(fields[1])
					issue_id = trim(fields[2])
					if (block != "" && issue_id != "") {
						residual[block] = issue_id
					}
				}
			}
			close(residual_file)
			while ((getline line < unreach_file) > 0) {
				n = split(line, fields, "\t")
				if (n >= 3) {
					block = trim(fields[1])
					issue_id = trim(fields[2])
					if (block != "" && issue_id != "") {
						unreach[block] = issue_id
						unreach_followup[block] = trim(fields[3])
					}
				}
			}
			close(unreach_file)
			while ((getline line < hold_file) > 0) {
				line = trim(line)
				if (line != "") {
					hold[line] = 1
				}
			}
			close(hold_file)
			in_block = 0
			buffer = ""
			block_id = ""
			reset_block_meta()
		}
		function flush_block() {
			if (block_id == "") {
				return
			}
			if (keep[block_id]) {
				if (hold[block_id]) {
					sub(/\n/, "\nUNREACHABLE: security-hold\n", buffer)
				}
				printf "%s", buffer
			} else if (residual[block_id] != "") {
				emit_residual_stub()
			} else if (unreach[block_id] != "") {
				emit_unreachable_stub()
			}
		}
		{
			line = $0
			if (match(line, /^=== ISSUE[[:space:]]+(.+)[[:space:]]+===$/, m)) {
				flush_block()
				in_block = 1
				block_id = trim(m[1])
				buffer = line "\n"
				reset_block_meta()
				next
			}
			if (in_block) {
				buffer = buffer line "\n"
				if (line ~ /^FILE:[[:space:]]*/) {
					file_value = trim(substr(line, index(line, ":") + 1))
				} else if (line ~ /^LINES:[[:space:]]*/) {
					lines_value = trim(substr(line, index(line, ":") + 1))
				} else if (line ~ /^LENS:[[:space:]]*/) {
					lens_value = trim(substr(line, index(line, ":") + 1))
				}
				if (line ~ /^=== END ISSUE[[:space:]]+/) {
					flush_block()
					in_block = 0
					block_id = ""
					buffer = ""
					reset_block_meta()
				}
				next
			}
			print line
		}
		END {
			if (in_block) {
				flush_block()
			}
		}
	' "${review_issues_file}" > "${out_file}"
}

# ── Review convergence rule (issue #10056) ─────────────────────────
# From round REVIEW_CONVERGENCE_FROM_ROUND (default 3) on, a consolidated
# finding blocks only when REVIEW_CONVERGENCE_MIN_REVIEWERS (default 2) or
# more reviewer files support it, it carries a FLOOR_CRITICAL_KEYWORD:* floor
# tag on the same file within +/-3 lines, or its LENS is a security lens
# (lens 1 or lens 9 of prompts/review-consolidator.txt). Any other
# must-fix / nice-to-have / unclassified finding is reclassified
# `advisory-lone`: it stays in the ledger, the PR comment and the judge notes
# but the editor gets only an ADVISORY stub. FLOOR_HIGH_CONFIDENCE and
# FLOOR_MULTI_REVIEWER never exempt (operator decision AD-1 / AD-2).
# The reviewer count comes from the reviewer bundle's per-file sections, never
# from the consolidator's FLAGGED_BY claim alone. REVIEW_CONVERGENCE_ENABLED=false
# skips every step below (no file, no log line).
# Documentation findings (REVIEW_CONVERGENCE_DOCS_ENABLED, default true): the
# same rule applies from round 1 to a finding whose FILE is a documentation
# path (changelog.d/, agents.d/, docs/, or README.md). A wording fix there
# that only one reviewer asked for moved the head, and with it a reviewer
# panel, a security audit and a full CI run (PR #10462, rounds 1 and 2). Code,
# workflow, prompt and instruction files keep REVIEW_CONVERGENCE_FROM_ROUND;
# the security-lens, floor-tag and two-reviewer exemptions apply unchanged.
# When it demotes a finding in a round below REVIEW_CONVERGENCE_FROM_ROUND, the
# log line reports applied=0 reason=docs_only; otherwise that round still
# reports reason=disabled_round.
# NIT-only findings (issue #10856, REVIEW_CONVERGENCE_NIT_ADVISORY_ENABLED,
# default true): where the rule applies, a finding that every supporting
# reviewer section rated only `SEVERITY: NIT` (the matched anchor sits in a
# `File:` / `Requirement:` block whose SEVERITY lines all say NIT) is also
# reclassified `advisory-lone`, however many reviewers support it. A section
# with BLOCKER / MAJOR or no SEVERITY on the finding keeps it blocking; the
# exemptions above are unchanged.
# Pass-1 support (REVIEW_CONVERGENCE_PASS1_SUPPORT_ENABLED, default true):
# when REVIEWER_BUNDLE_PASS1_FILE (pass1_<slot>.txt outputs, written before
# cross-pollination) is present, a reviewer counts toward
# REVIEW_CONVERGENCE_MIN_REVIEWERS only if its live pass-1 section supports
# the finding too; a reviewer with no live pass-1 section keeps its pass-2
# support. The log line appends advisory_nit=<n> (the NIT-only subset of
# advisory_lone) and pass1_support=on|off|unavailable after reason=.
review_convergence_load_config()
{
	local enabled_raw from_raw min_raw count_raw
	enabled_raw="$(printf '%s' "${REVIEW_CONVERGENCE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${enabled_raw}" in
		0|false|no|off)
			REVIEW_CONVERGENCE_ON=0
			;;
		*)
			REVIEW_CONVERGENCE_ON=1
			;;
	esac
	local docs_raw
	docs_raw="$(printf '%s' "${REVIEW_CONVERGENCE_DOCS_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${docs_raw}" in
		0|false|no|off)
			REVIEW_CONVERGENCE_DOCS_ON=0
			;;
		*)
			REVIEW_CONVERGENCE_DOCS_ON=1
			;;
	esac
	from_raw="${REVIEW_CONVERGENCE_FROM_ROUND:-3}"
	if [[ "${from_raw}" =~ ^[2-5]$ ]]; then
		REVIEW_CONVERGENCE_FROM="${from_raw}"
	else
		REVIEW_CONVERGENCE_FROM=3
	fi
	min_raw="${REVIEW_CONVERGENCE_MIN_REVIEWERS:-2}"
	if [[ "${min_raw}" =~ ^[0-9]{1,3}$ ]] && [ "$((10#${min_raw}))" -ge 2 ]; then
		REVIEW_CONVERGENCE_MIN="$((10#${min_raw}))"
	else
		REVIEW_CONVERGENCE_MIN=2
	fi
	# Round = autofix commits already counted toward MAX_AUTOFIX_ITERATIONS
	# (the retrigger_guard step output) plus one; the script's own ITERATION
	# (AUTOFIX_ITERATION) is the fallback when the step env is absent.
	count_raw="${REVIEW_CONVERGENCE_AUTOFIX_COUNT:-}"
	if [[ "${count_raw}" =~ ^[0-9]{1,6}$ ]]; then
		REVIEW_CONVERGENCE_ROUND="$((10#${count_raw} + 1))"
	else
		REVIEW_CONVERGENCE_ROUND="${ITERATION}"
	fi
	# Issue #10856: NIT-only findings and pass-1 support. Default on; "false"
	# (or 0/no/off) restores the rule before the feature for that part.
	local nit_raw pass1_raw
	nit_raw="$(printf '%s' "${REVIEW_CONVERGENCE_NIT_ADVISORY_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${nit_raw}" in
		0|false|no|off)
			REVIEW_CONVERGENCE_NIT_ON=0
			;;
		*)
			REVIEW_CONVERGENCE_NIT_ON=1
			;;
	esac
	pass1_raw="$(printf '%s' "${REVIEW_CONVERGENCE_PASS1_SUPPORT_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${pass1_raw}" in
		0|false|no|off)
			REVIEW_CONVERGENCE_PASS1_ON=0
			;;
		*)
			REVIEW_CONVERGENCE_PASS1_ON=1
			;;
	esac
	# on | off | unavailable; set by review_convergence_classify.
	REVIEW_CONVERGENCE_PASS1_STATE="off"
	REVIEW_CONVERGENCE_ADVISORY_FILE="${REVIEW_CONVERGENCE_ADVISORY_FILE:-${RUNTIME_DIR}/review_convergence_advisory.txt}"
	REVIEWER_BUNDLE_FILE="${REVIEWER_BUNDLE_FILE:-${RUNTIME_DIR}/reviewer_bundle.txt}"
	REVIEWER_BUNDLE_PASS1_FILE="${REVIEWER_BUNDLE_PASS1_FILE:-${RUNTIME_DIR}/reviewer_bundle_pass1.txt}"
}

review_convergence_log()
{
	local blocking="$1" advisory="$2" applied="$3" reason="$4" outcome="continue"
	# Issue #10856: optional; the NIT-only subset of advisory (default 0).
	local advisory_nit="${5:-0}"
	# A failed classification applied nothing and every finding still blocks,
	# so it never reports an approval.
	if [ "${blocking}" = "0" ] && [ "${reason}" != "error" ]; then
		outcome="approve"
	fi
	# The two issue #10856 fields are appended after reason=; the fields
	# before them keep their order.
	printf 'REVIEW_CONVERGENCE pr=%s round=%s blocking=%s advisory_lone=%s outcome=%s applied=%s reason=%s advisory_nit=%s pass1_support=%s\n' \
		"${PR_NUMBER}" "${REVIEW_CONVERGENCE_ROUND}" "${blocking}" "${advisory}" "${outcome}" "${applied}" "${reason}" \
		"${advisory_nit}" "${REVIEW_CONVERGENCE_PASS1_STATE:-off}" >&2
}

review_convergence_classify()
{
	if [ "${REVIEW_CONVERGENCE_ON}" != "1" ]; then
		return 0
	fi
	local conv_tmp_dir bundle_in floor_in issues_in force_reason="" stats_line
	local conv_blocking conv_advisory conv_applied conv_reason
	mkdir -p "$(dirname "${REVIEW_CONVERGENCE_ADVISORY_FILE}")"
	: > "${REVIEW_CONVERGENCE_ADVISORY_FILE}"
	bundle_in="${REVIEWER_BUNDLE_FILE}"
	floor_in="${FLOOR_TAGS_FILE}"
	issues_in="${REVIEW_ISSUES_FILE}"
	# A missing input never relaxes the rule: findings stay blocking.
	if [ ! -f "${bundle_in}" ] || [ ! -r "${bundle_in}" ]; then
		bundle_in="/dev/null"
		force_reason="input_unavailable"
	fi
	if [ ! -f "${floor_in}" ] || [ ! -r "${floor_in}" ]; then
		floor_in="/dev/null"
		force_reason="input_unavailable"
	fi
	# Issue #10856: scripts/review_apply_fixes.sh writes this marker when the
	# floor-rules helper failed or was not found, so the empty floor_tags.txt
	# it leaves behind is not read as a clean scan with no critical tags.
	if [ -e "${FLOOR_TAGS_FILE}.failed" ]; then
		force_reason="input_unavailable"
	fi
	if [ ! -f "${issues_in}" ] || [ ! -r "${issues_in}" ]; then
		issues_in="/dev/null"
	fi
	# Issue #10856: pass-1 reviewer outputs (before cross-pollination). A
	# missing, unreadable or empty bundle keeps today's pass-2 count.
	local pass1_in="/dev/null"
	if [ "${REVIEW_CONVERGENCE_PASS1_ON:-0}" != "1" ]; then
		REVIEW_CONVERGENCE_PASS1_STATE="off"
	elif [ -f "${REVIEWER_BUNDLE_PASS1_FILE}" ] && [ -r "${REVIEWER_BUNDLE_PASS1_FILE}" ] && [ -s "${REVIEWER_BUNDLE_PASS1_FILE}" ]; then
		REVIEW_CONVERGENCE_PASS1_STATE="on"
		pass1_in="${REVIEWER_BUNDLE_PASS1_FILE}"
	else
		REVIEW_CONVERGENCE_PASS1_STATE="unavailable"
	fi
	local conv_nit conv_p1_state
	if ! conv_tmp_dir="$(mktemp -d)"; then
		review_convergence_log 0 0 0 error
		return 0
	fi
	if ! gawk -v apply_round="${REVIEW_CONVERGENCE_ROUND}" -v from_round="${REVIEW_CONVERGENCE_FROM}" \
		-v min_reviewers="${REVIEW_CONVERGENCE_MIN}" -v tolerance=3 -v force_reason="${force_reason}" \
		-v docs_on="${REVIEW_CONVERGENCE_DOCS_ON}" \
		-v nit_on="${REVIEW_CONVERGENCE_NIT_ON:-0}" -v p1_state="${REVIEW_CONVERGENCE_PASS1_STATE}" \
		-v adv_out="${conv_tmp_dir}/advisory.tsv" -v stats_out="${conv_tmp_dir}/stats.txt" '
		function trim(s) {
			sub(/^[[:space:]]+/, "", s)
			sub(/[[:space:]]+$/, "", s)
			return s
		}
		function norm_path(p) {
			p = trim(p)
			gsub(/[`"\047]/, "", p)
			sub(/^\.\//, "", p)
			return p
		}
		function norm_text(s) {
			s = tolower(s)
			gsub(/[[:space:]]+/, " ", s)
			return trim(s)
		}
		function clean_field(s, maxlen) {
			gsub(/[[:cntrl:]]/, " ", s)
			gsub(/[`@<>]/, "", s)
			gsub(/[[:space:]]+/, " ", s)
			s = trim(s)
			if (maxlen > 0 && length(s) > maxlen) {
				s = substr(s, 1, maxlen)
				# Never leave a cut UTF-8 sequence at the end.
				sub(/[\300-\377][\200-\277]*$/, "", s)
			}
			return s
		}
		function clean_name(s) {
			gsub(/[^A-Za-z0-9_.-]/, "", s)
			return s
		}
		function value_of(l) {
			return trim(substr(l, index(l, ":") + 1))
		}
		function evidence_text(e) {
			sub(/^[[:space:]]*[A-Za-z0-9_.-]+>[[:space:]]*/, "", e)
			e = trim(e)
			if (e ~ /^".*"$/) {
				e = substr(e, 2, length(e) - 2)
			}
			return e
		}
		# Issue #10856: pass1 = 1 for a section of the pass-1 bundle
		# (pass1_<slot>.txt). Pass-1 sections live under their own key, so
		# they never join the panel or the pass-2 support count.
		function section_open(path, pass1,    base, key, ikey) {
			base = path
			sub(/^.*\//, "", base)
			sub(/\.txt$/, "", base)
			key = base
			if (pass1) {
				sub(/^pass1_/, "", key)
			} else {
				sub(/^review_/, "", key)
			}
			if (key == "") {
				key = "unknown_reviewer"
			}
			ikey = pass1 ? ("p1" SUBSEP key) : key
			if (!(ikey in sec_index)) {
				nsec++
				sec_index[ikey] = nsec
				sec_name[nsec] = key
				sec_full[nsec] = base
				sec_p1[nsec] = pass1 ? 1 : 0
				sec_text[nsec] = ""
				sec_nonempty[nsec] = 0
				# Finding blocks (issue #10856): block 0 is the text before
				# the first `File:` / `Requirement:` line.
				cur_blk[nsec] = 0
				blk_sev[nsec, 0] = ""
				blk_text[nsec, 0] = ""
				# A section whose every non-empty line is a reviewer failure
				# or skip notice is not a reviewer that took part in the
				# round. scripts/review_run_reviewers.sh writes these into
				# the output file as `Reviewer <model> failed after ...`,
				# `Reviewer slot <model> skipped after ...`,
				# `... skipped because ...` (budget, circuit breaker, PR
				# closed), `... skipped: ...` / `... failed: ...` (pool and
				# ChatGPT slots), `... failed on ...` and
				# `... stopped because ...`.
				sec_failed_only[nsec] = 1
				nanc[nsec] = 0
				pending_file[nsec] = ""
				pending_ref[nsec] = 0
				pending_path[nsec] = 0
			}
			cur = sec_index[ikey]
		}
		# Range anchor: a reference such as `lines 1020-1060` supports a
		# finding whose LINES overlap it (within the tolerance), not only one
		# that contains an endpoint.
		function add_anchor(s, f, ln, ln_hi,    t) {
			f = norm_path(f)
			if (f == "" || ln == "") {
				return
			}
			ln = ln + 0
			ln_hi = (ln_hi == "") ? ln : ln_hi + 0
			if (ln_hi < ln) {
				t = ln
				ln = ln_hi
				ln_hi = t
			}
			nanc[s]++
			anc_file[s, nanc[s]] = f
			anc_line[s, nanc[s]] = ln
			anc_hi[s, nanc[s]] = ln_hi
			anc_blk[s, nanc[s]] = cur_blk[s]
		}
		function add_ref_anchors(s, ref,    nref, rm) {
			nref = 0
			while (nref < 20 && match(ref, /([0-9]+)([[:space:]]*-[[:space:]]*([0-9]+))?/, rm)) {
				add_anchor(s, pending_file[s], rm[1], rm[3])
				ref = substr(ref, RSTART + RLENGTH)
				nref++
			}
		}
		function is_label_line(lw) {
			return (lw ~ /^[[:space:]]*(file|line|line or code reference|code|problem|why it fails at runtime|severity|issue_confidence)[[:space:]]*:/)
		}
		function live_section(s) {
			return (sec_nonempty[s] && !sec_failed_only[s])
		}
		# Same anchor shapes as review_parse_consolidator.sh emit_anchor
		# (path:line, and a FILE: line followed by a LINE: line); path:line is
		# also accepted mid-line, which can only add support (toward blocking).
		# The shape the reviewer template asks for (scripts/review_run_reviewers.sh:
		# `File: <path>` then `Line or code reference: <ref>`, or `Code: <ref>`,
		# as scripts/review_floor_rules.sh reads it) anchors every integer or
		# `N-M` range in the reference (at most 20); a range supports any LINES
		# it overlaps within the tolerance. A stray number can only add support (toward
		# blocking); a reference with no number adds no anchor and falls back to
		# the EVIDENCE quote match.
		# Like scripts/review_floor_rules.sh, a backticked or quoted `File:`
		# value, a value with trailing text (`File: a.sh (fn)`), an empty
		# `File:` label with the path on the next line, and an empty
		# `Line or code reference:` / `Code:` label with the reference on the
		# next line are all accepted; each can only add support.
		function scan_content_line(s, line,    rest, hit, f, l, ref, lw, fl, sv, sev_val) {
			if (line ~ /[^[:space:]]/) {
				sec_nonempty[s] = 1
				if (line !~ /^[[:space:]]*Reviewer (slot )?[^[:space:]()]+( \([^)]*\))? (failed|skipped|stopped)([[:space:]]+(after|because|on)[[:space:]]|:[[:space:]]|[[:space:]]+—)/) {
					sec_failed_only[s] = 0
				}
			}
			sec_text[s] = sec_text[s] " " norm_text(line)
			# Issue #10856: a `File:` line (finding) or `Requirement:` line
			# (TASK_GAP) starts a new finding block, as
			# scripts/review_floor_rules.sh delimits them. The block severity
			# is NIT only when every SEVERITY line in it says NIT; any other
			# value sticks as OTHER, so a parsing slip can only keep a finding
			# blocking.
			lw = tolower(line)
			if (lw ~ /^[[:space:]]*[-*_[:space:]]*(file|requirement)[*_]*[[:space:]]*:/) {
				cur_blk[s]++
				blk_sev[s, cur_blk[s]] = ""
				blk_text[s, cur_blk[s]] = ""
			}
			blk_text[s, cur_blk[s]] = blk_text[s, cur_blk[s]] " " norm_text(line)
			if (match(lw, /^[[:space:]]*[-*_[:space:]]*severity[*_]*[[:space:]]*:[*_`[:space:]]*(.*)$/, sv)) {
				sev_val = toupper(trim(sv[1]))
				if (blk_sev[s, cur_blk[s]] != "OTHER") {
					blk_sev[s, cur_blk[s]] = (sev_val ~ /^NIT([^A-Z]|$)/ && sev_val !~ /BLOCKER|MAJOR|CRITICAL|HIGH/) ? "NIT" : "OTHER"
				}
			}
			rest = line
			gsub(/[`"\047]/, " ", rest)
			fl = rest
			lw = tolower(line)
			while (match(rest, /([A-Za-z0-9_./-]+\.[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*):([0-9]+)([[:space:]]*-[[:space:]]*([0-9]+))?/, hit)) {
				add_anchor(s, hit[1], hit[3], hit[5])
				rest = substr(rest, RSTART + RLENGTH)
			}
			if (lw ~ /^[[:space:]]*file:/) {
				pending_file[s] = ""
				pending_ref[s] = 0
				pending_path[s] = 0
				if (match(fl, /^[[:space:]]*[Ff][Ii][Ll][Ee]:[[:space:]]*([A-Za-z0-9_./-]+\.[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*)/, f)) {
					pending_file[s] = f[1]
				} else if (fl ~ /^[[:space:]]*[Ff][Ii][Ll][Ee]:[[:space:]]*$/) {
					pending_path[s] = 1
				}
				return
			}
			if (pending_path[s] && line ~ /[^[:space:]]/) {
				pending_path[s] = 0
				if (!is_label_line(lw) && match(fl, /^[[:space:]]*([A-Za-z0-9_./-]+\.[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*)/, f)) {
					pending_file[s] = f[1]
					return
				}
			}
			if (pending_file[s] != "" && match(line, /^[[:space:]]*[Ll][Ii][Nn][Ee]:[[:space:]]*([0-9]+)/, l)) {
				add_anchor(s, pending_file[s], l[1])
				pending_file[s] = ""
				return
			}
			if (pending_file[s] != "" && lw ~ /^[[:space:]]*(line or code reference|code)[[:space:]]*:/) {
				ref = substr(line, index(line, ":") + 1)
				if (ref ~ /^[[:space:]]*$/) {
					# Empty label: the reference is on the next non-empty line.
					pending_ref[s] = 1
					return
				}
				add_ref_anchors(s, ref)
				pending_file[s] = ""
				return
			}
			if (pending_ref[s] && line ~ /[^[:space:]]/) {
				pending_ref[s] = 0
				if (!is_label_line(lw)) {
					add_ref_anchors(s, line)
				}
				pending_file[s] = ""
				return
			}
			if (pending_file[s] != "" && !pending_ref[s] && line ~ /^[[:space:]]*$/) {
				pending_file[s] = ""
			}
		}
		function prepare(    s) {
			if (prepared) {
				return
			}
			prepared = 1
			panel = 0
			p1_live = 0
			for (s = 1; s <= nsec; s++) {
				if (sec_p1[s]) {
					if (live_section(s)) {
						p1_live++
					}
					continue
				}
				p1_of[s] = 0
				if (("p1" SUBSEP sec_name[s]) in sec_index) {
					p1_of[s] = sec_index["p1" SUBSEP sec_name[s]]
				}
				if (live_section(s)) {
					panel++
				}
			}
			# Issue #10856: the pass-1 filter needs at least one live pass-1
			# section; otherwise the pass-2 count applies as before.
			if (p1_state == "on" && p1_live == 0) {
				p1_state = "unavailable"
			}
			p1_active = (p1_state == "on")
			applied = 0
			# Documentation paths only, in a round below from_round.
			docs_applied = 0
			if (force_reason != "") {
				reason = force_reason
			} else if (apply_round + 0 < from_round + 0) {
				reason = "disabled_round"
				if (docs_on + 0 == 1 && panel >= min_reviewers + 1) {
					docs_applied = 1
				}
			} else if (panel < min_reviewers + 1) {
				reason = "panel_too_small"
			} else {
				applied = 1
				reason = "applied"
			}
		}
		# Documentation paths the round-1 rule covers. Instruction and prompt
		# files (CLAUDE.md, agents.md, codex.md, prompts/) change behaviour and
		# are not in this list.
		function is_doc_path(f) {
			return (f ~ /^(changelog\.d|agents\.d|docs)\// || f == "README.md")
		}
		function emit_plain(    i) {
			for (i = 1; i <= nb; i++) {
				print blk[i]
			}
		}
		function emit_rewritten(new_cls, extra,    i, l, done) {
			done = 0
			for (i = 1; i <= nb; i++) {
				l = blk[i]
				if (l ~ /^CONVERGENCE_(PRIOR_CLASSIFICATION|REVIEWERS|ROUND):/) {
					continue
				}
				if (l ~ /^CLASSIFICATION:/) {
					if (!done) {
						print "CLASSIFICATION: " new_cls
						if (extra != "") {
							printf "%s", extra
						}
						done = 1
					}
					continue
				}
				if (i == nb && !done) {
					print "CLASSIFICATION: " new_cls
					if (extra != "") {
						printf "%s", extra
					}
					done = 1
				}
				print l
			}
		}
		# Issue #10856: shared match routine for pass-1 and pass-2 sections:
		# an anchor on FILE within the tolerance of LINES, else an EVIDENCE
		# quote of 24 or more characters. Sets conv_nit_ok to 1 only when
		# every matched anchor (or, without an anchor, every matched quote)
		# sits in a finding block whose severity is NIT; an anchor before the
		# first block, a block with no severity and a quote found only across
		# blocks are not NIT. A matched EVIDENCE quote (24 or more characters)
		# that also sits in a non-NIT block of the section, or before its
		# first block, is ambiguous: it still counts as support but never
		# makes the section NIT (both the anchor and the quote path).
		# It also sets conv_m_lo / conv_m_hi to the span of the matched
		# anchors, or, on the quote path, of the same-file anchors of every
		# finding block that holds a matched quote ("" when none), so the
		# FLOOR_CRITICAL_KEYWORD check can widen to the full reviewer range.
		function conv_section_supports(s, file, has_range, lo, hi, nev, ev,    k, q, b, matched, nit_ok, found_nit, qb, qk) {
			matched = 0
			nit_ok = 1
			conv_m_lo = ""
			conv_m_hi = ""
			if (has_range && file != "") {
				for (k = 1; k <= nanc[s]; k++) {
					if (anc_file[s, k] == file && anc_line[s, k] <= hi + tolerance && anc_hi[s, k] >= lo - tolerance) {
						matched = 1
						if (conv_m_lo == "" || anc_line[s, k] < conv_m_lo) {
							conv_m_lo = anc_line[s, k]
						}
						if (conv_m_hi == "" || anc_hi[s, k] > conv_m_hi) {
							conv_m_hi = anc_hi[s, k]
						}
						b = anc_blk[s, k]
						if (b < 1 || blk_sev[s, b] != "NIT") {
							nit_ok = 0
						}
					}
				}
			}
			if (!matched) {
				for (k = 1; k <= nev; k++) {
					q = norm_text(evidence_text(ev[k]))
					if (length(q) >= 24 && index(sec_text[s], q) > 0) {
						matched = 1
						found_nit = 0
						for (b = 1; b <= cur_blk[s]; b++) {
							if (blk_sev[s, b] == "NIT" && index(blk_text[s, b], q) > 0) {
								found_nit = 1
								break
							}
						}
						if (!found_nit) {
							nit_ok = 0
						}
						# The same-file anchors of the quoted block widen the
						# floor window too (fail closed): a FLOOR_CRITICAL_KEYWORD
						# tag at the line a quote-backed reviewer cited still exempts.
						for (qb = 0; qb <= cur_blk[s]; qb++) {
							if (index(blk_text[s, qb], q) == 0) {
								continue
							}
							for (qk = 1; qk <= nanc[s]; qk++) {
								if (anc_blk[s, qk] == qb && anc_file[s, qk] == file) {
									if (conv_m_lo == "" || anc_line[s, qk] < conv_m_lo) {
										conv_m_lo = anc_line[s, qk]
									}
									if (conv_m_hi == "" || anc_hi[s, qk] > conv_m_hi) {
										conv_m_hi = anc_hi[s, qk]
									}
								}
							}
						}
					}
				}
			}
			if (matched && nit_ok) {
				for (k = 1; k <= nev; k++) {
					q = norm_text(evidence_text(ev[k]))
					if (length(q) < 24 || index(sec_text[s], q) == 0) {
						continue
					}
					for (b = 0; b <= cur_blk[s]; b++) {
						if (blk_sev[s, b] != "NIT" && index(blk_text[s, b], q) > 0) {
							nit_ok = 0
							break
						}
					}
				}
			}
			conv_nit_ok = (matched && nit_ok) ? 1 : 0
			return matched
		}
		function process_block(    i, l, cls, cls_l, prior, p, has_round, file, lines, lens, sev, in_ev, nev, ev, r, lo, hi, t, has_range, s, k, q, sup, cnt, reviewers, exempt, ulens, eff, summary, extra, nit2, nit_all, any_sup, counts, nit_only, demote, wlo, whi, nit_exempt, p1_dropped) {
			cls = ""
			prior = ""
			has_round = 0
			file = ""
			lines = ""
			lens = ""
			sev = ""
			in_ev = 0
			nev = 0
			for (i = 2; i < nb; i++) {
				l = blk[i]
				if (in_ev) {
					if (l ~ /^  /) {
						t = substr(l, 3)
						sub(/^UNTRUSTED_DATA:[[:space:]]?/, "", t)
						nev++
						ev[nev] = t
						continue
					}
					in_ev = 0
				}
				if (l ~ /^EVIDENCE:[[:space:]]*$/) {
					in_ev = 1
				} else if (l ~ /^FILE:/) {
					file = norm_path(value_of(l))
				} else if (l ~ /^LINES:/) {
					lines = value_of(l)
				} else if (l ~ /^LENS:/) {
					lens = value_of(l)
				} else if (l ~ /^SEVERITY:/) {
					sev = value_of(l)
				} else if (l ~ /^CLASSIFICATION:/) {
					cls = value_of(l)
				} else if (l ~ /^CONVERGENCE_PRIOR_CLASSIFICATION:/) {
					prior = value_of(l)
				} else if (l ~ /^CONVERGENCE_ROUND:/) {
					has_round = 1
				}
			}
			cls_l = tolower(cls)
			eff = cls_l
			# A model-written advisory-lone is never trusted: re-evaluate it.
			if (cls_l == "advisory-lone") {
				eff = "unclassified"
				p = tolower(prior)
				if (has_round && (p == "must-fix" || p == "nice-to-have" || p == "unclassified")) {
					eff = p
				}
			}
			if (!(eff == "" || eff == "must-fix" || eff == "nice-to-have" || eff == "unclassified")) {
				emit_plain()
				return
			}
			has_range = 0
			if (match(lines, /^([0-9]+)([[:space:]]*-[[:space:]]*([0-9]+))?/, r)) {
				lo = r[1] + 0
				hi = (r[3] != "") ? r[3] + 0 : lo
				if (hi < lo) {
					t = lo
					lo = hi
					hi = t
				}
				has_range = 1
			}
			cnt = 0
			reviewers = ""
			exempt = 0
			rule_on = (applied || (docs_applied && is_doc_path(file)))
			nit_all = 1
			any_sup = 0
			p1_dropped = 0
			wlo = lo
			whi = hi
			if (rule_on) {
				for (s = 1; s <= nsec; s++) {
					sup[s] = 0
					nit2[s] = 0
					if (sec_p1[s] || !live_section(s)) {
						continue
					}
					sup[s] = conv_section_supports(s, file, has_range, lo, hi, nev, ev)
					nit2[s] = conv_nit_ok
					if (sup[s] && conv_m_lo != "") {
						if (conv_m_lo + 0 < wlo) {
							wlo = conv_m_lo + 0
						}
						if (conv_m_hi + 0 > whi) {
							whi = conv_m_hi + 0
						}
					}
				}
				# Every reviewer section whose own file supports the finding
				# counts, whether or not FLAGGED_BY names it: the count comes
				# from the per-reviewer files, so an incomplete model
				# attribution never demotes a finding (safe direction), and a
				# FLAGGED_BY name without file support never adds one.
				# Issue #10856: with pass-1 support on, a reviewer whose live
				# pass-1 section does not support the finding (a pass-2 echo of
				# a peer) is not counted; a reviewer with no live pass-1
				# section keeps its pass-2 support. Every pass-2 supporter is
				# still listed in reviewers.
				for (s = 1; s <= nsec; s++) {
					if (!sup[s]) {
						continue
					}
					any_sup = 1
					reviewers = reviewers (reviewers == "" ? "" : ",") clean_name(sec_name[s])
					if (!nit2[s]) {
						nit_all = 0
					}
					counts = 1
					p = p1_active ? p1_of[s] : 0
					if (p > 0 && live_section(p)) {
						if (conv_section_supports(p, file, has_range, lo, hi, nev, ev)) {
							if (!conv_nit_ok) {
								nit_all = 0
							}
						} else {
							counts = 0
							p1_dropped = 1
						}
					}
					if (counts) {
						cnt++
					}
				}
				# Security lenses (lens 1 and lens 9) always block. LENS is
				# model-written and passed through verbatim, so match by keyword,
				# case-insensitively; an empty or UNKNOWN_LENS lens cannot be
				# shown to be non-security and also keeps blocking.
				ulens = toupper(trim(lens))
				if (ulens ~ /SECURITY|TRUST-BOUNDARY|IMPLICIT-EXECUTION/ || ulens == "" || ulens == "UNKNOWN_LENS" || file == "") {
					exempt = 1
				}
				for (k = 1; !exempt && k <= ncrit; k++) {
					if (crit_file[k] == file && (!has_range || (crit_line[k] >= lo - tolerance && crit_line[k] <= hi + tolerance))) {
						exempt = 1
					}
				}
			}
			if (reviewers == "") {
				reviewers = "none"
			}
			# Issue #10856: a finding every supporting reviewer rated only NIT
			# is advisory too (same advisory-lone path), with every exemption
			# above unchanged.
			nit_only = (any_sup && nit_all)
			# The floor helper stores only the first line of a cited range,
			# so a consolidator that narrows the range can move LINES away
			# from the tag. For the NIT-only branch, a FLOOR_CRITICAL_KEYWORD
			# tag anywhere in the range of a matched supporting anchor (within the
			# tolerance) also exempts the finding (fail closed).
			nit_exempt = exempt
			for (k = 1; rule_on && !nit_exempt && has_range && k <= ncrit; k++) {
				if (crit_file[k] == file && crit_line[k] >= wlo - tolerance && crit_line[k] <= whi + tolerance) {
					nit_exempt = 1
				}
			}
			demote = 0
			# The quorum branch also honours the widened window when the
			# finding is NIT-only or the pass-1 filter dropped a supporter:
			# a floor-tagged finding two pass-2 reviewers raised is never
			# demoted just because pass-1 filtering lowered cnt. With both
			# #10856 switches off neither holds, so the earlier LINES-only
			# window applies unchanged.
			if (rule_on && cnt < min_reviewers + 0 && !exempt && !(nit_exempt && ((nit_on + 0 == 1 && nit_only) || p1_dropped))) {
				demote = 1
			} else if (rule_on && !nit_exempt && nit_on + 0 == 1 && nit_only) {
				demote = 1
			}
			# advisory_nit counts every demoted NIT-only finding, whichever
			# branch demoted it, so it stays the NIT-only subset of
			# advisory_lone.
			if (demote && nit_on + 0 == 1 && nit_only) {
				nit_advisory++
			}
			if (demote) {
				advisory++
				if (!applied) {
					docs_demoted++
				}
				if (eff == "") {
					eff = "unclassified"
				}
				extra = "CONVERGENCE_PRIOR_CLASSIFICATION: " eff "\nCONVERGENCE_REVIEWERS: " reviewers "\nCONVERGENCE_ROUND: " apply_round "\n"
				emit_rewritten("advisory-lone", extra)
				summary = (nev > 0) ? clean_field(evidence_text(ev[1]), 200) : ""
				if (summary == "") {
					summary = "no summary"
				}
				printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\n", clean_field(block_id, 80), clean_field(file ":" (lines == "" ? "unknown" : lines), 300), clean_field(lens == "" ? "UNKNOWN_LENS" : lens, 80), clean_field(sev == "" ? "unknown" : sev, 20), reviewers, apply_round, summary > adv_out
				return
			}
			blocking++
			if (cls_l == "advisory-lone") {
				emit_rewritten(eff == "" ? "unclassified" : eff, "")
			} else {
				emit_plain()
			}
		}
		BEGIN {
			nsec = 0
			ncrit = 0
			cur = 0
			in_content = 0
			blocking = 0
			advisory = 0
			nit_advisory = 0
			in_block = 0
			nb = 0
			printf "" > adv_out
		}
		# Issue #10856: each bundle starts with no open section, so an
		# unterminated pass-2 section can never swallow the pass-1 bundle.
		FNR == 1 && (ARGIND == 1 || ARGIND == 2) {
			cur = 0
			in_content = 0
			has_bytes = 0
		}
		# ARGIND 1: reviewer bundle (pass 2); ARGIND 2: pass-1 bundle
		# (issue #10856; /dev/null when unavailable).
		ARGIND == 1 || ARGIND == 2 {
			line = $0
			sub(/\r$/, "", line)
			if (in_content) {
				if (bytes_limit >= 0) {
					consumed += length($0) + 1
					scan_content_line(cur, line)
					if (consumed >= bytes_limit) {
						in_content = 0
					}
					next
				}
				if (line == "CONTENT_END") {
					in_content = 0
					next
				}
				scan_content_line(cur, line)
				next
			}
			if (match(line, /^FILE_PATH:[[:space:]]*(.+)$/, fm)) {
				section_open(trim(fm[1]), ARGIND == 2)
				has_bytes = 0
				next
			}
			if (cur > 0 && match(line, /^BYTES:[[:space:]]*([0-9]+)[[:space:]]*$/, bm)) {
				pending_bytes = bm[1] + 0
				has_bytes = 1
				next
			}
			# BYTES bounds the content, so reviewer text cannot forge a
			# CONTENT_END / FILE_PATH pair and add a fake reviewer section.
			if (cur > 0 && line == "CONTENT_START") {
				in_content = 1
				consumed = 0
				bytes_limit = has_bytes ? pending_bytes : -1
				has_bytes = 0
				if (bytes_limit == 0) {
					in_content = 0
				}
			}
			next
		}
		ARGIND == 3 {
			split($0, fr, "\t")
			if (fr[2] !~ /FLOOR_CRITICAL_KEYWORD:/) {
				next
			}
			if (!match(trim(fr[1]), /^(.+):([0-9]+)$/, am)) {
				next
			}
			ncrit++
			crit_file[ncrit] = norm_path(am[1])
			crit_line[ncrit] = am[2] + 0
			next
		}
		ARGIND == 4 {
			prepare()
			line = $0
			if (match(line, /^=== ISSUE[[:space:]]+(.+)[[:space:]]+===$/, im)) {
				if (in_block) {
					emit_plain()
				}
				in_block = 1
				block_id = trim(im[1])
				nb = 0
				blk[++nb] = line
				next
			}
			if (in_block) {
				blk[++nb] = line
				if (line ~ /^=== END ISSUE[[:space:]]+/) {
					process_block()
					in_block = 0
					nb = 0
				}
				next
			}
			print line
		}
		END {
			prepare()
			if (in_block) {
				emit_plain()
			}
			# A round below from_round keeps reason=disabled_round unless the
			# documentation rule demoted a finding.
			if (docs_demoted > 0) {
				reason = "docs_only"
			}
			printf "blocking=%d advisory=%d applied=%d reason=%s panel=%d nit=%d p1=%s\n", blocking, advisory, applied, reason, panel, nit_advisory, p1_state > stats_out
		}
	' "${bundle_in}" "${pass1_in}" "${floor_in}" "${issues_in}" > "${conv_tmp_dir}/issues.txt"; then
		printf '::warning::review convergence step failed; review_issues.txt left unchanged\n' >&2
		rm -rf "${conv_tmp_dir}"
		review_convergence_log 0 0 0 error
		return 0
	fi
	stats_line="$(cat "${conv_tmp_dir}/stats.txt" 2>/dev/null || true)"
	conv_blocking="$(printf '%s' "${stats_line}" | sed -n 's/.*blocking=\([0-9]*\).*/\1/p')"
	conv_advisory="$(printf '%s' "${stats_line}" | sed -n 's/.*advisory=\([0-9]*\).*/\1/p')"
	conv_applied="$(printf '%s' "${stats_line}" | sed -n 's/.*applied=\([01]\).*/\1/p')"
	conv_reason="$(printf '%s' "${stats_line}" | sed -n 's/.*reason=\([a-z_]*\).*/\1/p')"
	# Issue #10856: stats names chosen so the extractors above never match them.
	conv_nit="$(printf '%s' "${stats_line}" | sed -n 's/.* nit=\([0-9]*\).*/\1/p')"
	conv_p1_state="$(printf '%s' "${stats_line}" | sed -n 's/.* p1=\([a-z]*\).*/\1/p')"
	if [ -z "${conv_blocking}" ] || [ -z "${conv_advisory}" ] || [ -z "${conv_applied}" ] || [ -z "${conv_reason}" ] \
		|| [ -z "${conv_nit}" ] || [ -z "${conv_p1_state}" ]; then
		rm -rf "${conv_tmp_dir}"
		review_convergence_log 0 0 0 error
		return 0
	fi
	case "${conv_p1_state}" in
		on|off|unavailable)
			REVIEW_CONVERGENCE_PASS1_STATE="${conv_p1_state}"
			;;
	esac
	if [ "${issues_in}" != "/dev/null" ]; then
		mv "${conv_tmp_dir}/issues.txt" "${REVIEW_ISSUES_FILE}"
	fi
	mv "${conv_tmp_dir}/advisory.tsv" "${REVIEW_CONVERGENCE_ADVISORY_FILE}"
	rm -rf "${conv_tmp_dir}"
	review_convergence_log "${conv_blocking}" "${conv_advisory}" "${conv_applied}" "${conv_reason}" "${conv_nit}"
	return 0
}

# Turns each advisory-lone ISSUE block the convergence step listed into an
# `=== ADVISORY ISSUE <id> ===` stub without CURRENT_CODE or
# SUGGESTED_APPROACH, so the editor has nothing to act on. Runs after the
# ledger's residual rewrite: an accepted-residual RESIDUAL stub wins.
review_convergence_stub_advisory_blocks()
{
	if [ "${REVIEW_CONVERGENCE_ON:-0}" != "1" ] || [ ! -s "${REVIEW_CONVERGENCE_ADVISORY_FILE}" ] || [ ! -f "${REVIEW_ISSUES_FILE}" ]; then
		return 0
	fi
	local stub_tmp
	if ! stub_tmp="$(mktemp)"; then
		return 0
	fi
	if gawk -v adv_file="${REVIEW_CONVERGENCE_ADVISORY_FILE}" '
		function trim(s) {
			sub(/^[[:space:]]+/, "", s)
			sub(/[[:space:]]+$/, "", s)
			return s
		}
		function flush_block(    i, l, cls, out, conv_out) {
			cls = ""
			out = ""
			conv_out = ""
			for (i = 2; i < nb; i++) {
				l = blk[i]
				if (l ~ /^(FILE|LINES|LENS|SEVERITY|FLAGGED_BY):/) {
					out = out l "\n"
				} else if (l ~ /^CONVERGENCE_(PRIOR_CLASSIFICATION|REVIEWERS|ROUND):/) {
					conv_out = conv_out l "\n"
				} else if (l ~ /^CLASSIFICATION:/) {
					cls = trim(substr(l, index(l, ":") + 1))
				}
			}
			if (cls != "advisory-lone" || !(block_id in summary)) {
				for (i = 1; i <= nb; i++) {
					print blk[i]
				}
				return
			}
			print "=== ADVISORY ISSUE " block_id " ==="
			printf "%s", out
			print "CLASSIFICATION: advisory-lone"
			printf "%s", conv_out
			print "SUMMARY: " summary[block_id]
			print "=== END ADVISORY ISSUE " block_id " ==="
		}
		BEGIN {
			while ((getline row < adv_file) > 0) {
				split(row, f, "\t")
				if (f[1] != "") {
					summary[f[1]] = f[7]
				}
			}
			close(adv_file)
			in_block = 0
			nb = 0
		}
		{
			line = $0
			if (match(line, /^=== ISSUE[[:space:]]+(.+)[[:space:]]+===$/, m)) {
				if (in_block) {
					for (i = 1; i <= nb; i++) {
						print blk[i]
					}
				}
				in_block = 1
				block_id = trim(m[1])
				nb = 0
				blk[++nb] = line
				next
			}
			if (in_block) {
				blk[++nb] = line
				if (line ~ /^=== END ISSUE[[:space:]]+/) {
					flush_block()
					in_block = 0
					nb = 0
				}
				next
			}
			print line
		}
		END {
			if (in_block) {
				for (i = 1; i <= nb; i++) {
					print blk[i]
				}
			}
		}
	' "${REVIEW_ISSUES_FILE}" > "${stub_tmp}"; then
		mv "${stub_tmp}" "${REVIEW_ISSUES_FILE}"
	else
		printf '::warning::review convergence stub rewrite failed; review_issues.txt left unchanged\n' >&2
		rm -f "${stub_tmp}"
	fi
	return 0
}

# Issue #10057: consumer protected-path rule, copied verbatim from the
# unstage guard in scripts/review_commit_changes.sh. A parity test keeps the
# two copies identical.
REVIEW_UNREACHABLE_PROTECTED_PREFIX_RE='^(prompts/|\.github/scripts/|\.github/prompts/|ai-memory/|\.codex-workflow-src/|\.codex-workflow-src-main/)'

ledger_support_file()
{
	local support_name="$1"
	local support_dir
	for support_dir in "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" "${SUPPORT_SCRIPTS_DIR:-}"; do
		if [ -n "${support_dir}" ] && [ -f "${support_dir}/${support_name}" ]; then
			printf '%s' "${support_dir}/${support_name}"
			return 0
		fi
	done
	return 1
}

unreachable_path_candidate()
{
	local candidate_path="$1"
	[ -n "${candidate_path}" ] || return 1
	[ "${candidate_path}" != "unknown" ] || return 1
	[[ "${candidate_path}" =~ ^[A-Za-z0-9._][A-Za-z0-9._/-]*$ ]] || return 1
	[[ ! "${candidate_path}" =~ (^|/)\.\.(/|$) ]] || return 1
	[[ "${candidate_path}" != *//* ]] || return 1
	return 0
}

# Issue #10057: decide from the editor's own write rules which cited paths it
# cannot change in this PR. Writes "<path><TAB><reason>" per unreachable path.
# Any helper that is missing or fails leaves its paths reachable (today's
# behaviour): a path is never marked unreachable when the rule cannot decide.
classify_unreachable_paths()
{
	local paths_file="$1"
	local out_file="$2"
	local work_dir="$3"
	local raw_file="${work_dir}/unreachable_raw.tsv"
	local wg_helper="" wg_out="" wg_rc=0
	local ws_helper="" host_root="" reach_report="${work_dir}/editor_reachable.tsv"
	: > "${out_file}"
	: > "${raw_file}"
	if [ ! -s "${paths_file}" ]; then
		return 0
	fi
	# (a) write guard, phase review_editor (.git/**, and .github/workflows/**
	# unless ALLOW_WORKFLOW_EDITS=true). One batched call for every path.
	if wg_helper="$(ledger_support_file write_guard.sh)"; then
		set +e
		wg_out="$( (source "${wg_helper}" && write_guard_check review_editor "${paths_file}") 2>&1)"
		wg_rc=$?
		set -e
		if [ "${wg_rc}" -eq 1 ]; then
			printf '%s\n' "${wg_out}" \
				| sed -n -E 's/^WRITE_GUARD_BLOCK: phase=review_editor path=([A-Za-z0-9._/-]+) reason=(blocked_glob|conditional_blocked_glob)( .*)?$/\1\twrite_guard/p' \
				>> "${raw_file}" || true
		fi
	fi
	# (b) consumer protected paths, unstaged by review_commit_changes.sh.
	if [ "${IS_WORKFLOW_SOURCE_REPO:-false}" != "true" ]; then
		{ grep -E "${REVIEW_UNREACHABLE_PROTECTED_PREFIX_RE}" "${paths_file}" || true; } \
			| sed 's/$/\tconsumer_protected_path/' >> "${raw_file}"
	fi
	# (c) review sandbox admission (allowed() + frozen .claude/ inventory).
	if ws_helper="$(ledger_support_file review_untrusted_workspace.py)"; then
		host_root="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
		if PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${ws_helper}" editor-reachable "${host_root}" "${paths_file}" "${reach_report}"; then
			awk -F '\t' '$1 == "unreachable" && NF == 3 { print $3 "\t" $2 }' "${reach_report}" >> "${raw_file}"
		else
			review_log "pr=${PR_NUMBER} iteration=${ITERATION} unreachable_check=error helper=editor-reachable"
		fi
	fi
	awk -F '\t' 'NF >= 2 && $1 != "" && !seen[$1]++' "${raw_file}" > "${out_file}"
}

# Issue #10057: a finding that names a failing check on the PR head (as
# listed in PR_CHECK_RUNS_CONTEXT_FILE) is never unreachable. Writes the ids
# of review_issues blocks whose text names such a check.
collect_ci_exempt_blocks()
{
	local issues_file="$1"
	local context_file="$2"
	local out_file="$3"
	: > "${out_file}"
	if [ ! -s "${issues_file}" ] || [ -z "${context_file}" ] || [ ! -s "${context_file}" ]; then
		return 0
	fi
	gawk -v ctx="${context_file}" '
		function trim(s) {
			sub(/^[[:space:]]+/, "", s)
			sub(/[[:space:]]+$/, "", s)
			return s
		}
		BEGIN {
			while ((getline line < ctx) > 0) {
				if (match(line, /^failed\[([0-9]+)\]\.name: (.*)$/, m)) {
					names[m[1]] = trim(m[2])
				} else if (match(line, /^failed\[([0-9]+)\]\.conclusion: (.*)$/, m)) {
					conclusions[m[1]] = trim(m[2])
				}
			}
			close(ctx)
			for (i in names) {
				c = conclusions[i]
				if ((c == "failure" || c == "action_required" || c == "startup_failure" || c == "stale") && length(names[i]) >= 3) {
					failing[names[i]] = 1
				}
			}
			block = ""
		}
		{
			line = $0
			if (match(line, /^=== ISSUE[[:space:]]+(.+)[[:space:]]+===$/, m)) {
				block = trim(m[1])
				text = ""
				next
			}
			if (line ~ /^=== END ISSUE[[:space:]]+/) {
				if (block != "") {
					for (n in failing) {
						if (index(text, n) > 0) {
							print block
							break
						}
					}
				}
				block = ""
				next
			}
			if (block != "") {
				text = text "\n" line
			}
		}
	' "${issues_file}" > "${out_file}"
}

# Issue #10438: a block carrying the exact line `CHANGE_SITE: none` says the
# finding has no repository change site (for example it concerns only the PR
# title or description). Writes `<block_id>\t<summary>` for each such block;
# the summary is the first non-empty SUGGESTED_APPROACH line with tabs and
# control characters removed, capped at 200 characters. The line is matched
# anywhere in the block because review_reject_verify.sh may re-render unknown
# headers after its own field order.
collect_no_change_site_blocks()
{
	local issues_file="$1"
	local out_file="$2"
	# Issue #10680: optional; when given, `<block_id>\t<summary>` is written
	# there for every block (marked or not). Two arguments keep the output
	# exactly as before.
	local all_summaries_out="${3:-}"
	: > "${out_file}"
	if [ -n "${all_summaries_out}" ]; then
		: > "${all_summaries_out}"
	fi
	if [ ! -s "${issues_file}" ]; then
		return 0
	fi
	gawk -v all_out="${all_summaries_out}" '
		function trim(s) {
			sub(/^[[:space:]]+/, "", s)
			sub(/[[:space:]]+$/, "", s)
			return s
		}
		function clean(s) {
			gsub(/[[:cntrl:]]/, " ", s)
			s = trim(s)
			if (length(s) > 200) {
				s = substr(s, 1, 200)
			}
			return s
		}
		BEGIN {
			block = ""
		}
		{
			line = $0
			sub(/\r$/, "", line)
			if (match(line, /^=== ISSUE[[:space:]]+(.+)[[:space:]]+===$/, m)) {
				block = trim(m[1])
				marked = 0
				in_suggested = 0
				summary = ""
				next
			}
			if (line ~ /^=== END ISSUE[[:space:]]+/) {
				if (block != "" && marked) {
					printf "%s\t%s\n", block, summary
				}
				if (block != "" && all_out != "") {
					printf "%s\t%s\n", block, summary > all_out
				}
				block = ""
				next
			}
			if (block == "") {
				next
			}
			if (line == "CHANGE_SITE: none") {
				marked = 1
				in_suggested = 0
				next
			}
			if (match(line, /^[A-Z][A-Z_]*:[[:space:]]*(.*)$/, h)) {
				in_suggested = (line ~ /^SUGGESTED_APPROACH:/)
				if (in_suggested && summary == "" && trim(h[1]) != "") {
					summary = clean(h[1])
				}
				next
			}
			if (in_suggested && summary == "" && trim(line) != "") {
				summary = clean(line)
			}
		}
	' "${issues_file}" > "${out_file}"
}

# Issue #10057: the CI exemption above can only clear a finding when the
# check-runs context was actually collected. When the caller names a context
# file but it is missing, empty, or reports a collection failure, a finding
# that cites a failing head check cannot be told apart, so this round marks
# no new finding unreachable (fail toward reachable, like the path rules).
# Unset PR_CHECK_RUNS_CONTEXT_FILE (callers without the collector) and the
# "disabled" status keep the classification as before.
ci_context_undecidable()
{
	local context_file="$1"
	[ -n "${context_file}" ] || return 1
	[ -s "${context_file}" ] || return 0
	grep -Eq '^collection_status: (api_error|unavailable|writer_error)[[:space:]]*$' "${context_file}" 2>/dev/null
}

unreachable_lens_is_security()
{
	local lens_upper
	lens_upper="$(printf '%s' "$1" | tr '[:lower:]' '[:upper:]')"
	case "${lens_upper}" in
		SECURITY*|*IMPLICIT-EXECUTION*|*TRUST-BOUNDARY*)
			return 0
			;;
	esac
	[ "${2:-}" = "SECURITY" ]
}

# Issue #11993 (AUD-001): review_duplicate_parent_covered <issue_id> returns 0
# only when the finding is classified exactly `duplicate-of:<NNN>` and its
# parent (the `=== ISSUE NNN ===` block of this round) is unique, is not the
# finding itself, is not a duplicate itself (no chains), was already decided
# in this round, is not CI-exempt, and has its work carried elsewhere: its
# block stays in the editor input (NEW / PERSISTING / RESURGENT), it is a
# security unreachable finding kept in the input with a merge hold, or it is
# an unreachable finding with a `pending` or `#N` follow-up. A parent in the
# editor input classified `advisory-lone` or `non-actionable` is not worked and
# does not count. Any other case returns 1 and the duplicate keeps the
# follow-up path. On success duplicate_parent_block holds the parent's block id
# (digits only, as in the `=== ISSUE NNN ===` line).
review_duplicate_parent_covered()
{
	local rdp_issue="$1" rdp_class rdp_num rdp_parent rdp_parent_class rdp_parent_block rdp_status rdp_followup
	duplicate_parent_block=""
	rdp_class="$(printf '%s' "${CURRENT_CLASSIFICATION["${rdp_issue}"]:-}" | tr '[:upper:]' '[:lower:]')"
	[[ "${rdp_class}" =~ ^duplicate-of:([0-9]{1,6})$ ]] || return 1
	rdp_num="$((10#${BASH_REMATCH[1]}))"
	rdp_parent="${BLOCK_ISSUE_BY_NUMBER["${rdp_num}"]:-}"
	[ -n "${rdp_parent}" ] && [ "${rdp_parent}" != "__ambiguous__" ] && [ "${rdp_parent}" != "${rdp_issue}" ] || return 1
	rdp_parent_class="$(printf '%s' "${CURRENT_CLASSIFICATION["${rdp_parent}"]:-}" | tr '[:upper:]' '[:lower:]')"
	[[ "${rdp_parent_class}" != duplicate-of:* ]] || return 1
	[ -n "${SEEN_FINAL["${rdp_parent}"]:-}" ] || return 1
	rdp_parent_block="${CURRENT_BLOCK_ID["${rdp_parent}"]:-}"
	[ -n "${rdp_parent_block}" ] && [ -z "${CI_EXEMPT_BLOCK["${rdp_parent_block}"]:-}" ] || return 1
	rdp_status="${FINAL_STATUS["${rdp_parent}"]:-}"
	case "${rdp_status}" in
		NEW|PERSISTING|RESURGENT)
			# An advisory-lone parent becomes an ADVISORY stub after the loop
			# (review_convergence_stub_advisory_blocks) and a non-actionable
			# one is not worked, so neither carries the duplicate's concern.
			case "${rdp_parent_class}" in
				advisory-lone|non-actionable) return 1 ;;
			esac
			;;
		unreachable)
			rdp_followup="${FINAL_U_FOLLOWUP["${rdp_parent}"]:-}"
			if [ "${FINAL_U_SECURITY["${rdp_parent}"]:-false}" != "true" ] \
				&& [ "${rdp_followup}" != "pending" ] && [[ ! "${rdp_followup}" =~ ^#[1-9][0-9]{0,9}$ ]]; then
				return 1
			fi
			;;
		*)
			return 1
			;;
	esac
	# Keep the parent's own block id (digits only, zero padding kept) so the
	# note matches the `=== ISSUE NNN ===` id shown elsewhere.
	duplicate_parent_block="${rdp_parent_block}"
	return 0
}

RUNTIME_DIR="${RUNTIME_DIR:?RUNTIME_DIR is required}"
PR_NUMBER="${PR_NUMBER:-0}"
PR_NUMBER="${PR_NUMBER//[^0-9]/}"
: "${PR_NUMBER:=0}"
ITERATION_RAW="${AUTOFIX_ITERATION:-${ITERATION:-1}}"
if [[ ! "${ITERATION_RAW}" =~ ^[0-9]+$ ]] || [ "${ITERATION_RAW}" -lt 1 ]; then
	ITERATION=1
else
	ITERATION="${ITERATION_RAW}"
fi

REVIEW_ISSUES_FILE="${REVIEW_ISSUES_FILE:-${RUNTIME_DIR}/review_issues.txt}"
REVIEW_LEDGER_ENABLED="${REVIEW_LEDGER_ENABLED:-1}"
REVIEW_LEDGER_PERSIST_LIMIT_RAW="${REVIEW_LEDGER_PERSIST_LIMIT:-2}"
if [[ "${REVIEW_LEDGER_PERSIST_LIMIT_RAW}" =~ ^[0-9]+$ ]] && [ "${REVIEW_LEDGER_PERSIST_LIMIT_RAW}" -ge 1 ]; then
	REVIEW_LEDGER_PERSIST_LIMIT="${REVIEW_LEDGER_PERSIST_LIMIT_RAW}"
else
	REVIEW_LEDGER_PERSIST_LIMIT=2
fi
LEDGER_STATUS_FILE="${LEDGER_STATUS_FILE:-${RUNTIME_DIR}/ledger_status.txt}"
FLOOR_TAGS_FILE="${FLOOR_TAGS_FILE:-${RUNTIME_DIR}/floor_tags.txt}"
# Per-PR ledger path so concurrent PRs never share a file (no cross-PR merge
# conflicts on main). PR_NUMBER defaults to 0 above, so local/dev runs without
# PR context land on .ai/review_issue_ledger/pr-0.txt — still covered by the
# .ai/review_issue_ledger/ gitignore rule.
REVIEW_LEDGER_PATH="${REVIEW_LEDGER_PATH:-.ai/review_issue_ledger/pr-${PR_NUMBER}.txt}"
# Issue #10057: record findings on paths the review editor cannot change,
# keep them sticky, and hand them to the follow-up issue step. Default on;
# "false" (or 0/no/off) restores the behaviour before the feature exactly.
REVIEW_UNREACHABLE_FOLLOWUP_ENABLED="${REVIEW_UNREACHABLE_FOLLOWUP_ENABLED:-true}"
case "$(printf '%s' "${REVIEW_UNREACHABLE_FOLLOWUP_ENABLED}" | tr '[:upper:]' '[:lower:]')" in
	false|0|no|off)
		REVIEW_UNREACHABLE_ACTIVE=0
		;;
	*)
		REVIEW_UNREACHABLE_ACTIVE=1
		;;
esac
# Issue #10680: a non-security finding the consolidator rated
# `non-actionable` on a path the editor cannot change becomes an author-side
# note (accepted-residual, no follow-up issue). Default on; "false" (or
# 0/no/off) restores the behaviour before the feature.
REVIEW_UNREACHABLE_SKIP_NONACTIONABLE="${REVIEW_UNREACHABLE_SKIP_NONACTIONABLE:-true}"
case "$(printf '%s' "${REVIEW_UNREACHABLE_SKIP_NONACTIONABLE}" | tr '[:upper:]' '[:lower:]')" in
	false|0|no|off)
		REVIEW_UNREACHABLE_NONACTIONABLE_ACTIVE=0
		;;
	*)
		REVIEW_UNREACHABLE_NONACTIONABLE_ACTIVE=1
		;;
esac
# Issue #11985 (AUD-005): a non-security finding the consolidator rated
# `nice-to-have` on a path the editor cannot change becomes an author-side note
# (accepted-residual, notes row kind `non_blocking`, no follow-up issue).
# Default on; "false" (or 0/no/off) restores the behaviour before the feature
# for new findings (entries already accepted-residual stay so).
REVIEW_UNREACHABLE_SKIP_NON_BLOCKING="${REVIEW_UNREACHABLE_SKIP_NON_BLOCKING:-true}"
case "$(printf '%s' "${REVIEW_UNREACHABLE_SKIP_NON_BLOCKING}" | tr '[:upper:]' '[:lower:]')" in
	false|0|no|off)
		REVIEW_UNREACHABLE_NON_BLOCKING_ACTIVE=0
		;;
	*)
		REVIEW_UNREACHABLE_NON_BLOCKING_ACTIVE=1
		;;
esac
# Issue #11993 (AUD-001): a non-security finding the consolidator classified
# `duplicate-of:<NNN>` on a path the editor cannot change becomes an
# author-side note (accepted-residual, no follow-up issue) when its parent
# finding of this round is carried elsewhere (review_duplicate_parent_covered).
# Default on; "false" (or 0/no/off) restores the behaviour before the feature
# for fresh findings.
REVIEW_UNREACHABLE_SKIP_DUPLICATE="${REVIEW_UNREACHABLE_SKIP_DUPLICATE:-true}"
case "$(printf '%s' "${REVIEW_UNREACHABLE_SKIP_DUPLICATE}" | tr '[:upper:]' '[:lower:]')" in
	false|0|no|off)
		REVIEW_UNREACHABLE_DUPLICATE_ACTIVE=0
		;;
	*)
		REVIEW_UNREACHABLE_DUPLICATE_ACTIVE=1
		;;
esac
# Issue #10721 (AUD-002): in the workflow source repository a non-security
# finding on a paired live copy (unreachable reason `live_safety_hook`) is an
# author-side note: the template twin is reachable and the template/live
# parity test plus the live-copy sync/pre-merge hold carry the change, so a
# follow-up issue would never have work left. Default on; "false" (or
# 0/no/off) restores the behaviour before the feature.
REVIEW_UNREACHABLE_PAIRED_LIVE_COPY_RESIDUAL_ENABLED="${REVIEW_UNREACHABLE_PAIRED_LIVE_COPY_RESIDUAL_ENABLED:-true}"
case "$(printf '%s' "${REVIEW_UNREACHABLE_PAIRED_LIVE_COPY_RESIDUAL_ENABLED}" | tr '[:upper:]' '[:lower:]')" in
	false|0|no|off)
		REVIEW_UNREACHABLE_PAIRED_LIVE_COPY_ACTIVE=0
		;;
	*)
		REVIEW_UNREACHABLE_PAIRED_LIVE_COPY_ACTIVE=1
		;;
esac
# review_paired_live_copy_drifted <live path> (#10721 review): 0 only when the
# live copy and its workflow-templates/ twin are both regular files in the
# checkout and differ in content (drift the parity check and
# scripts/sync_claude_live_copies.py carry). Identical content (a defect
# shared by both; also when only the executable bit differs, since a mode
# sync cannot fix a content defect), a missing twin, a symlink anywhere on
# either path (the sync refuses symlinked parents), a path the divergence
# allowlist (.github/ai/claude_template_divergence.json) keeps apart on
# purpose, an allowlist that is missing, a symlink, not a regular file or
# not valid for the sync reader (load_divergent: an object of non-empty
# string reasons), or a cmp error return 1, so the finding keeps today's
# follow-up.
review_paired_live_copy_drifted()
{
	local rpl_root rpl_live rpl_twin rpl_allow rpl_rc=0
	rpl_root="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
	rpl_root="$(cd "${rpl_root}" 2>/dev/null && pwd -P)" || return 1
	rpl_live="${rpl_root}/$1"
	rpl_twin="${rpl_root}/workflow-templates/$1"
	[ -f "${rpl_live}" ] && [ ! -L "${rpl_live}" ] && [ -f "${rpl_twin}" ] && [ ! -L "${rpl_twin}" ] || return 1
	[ "$(realpath -e -- "${rpl_live}" 2>/dev/null)" = "${rpl_live}" ] \
		&& [ "$(realpath -e -- "${rpl_twin}" 2>/dev/null)" = "${rpl_twin}" ] || return 1
	rpl_allow="${rpl_root}/.github/ai/claude_template_divergence.json"
	# The sync cannot run without a valid allowlist, so then nothing carries
	# the change; read only a regular, non-symlinked file inside the checkout.
	[ -f "${rpl_allow}" ] && [ ! -L "${rpl_allow}" ] \
		&& [ "$(realpath -e -- "${rpl_allow}" 2>/dev/null)" = "${rpl_allow}" ] || return 1
	# load_divergent's json.loads rejects a leading UTF-8 byte-order mark that jq skips.
	[ "$(head -c 3 -- "${rpl_allow}" 2>/dev/null | od -An -tx1 | tr -d ' \n')" != "efbbbf" ] || return 1
	# -s: exactly one JSON document, as load_divergent's json.loads requires.
	jq -s -e --arg p "${1#.claude/}" 'length == 1 and (.[0] | (.divergent | type == "object")
		and all(.divergent[]; type == "string" and test("\\S"))
		and ((.divergent | has($p)) | not))' "${rpl_allow}" >/dev/null 2>&1 || return 1
	cmp -s "${rpl_live}" "${rpl_twin}" || rpl_rc=$?
	[ "${rpl_rc}" -eq 1 ]
}
UNREACHABLE_NEW_FILE="${UNREACHABLE_NEW_FILE:-${RUNTIME_DIR}/review_unreachable_new.tsv}"
UNREACHABLE_ALL_FILE="${UNREACHABLE_ALL_FILE:-${RUNTIME_DIR}/review_unreachable_all.tsv}"
UNREACHABLE_PRE_ISSUES_FILE="${UNREACHABLE_PRE_ISSUES_FILE:-${RUNTIME_DIR}/review_issues.pre_unreachable.txt}"
# Issue #10438: author-side notes (findings with no repository change site)
# for the editor-summary comment; never sent to the follow-up issue step.
NO_CHANGE_SITE_NOTES_FILE="${NO_CHANGE_SITE_NOTES_FILE:-${RUNTIME_DIR}/review_no_change_site_notes.tsv}"
# Issue #12765: the files of every security-lens finding parsed this round
# (any status, sticky and duplicate entries included), one per line, sorted.
# Written on every full run with the feature on, even when empty, so
# "none raised" and "unknown" differ; the security-hold release decision in
# review_apply_fixes.sh needs it. Removed first so a failed run leaves none.
SECURITY_RAISED_PATHS_FILE="${SECURITY_RAISED_PATHS_FILE:-${RUNTIME_DIR}/review_security_raised_paths.txt}"
rm -f "${UNREACHABLE_NEW_FILE}" "${UNREACHABLE_ALL_FILE}" "${UNREACHABLE_PRE_ISSUES_FILE}" "${NO_CHANGE_SITE_NOTES_FILE}" "${SECURITY_RAISED_PATHS_FILE}"

mkdir -p "$(dirname "${LEDGER_STATUS_FILE}")"

review_convergence_load_config
review_convergence_classify

if [ "${REVIEW_LEDGER_ENABLED}" = "0" ]; then
	: > "${LEDGER_STATUS_FILE}"
	review_convergence_stub_advisory_blocks
	review_log "pr=${PR_NUMBER} iteration=${ITERATION} disabled=1 ledger_prior_entries=0 transitions=NEW:0,PERSISTING:0,FIXED:0,RESURGENT:0,accepted-residual:0 accepted_residual_added=0 ledger_reset=0 hash_collision=0"
	exit 0
fi

mkdir -p "$(dirname "${REVIEW_LEDGER_PATH}")"
if [ ! -f "${REVIEW_ISSUES_FILE}" ]; then
	: > "${REVIEW_ISSUES_FILE}"
fi

tmp_dir="$(mktemp -d)"
cleanup()
{
	rm -rf "${tmp_dir}"
}
trap cleanup EXIT

parsed_current_file="${tmp_dir}/parsed_current.tsv"
prior_entries_file="${tmp_dir}/prior_entries.tsv"
prior_header_file="${tmp_dir}/prior_header.env"
floor_map_file="${tmp_dir}/floor_map.tsv"
current_with_ids_file="${tmp_dir}/current_with_ids.tsv"
new_entries_file="${tmp_dir}/new_entries.txt"
status_tmp_file="${tmp_dir}/ledger_status.txt"
keep_block_ids_file="${tmp_dir}/keep_block_ids.txt"
residual_block_ids_file="${tmp_dir}/residual_block_ids.tsv"
filtered_review_issues_file="${tmp_dir}/review_issues.filtered.txt"
unreachable_paths_file="${tmp_dir}/unreachable_paths.txt"
unreachable_result_file="${tmp_dir}/unreachable_result.tsv"
ci_exempt_blocks_file="${tmp_dir}/ci_exempt_blocks.txt"
no_change_site_blocks_file="${tmp_dir}/no_change_site_blocks.tsv"
block_note_summaries_file="${tmp_dir}/block_summaries.tsv"
unreachable_block_ids_file="${tmp_dir}/unreachable_block_ids.tsv"
hold_block_ids_file="${tmp_dir}/hold_block_ids.txt"

parse_review_issues "${REVIEW_ISSUES_FILE}" "${parsed_current_file}"
capture_floor_map "${FLOOR_TAGS_FILE}" "${floor_map_file}"

ledger_reset=0
if ! parse_prior_ledger "${REVIEW_LEDGER_PATH}" "${prior_entries_file}" "${prior_header_file}"; then
	ledger_reset=1
	: > "${prior_entries_file}"
	: > "${prior_header_file}"
	review_log "pr=${PR_NUMBER} iteration=${ITERATION} ledger_reset=1 reason=malformed_prior_ledger path=${REVIEW_LEDGER_PATH}"
fi

prior_entries_count=0
if [ -s "${prior_entries_file}" ]; then
	prior_entries_count="$(wc -l < "${prior_entries_file}" | tr -d '[:space:]')"
fi

header_first_seen="${ITERATION}"
header_last_updated="${ITERATION}"
header_unreachable_followup=""
if [ -s "${prior_header_file}" ]; then
	while IFS='=' read -r key value; do
		case "${key}" in
			FIRST_SEEN_ITERATION)
				if [[ "${value}" =~ ^[0-9]+$ ]]; then
					header_first_seen="${value}"
				fi
				;;
			LAST_UPDATED_ITERATION)
				if [[ "${value}" =~ ^[0-9]+$ ]] && [ "${value}" -gt "${header_last_updated}" ]; then
					header_last_updated="${value}"
				fi
				;;
			UNREACHABLE_FOLLOWUP_ISSUE)
				# "orphan" is the sentinel review_apply_fixes.sh writes when
				# the issue was created but its number could not be read.
				if [[ "${value}" =~ ^[1-9][0-9]{0,9}$ ]] || [ "${value}" = "orphan" ]; then
					header_unreachable_followup="${value}"
				fi
				;;
		esac
	done < "${prior_header_file}"
fi

repo_ignorecase=false
if git config --bool core.ignorecase >/dev/null 2>&1; then
	repo_ignorecase="$(git config --bool core.ignorecase 2>/dev/null || echo false)"
fi

awk -F '\t' -v floor_file="${floor_map_file}" -v out_file="${current_with_ids_file}" '
	function trim(s) {
		sub(/^[[:space:]]+/, "", s)
		sub(/[[:space:]]+$/, "", s)
		return s
	}
	BEGIN {
		while ((getline fl < floor_file) > 0) {
			split(fl, f, "\t")
			if (f[1] != "" && f[2] != "") {
				floor[f[1]] = f[2]
			}
		}
		close(floor_file)
	}
	{
		issue_block_id = $1
		file = trim($2)
		lines = trim($3)
		lens = trim($4)
		severity = trim($5)
		classification = trim($6)
		current_code = $7
		if (file == "") {
			next
		}
		if (lens == "") {
			lens = "UNKNOWN_LENS"
		}
		if (severity == "") {
			severity = "low"
		}
		split(lines, ln_arr, "-")
		anchor = file ":" trim(ln_arr[1])
		floor_cat = floor[anchor]
		if (floor_cat == "") {
			floor_cat = "none"
		}
		print issue_block_id "\t" file "\t" lines "\t" lens "\t" severity "\t" floor_cat "\t" classification "\t" current_code >> out_file
	}
' "${parsed_current_file}"

: > "${new_entries_file}"
: > "${status_tmp_file}"
: > "${keep_block_ids_file}"
: > "${residual_block_ids_file}"

declare -A PRIOR_FILE=()
declare -A PRIOR_LINES=()
declare -A PRIOR_LENS=()
declare -A PRIOR_SEVERITY=()
declare -A PRIOR_STATUS=()
declare -A PRIOR_FIRST_SEEN=()
declare -A PRIOR_LAST_SEEN=()
declare -A PRIOR_PERSIST=()
declare -A PRIOR_OUTCOMES=()
declare -A PRIOR_U_REASON=()
declare -A PRIOR_U_SECURITY=()
declare -A PRIOR_U_FOLLOWUP=()
declare -A PRIOR_CONVERGENCE=()
declare -A PRIOR_NOTE_KIND=()

if [ -s "${prior_entries_file}" ]; then
	while IFS=$'\t' read -r issue_id file_path lines lens severity status first_seen last_seen persist_count u_reason u_security u_followup prior_convergence prior_note_kind editor_outcomes || [ -n "${issue_id}" ]; do
		[ -n "${issue_id}" ] || continue
		PRIOR_FILE["${issue_id}"]="${file_path}"
		PRIOR_LINES["${issue_id}"]="${lines}"
		PRIOR_LENS["${issue_id}"]="${lens}"
		PRIOR_SEVERITY["${issue_id}"]="${severity}"
		PRIOR_STATUS["${issue_id}"]="$(normalize_ledger_status "${status}")"
		if [[ "${first_seen}" =~ ^[0-9]+$ ]]; then
			PRIOR_FIRST_SEEN["${issue_id}"]="${first_seen}"
		else
			PRIOR_FIRST_SEEN["${issue_id}"]="${ITERATION}"
		fi
		if [[ "${last_seen}" =~ ^[0-9]+$ ]]; then
			PRIOR_LAST_SEEN["${issue_id}"]="${last_seen}"
		else
			PRIOR_LAST_SEEN["${issue_id}"]="${ITERATION}"
		fi
		if [[ "${persist_count}" =~ ^[0-9]+$ ]]; then
			PRIOR_PERSIST["${issue_id}"]="${persist_count}"
		else
			PRIOR_PERSIST["${issue_id}"]="0"
		fi
		editor_outcomes="${editor_outcomes//\\t/$'\t'}"
		editor_outcomes="${editor_outcomes//\\n/$'\n'}"
		editor_outcomes="${editor_outcomes//\\\\/\\}"
		PRIOR_OUTCOMES["${issue_id}"]="${editor_outcomes}"
		[ "${u_reason}" != "-" ] || u_reason=""
		[ "${u_security}" = "true" ] || u_security="false"
		if [[ ! "${u_followup}" =~ ^#[1-9][0-9]{0,9}$ ]]; then
			u_followup="pending"
		fi
		PRIOR_U_REASON["${issue_id}"]="${u_reason}"
		PRIOR_U_SECURITY["${issue_id}"]="${u_security}"
		PRIOR_U_FOLLOWUP["${issue_id}"]="${u_followup}"
		PRIOR_CONVERGENCE["${issue_id}"]="${prior_convergence:--}"
		[ "${prior_note_kind}" = "non_blocking" ] || prior_note_kind="-"
		PRIOR_NOTE_KIND["${issue_id}"]="${prior_note_kind}"
	done < "${prior_entries_file}"
fi

# Convergence advisory rows (block_id -> round|reviewers), issue #10056.
declare -A CONVERGENCE_BY_BLOCK=()
if [ "${REVIEW_CONVERGENCE_ON}" = "1" ] && [ -s "${REVIEW_CONVERGENCE_ADVISORY_FILE}" ]; then
	while IFS=$'\t' read -r conv_block_id _conv_anchor _conv_lens _conv_severity conv_reviewers conv_round _conv_summary || [ -n "${conv_block_id}" ]; do
		[ -n "${conv_block_id}" ] || continue
		[[ "${conv_round}" =~ ^[0-9]+$ ]] || continue
		conv_reviewers="${conv_reviewers//[^A-Za-z0-9_.,-]/}"
		CONVERGENCE_BY_BLOCK["${conv_block_id}"]="${conv_round}|${conv_reviewers:-none}"
	done < "${REVIEW_CONVERGENCE_ADVISORY_FILE}"
fi

declare -A CURRENT_FILE=()
declare -A CURRENT_LINES=()
declare -A CURRENT_LENS=()
declare -A CURRENT_SEVERITY=()
declare -A CURRENT_CLASSIFICATION=()
declare -A CURRENT_BLOCK_ID=()
declare -A CURRENT_FLOOR=()
declare -A CURRENT_PRESENT=()
declare -A ISSUE_ID_COLLISION_COUNT=()

auto_collision_count=0
if [ -s "${current_with_ids_file}" ]; then
	while IFS=$'\t' read -r block_id file_path lines lens severity floor_cat classification current_code || [ -n "${block_id}${file_path}" ]; do
		[ -n "${file_path}" ] || continue
		current_code="${current_code//\\\\/$'\x1f'}"
		current_code="${current_code//\\n/$'\n'}"
		current_code="${current_code//\\t/$'\t'}"
		current_code="${current_code//$'\x1f'/\\}"
		canonical_path="${file_path}"
		if [ "${repo_ignorecase}" = "true" ]; then
			canonical_path="$(printf '%s' "${canonical_path}" | tr '[:upper:]' '[:lower:]')"
		fi
		ext="$(lower_file_ext "${file_path}")"
		anchor_norm_lines="$(read_anchor_context "${file_path}" "${lines}" "${current_code}" | sed '/^[[:space:]]*$/d')"
		if [ -z "${anchor_norm_lines}" ]; then
			anchor_norm_lines="$(printf '%s\n' "${current_code}" | normalize_stream_lines "${ext}" | sed '/^[[:space:]]*$/d')"
		fi
		if [ -n "${anchor_norm_lines}" ]; then
			anchor_fp="$(printf '%s\n' "${anchor_norm_lines}" | sha256sum | awk '{print $1}' | cut -c1-12)"
		else
			anchor_fp="000000000000"
		fi
		base_id="$(hash_issue_id_base "${canonical_path}" "${anchor_fp}" "${lens}" "${floor_cat}")"
		issue_id="${base_id}"
		if [ -n "${CURRENT_PRESENT["${issue_id}"]:-}" ]; then
			if [ "${CURRENT_FILE["${issue_id}"]}|${CURRENT_LINES["${issue_id}"]}|${CURRENT_LENS["${issue_id}"]}|${CURRENT_SEVERITY["${issue_id}"]}|${CURRENT_CLASSIFICATION["${issue_id}"]}" != "${file_path}|${lines}|${lens}|${severity}|${classification}" ]; then
				suffix="${ISSUE_ID_COLLISION_COUNT["${base_id}"]:-0}"
				while :; do
					suffix=$((suffix + 1))
					candidate="${base_id}:${suffix}"
					if [ -z "${CURRENT_PRESENT["${candidate}"]:-}" ]; then
						issue_id="${candidate}"
						ISSUE_ID_COLLISION_COUNT["${base_id}"]="${suffix}"
						auto_collision_count=$((auto_collision_count + 1))
						review_log "pr=${PR_NUMBER} iteration=${ITERATION} hash_collision=1 base_id=${base_id} assigned=${issue_id}"
						break
					fi
				done
			fi
		fi
		CURRENT_PRESENT["${issue_id}"]=1
		CURRENT_FILE["${issue_id}"]="${file_path}"
		CURRENT_LINES["${issue_id}"]="${lines}"
		CURRENT_LENS["${issue_id}"]="${lens}"
		CURRENT_SEVERITY["${issue_id}"]="${severity}"
		CURRENT_CLASSIFICATION["${issue_id}"]="${classification}"
		CURRENT_BLOCK_ID["${issue_id}"]="${block_id}"
		CURRENT_FLOOR["${issue_id}"]="${floor_cat}"
	done < "${current_with_ids_file}"
fi

# Issue #11993: block number -> issue_id of this round (for duplicate-of:
# parents), with `__ambiguous__` when two findings share a number; and a fixed
# loop order (every non-duplicate first, then `duplicate-of:<NNN>` findings)
# so a parent's final status is known before its duplicate is decided. Every
# output of the loop is sorted or read as a set, so the order changes nothing
# for rounds without duplicates.
declare -A BLOCK_ISSUE_BY_NUMBER=()
ledger_issue_order=()
ledger_duplicate_order=()
for issue_id in "${!CURRENT_PRESENT[@]}"; do
	ledger_block_number="${CURRENT_BLOCK_ID["${issue_id}"]:-}"
	if [[ "${ledger_block_number}" =~ ^[0-9]{1,6}$ ]]; then
		ledger_block_number="$((10#${ledger_block_number}))"
		if [ -n "${BLOCK_ISSUE_BY_NUMBER["${ledger_block_number}"]:-}" ]; then
			BLOCK_ISSUE_BY_NUMBER["${ledger_block_number}"]="__ambiguous__"
		else
			BLOCK_ISSUE_BY_NUMBER["${ledger_block_number}"]="${issue_id}"
		fi
	fi
	ledger_class_lower="$(printf '%s' "${CURRENT_CLASSIFICATION["${issue_id}"]:-}" | tr '[:upper:]' '[:lower:]')"
	if [[ "${ledger_class_lower}" =~ ^duplicate-of:[0-9]{1,6}$ ]]; then
		ledger_duplicate_order+=("${issue_id}")
	else
		ledger_issue_order+=("${issue_id}")
	fi
done
ledger_issue_order+=("${ledger_duplicate_order[@]+"${ledger_duplicate_order[@]}"}")

declare -A UNREACHABLE_PATH_REASON=()
declare -A CI_EXEMPT_BLOCK=()
declare -A NO_CHANGE_SITE_BLOCK=()
declare -A NO_CHANGE_SITE_SUMMARY=()
declare -A BLOCK_NOTE_SUMMARY=()
declare -A BLOCK_CONVERGENCE_PRIOR=()
if [ "${REVIEW_UNREACHABLE_ACTIVE}" = "1" ] && [ "${#CURRENT_PRESENT[@]}" -gt 0 ]; then
	: > "${unreachable_paths_file}"
	for issue_id in "${!CURRENT_PRESENT[@]}"; do
		if unreachable_path_candidate "${CURRENT_FILE["${issue_id}"]}"; then
			printf '%s\n' "${CURRENT_FILE["${issue_id}"]}" >> "${unreachable_paths_file}"
		fi
	done
	LC_ALL=C sort -u -o "${unreachable_paths_file}" "${unreachable_paths_file}"
	if ci_context_undecidable "${PR_CHECK_RUNS_CONTEXT_FILE:-}"; then
		# Sticky entries from earlier rounds stay unreachable; only new
		# classification is skipped for this round.
		: > "${unreachable_result_file}"
		review_log "pr=${PR_NUMBER} iteration=${ITERATION} unreachable_check=skipped reason=ci_context_unavailable"
	else
		classify_unreachable_paths "${unreachable_paths_file}" "${unreachable_result_file}" "${tmp_dir}"
	fi
	while IFS=$'\t' read -r u_path u_reason || [ -n "${u_path}" ]; do
		[ -n "${u_path}" ] && [ -n "${u_reason}" ] || continue
		UNREACHABLE_PATH_REASON["${u_path}"]="${u_reason}"
	done < "${unreachable_result_file}"
	collect_ci_exempt_blocks "${REVIEW_ISSUES_FILE}" "${PR_CHECK_RUNS_CONTEXT_FILE:-}" "${ci_exempt_blocks_file}"
	while IFS= read -r exempt_block || [ -n "${exempt_block}" ]; do
		[ -n "${exempt_block}" ] || continue
		CI_EXEMPT_BLOCK["${exempt_block}"]=1
	done < "${ci_exempt_blocks_file}"
	# Issue #10438: fail toward the old behaviour if the scan fails.
	if ! collect_no_change_site_blocks "${REVIEW_ISSUES_FILE}" "${no_change_site_blocks_file}" "${block_note_summaries_file}"; then
		: > "${no_change_site_blocks_file}"
		: > "${block_note_summaries_file}"
		# Issue #10680: fail-open, but say so; non-actionable notes then carry
		# the fixed summary text instead of the block's SUGGESTED_APPROACH.
		review_log "pr=${PR_NUMBER} iteration=${ITERATION} nonactionable_summary_scan=failed fallback=fixed_text"
	fi
	while IFS=$'\t' read -r bns_block bns_summary || [ -n "${bns_block}" ]; do
		[ -n "${bns_block}" ] || continue
		BLOCK_NOTE_SUMMARY["${bns_block}"]="${bns_summary}"
	done < "${block_note_summaries_file}"
	while IFS=$'\t' read -r ncs_block ncs_summary || [ -n "${ncs_block}" ]; do
		[ -n "${ncs_block}" ] || continue
		NO_CHANGE_SITE_BLOCK["${ncs_block}"]=1
		NO_CHANGE_SITE_SUMMARY["${ncs_block}"]="${ncs_summary}"
	done < "${no_change_site_blocks_file}"
	# Issue #11985 review: the convergence rewrite (review_convergence_classify)
	# turns a demoted finding into `advisory-lone` and keeps the original rating
	# only on its CONVERGENCE_PRIOR_CLASSIFICATION line. Record it per block,
	# trusted only next to a CONVERGENCE_ROUND line (same rule as the
	# classifier), so the non-blocking branch can see a demoted nice-to-have.
	# A failed scan leaves the map empty (today's unreachable path).
	if [ -s "${REVIEW_ISSUES_FILE}" ]; then
		while IFS=$'\t' read -r bcp_block bcp_prior || [ -n "${bcp_block}" ]; do
			[ -n "${bcp_block}" ] || continue
			BLOCK_CONVERGENCE_PRIOR["${bcp_block}"]="${bcp_prior}"
		done < <(gawk '
			function trim(s) { sub(/^[[:space:]]+/, "", s); sub(/[[:space:]]+$/, "", s); return s }
			{ line = $0; sub(/\r$/, "", line) }
			match(line, /^=== ISSUE[[:space:]]+(.+)[[:space:]]+===$/, m) { block = trim(m[1]); prior = ""; has_round = 0; next }
			line ~ /^=== END ISSUE[[:space:]]+/ { if (block != "" && has_round && prior != "") { printf "%s\t%s\n", block, tolower(prior) } block = ""; next }
			block != "" && line ~ /^CONVERGENCE_PRIOR_CLASSIFICATION:/ { prior = trim(substr(line, index(line, ":") + 1)); next }
			block != "" && line ~ /^CONVERGENCE_ROUND:/ { has_round = 1; next }
		' "${REVIEW_ISSUES_FILE}" 2>/dev/null || true)
	fi
fi

declare -A FINAL_FILE=()
declare -A FINAL_LINES=()
declare -A FINAL_LENS=()
declare -A FINAL_SEVERITY=()
declare -A FINAL_STATUS=()
declare -A FINAL_FIRST_SEEN=()
declare -A FINAL_LAST_SEEN=()
declare -A FINAL_PERSIST=()
declare -A FINAL_OUTCOMES=()
declare -A FINAL_U_REASON=()
declare -A FINAL_U_SECURITY=()
declare -A FINAL_U_FOLLOWUP=()
declare -A FINAL_CONVERGENCE=()
declare -A FINAL_NOTE_KIND=()
declare -A SEEN_FINAL=()
declare -A COUNT_TRANSITIONS=([NEW]=0 [PERSISTING]=0 [FIXED]=0 [RESURGENT]=0 [accepted-residual]=0 [unreachable]=0)
: > "${unreachable_block_ids_file}"
: > "${hold_block_ids_file}"
unreachable_new_rows=""
unreachable_all_rows=""
no_change_site_rows=""

accepted_residual_added=0

for issue_id in "${ledger_issue_order[@]+"${ledger_issue_order[@]}"}"; do
	prior_status="${PRIOR_STATUS["${issue_id}"]:-}"
	prior_persist="${PRIOR_PERSIST["${issue_id}"]:-0}"
	if ! [[ "${prior_persist}" =~ ^[0-9]+$ ]]; then
		prior_persist=0
	fi
	current_block="${CURRENT_BLOCK_ID["${issue_id}"]:-}"
	u_reason=""
	u_security="false"
	u_followup=""
	if [ "${prior_status}" = "unreachable" ] && [ -z "${CI_EXEMPT_BLOCK["${current_block:-_}"]:-}" ]; then
		# Issue #10057: sticky; no persist-count growth, no re-check.
		status="unreachable"
		persist_count="${prior_persist}"
		first_seen="${PRIOR_FIRST_SEEN["${issue_id}"]:-${ITERATION}}"
		u_reason="${PRIOR_U_REASON["${issue_id}"]:-}"
		u_security="${PRIOR_U_SECURITY["${issue_id}"]:-false}"
		u_followup="${PRIOR_U_FOLLOWUP["${issue_id}"]:-pending}"
	elif [ -z "${prior_status}" ]; then
		status="NEW"
		persist_count=1
		first_seen="${ITERATION}"
	else
		first_seen="${PRIOR_FIRST_SEEN["${issue_id}"]:-${ITERATION}}"
		case "${prior_status}" in
			FIXED)
				status="RESURGENT"
				persist_count=1
				;;
			accepted-residual)
				status="accepted-residual"
				persist_count="${prior_persist}"
				;;
			RESURGENT|NEW|PERSISTING)
				status="PERSISTING"
				persist_count=$((prior_persist + 1))
				;;
			*)
				status="PERSISTING"
				persist_count=$((prior_persist + 1))
				;;
		esac
	fi
	# Issue #10438: a non-security finding marked `CHANGE_SITE: none` whose
	# anchor path the editor cannot change is an author-side note: it becomes
	# accepted-residual (no UNREACHABLE_* keys, no follow-up issue) and is
	# listed in the editor-summary comment. The marker is inert on reachable
	# paths, CI-exempt blocks and security findings (they keep the hold).
	no_change_site_note=0
	nonactionable_note=0
	paired_live_copy_note=0
	non_blocking_note=0
	duplicate_note=0
	# #10721 review: an author-side note on a paired live copy restored from an
	# earlier round (persist count still under the limit, so not a persist-limit
	# acceptance) is re-evaluated when its block names a failing check (kept for
	# the editor, as the sticky unreachable path is) or the copies no longer
	# drift (it then takes the normal unreachable follow-up path). The persist
	# count is unchanged. Gated like the note branch below, so with the switch
	# off or in a consumer repository restored notes stay accepted-residual.
	# Known limitation: the ledger records no note kind, so a #10438/#10680
	# note on such a path is reopened too; it is re-noted by its own branch
	# below only while its block keeps the `CHANGE_SITE: none` marker or the
	# `non-actionable` classification (and is not CI-exempt), otherwise it
	# takes the unreachable follow-up path. A paired-live-copy note accepted
	# at a persist count at or above the limit is not reopened.
	if [ "${REVIEW_UNREACHABLE_ACTIVE}" = "1" ] && [ "${REVIEW_UNREACHABLE_PAIRED_LIVE_COPY_ACTIVE}" = "1" ] \
		&& [ "${IS_WORKFLOW_SOURCE_REPO:-false}" = "true" ] \
		&& [ "${prior_status}" = "accepted-residual" ] && [ "${status}" = "accepted-residual" ] \
		&& [ "${persist_count}" -lt "${REVIEW_LEDGER_PERSIST_LIMIT}" ] \
		&& [ -n "${current_block}" ] \
		&& [ "${UNREACHABLE_PATH_REASON["${CURRENT_FILE["${issue_id}"]}"]:-}" = "live_safety_hook" ] \
		&& { [ -n "${CI_EXEMPT_BLOCK["${current_block}"]:-}" ] || ! review_paired_live_copy_drifted "${CURRENT_FILE["${issue_id}"]}"; }; then
		status="PERSISTING"
	fi
	# Issue #11985 review: the issue id leaves out CLASSIFICATION, so a
	# non-blocking note restored from an earlier round on a path the editor
	# cannot change is re-evaluated each round: the note branches below
	# re-note it while it still qualifies, otherwise it takes the unreachable
	# follow-up path, so a finding later escalated to must-fix is not lost.
	# The persist count is unchanged.
	# Only entries the non-blocking branch noted (ledger key
	# `NOTE_KIND: non_blocking`) are reopened, whatever their persist count:
	# #10438/#10680 notes and persist-limit acceptances keep their status.
	# CI-exempt blocks are not reopened.
	if [ "${REVIEW_UNREACHABLE_ACTIVE}" = "1" ] && [ "${REVIEW_UNREACHABLE_NON_BLOCKING_ACTIVE}" = "1" ] \
		&& [ "${prior_status}" = "accepted-residual" ] && [ "${status}" = "accepted-residual" ] \
		&& [ "${PRIOR_NOTE_KIND["${issue_id}"]:--}" = "non_blocking" ] \
		&& [ -n "${current_block}" ] \
		&& [ -n "${UNREACHABLE_PATH_REASON["${CURRENT_FILE["${issue_id}"]}"]:-}" ] \
		&& [ -z "${CI_EXEMPT_BLOCK["${current_block}"]:-}" ]; then
		status="PERSISTING"
	fi
	if [ "${REVIEW_UNREACHABLE_ACTIVE}" = "1" ] && [ "${status}" != "unreachable" ] \
		&& [ -n "${current_block}" ] && [ -n "${NO_CHANGE_SITE_BLOCK["${current_block}"]:-}" ] \
		&& [ -n "${UNREACHABLE_PATH_REASON["${CURRENT_FILE["${issue_id}"]}"]:-}" ] \
		&& [ -z "${CI_EXEMPT_BLOCK["${current_block}"]:-}" ] \
		&& ! unreachable_lens_is_security "${CURRENT_LENS["${issue_id}"]}" "${CURRENT_FLOOR["${issue_id}"]:-}"; then
		no_change_site_note=1
		status="accepted-residual"
		no_change_site_rows+="${issue_id}"$'\t'"${CURRENT_FILE["${issue_id}"]}"$'\t'"${CURRENT_LINES["${issue_id}"]:--}"$'\t'"${CURRENT_LENS["${issue_id}"]}"$'\t'"${CURRENT_SEVERITY["${issue_id}"]:--}"$'\t'"${NO_CHANGE_SITE_SUMMARY["${current_block}"]:--}"$'\n'
	fi
	# Issue #10680: a non-security finding the consolidator rated
	# `non-actionable` on a path the editor cannot change is an author-side
	# note on the same path as above (seventh row field `nonactionable`), so
	# it opens no follow-up issue. Sticky unreachable entries, CI-exempt
	# blocks, reachable paths and security findings are unaffected.
	if [ "${REVIEW_UNREACHABLE_ACTIVE}" = "1" ] && [ "${REVIEW_UNREACHABLE_NONACTIONABLE_ACTIVE}" = "1" ] \
		&& [ "${no_change_site_note}" = "0" ] && [ "${status}" != "unreachable" ] \
		&& [ -n "${current_block}" ] && [ "${CURRENT_CLASSIFICATION["${issue_id}"]:-}" = "non-actionable" ] \
		&& [ -n "${UNREACHABLE_PATH_REASON["${CURRENT_FILE["${issue_id}"]}"]:-}" ] \
		&& [ -z "${CI_EXEMPT_BLOCK["${current_block}"]:-}" ] \
		&& ! unreachable_lens_is_security "${CURRENT_LENS["${issue_id}"]}" "${CURRENT_FLOOR["${issue_id}"]:-}"; then
		nonactionable_note=1
		status="accepted-residual"
		nonactionable_summary="${BLOCK_NOTE_SUMMARY["${current_block}"]:-}"
		if [ -z "${nonactionable_summary}" ]; then
			nonactionable_summary="Rated non-actionable by the review consolidator"
		fi
		no_change_site_rows+="${issue_id}"$'\t'"${CURRENT_FILE["${issue_id}"]}"$'\t'"${CURRENT_LINES["${issue_id}"]:--}"$'\t'"${CURRENT_LENS["${issue_id}"]}"$'\t'"${CURRENT_SEVERITY["${issue_id}"]:--}"$'\t'"${nonactionable_summary}"$'\t'"nonactionable"$'\n'
	fi
	# Issue #10721 (AUD-002): a non-security finding on a paired live copy
	# (reason exactly `live_safety_hook`) in the workflow source repository is
	# an author-side note (seventh row field `paired_live_copy`): the template
	# twin is reachable and the parity check plus the live-copy sync/pre-merge
	# hold carry the change, so no follow-up issue is opened. Consumer repos
	# (no template twin, no parity test), earlier note branches, sticky
	# unreachable entries, CI-exempt blocks and security findings are
	# unaffected. Known limitation (same as #10438/#10680): the notes TSV is
	# not in the partial-resume snapshot and
	# _review_unreachable_rebuild_from_ledger (scripts/review_apply_fixes.sh)
	# rebuilds only STATUS: unreachable rows, so a same-head partial resume
	# drops this note from the editor summary.
	if [ "${REVIEW_UNREACHABLE_ACTIVE}" = "1" ] && [ "${REVIEW_UNREACHABLE_PAIRED_LIVE_COPY_ACTIVE}" = "1" ] \
		&& [ "${IS_WORKFLOW_SOURCE_REPO:-false}" = "true" ] \
		&& [ "${no_change_site_note}" = "0" ] && [ "${nonactionable_note}" = "0" ] && [ "${status}" != "unreachable" ] \
		&& [ -n "${current_block}" ] \
		&& [ "${UNREACHABLE_PATH_REASON["${CURRENT_FILE["${issue_id}"]}"]:-}" = "live_safety_hook" ] \
		&& [ -z "${CI_EXEMPT_BLOCK["${current_block}"]:-}" ] \
		&& ! unreachable_lens_is_security "${CURRENT_LENS["${issue_id}"]}" "${CURRENT_FLOOR["${issue_id}"]:-}" \
		&& review_paired_live_copy_drifted "${CURRENT_FILE["${issue_id}"]}"; then
		paired_live_copy_note=1
		status="accepted-residual"
		no_change_site_rows+="${issue_id}"$'\t'"${CURRENT_FILE["${issue_id}"]}"$'\t'"${CURRENT_LINES["${issue_id}"]:--}"$'\t'"${CURRENT_LENS["${issue_id}"]}"$'\t'"${CURRENT_SEVERITY["${issue_id}"]:--}"$'\t'"paired live copy: the parity check and the live-copy sync/pre-merge hold carry this change"$'\t'"paired_live_copy"$'\n'
	fi
	# Issue #11985 (AUD-005): a non-security finding rated `nice-to-have`
	# on a path the editor cannot change is an author-side note
	# (seventh row field `non_blocking`), so it opens no follow-up issue.
	# Earlier note branches win; sticky unreachable entries, CI-exempt blocks,
	# reachable paths, security findings and must-fix findings keep
	# today's path. `duplicate-of:` findings follow issue #11993 below.
	if [ "${REVIEW_UNREACHABLE_ACTIVE}" = "1" ] && [ "${REVIEW_UNREACHABLE_NON_BLOCKING_ACTIVE}" = "1" ] \
		&& [ "${no_change_site_note}" = "0" ] && [ "${nonactionable_note}" = "0" ] && [ "${paired_live_copy_note}" = "0" ] \
		&& [ "${status}" != "unreachable" ] && [ -n "${current_block}" ] \
		&& [ -n "${UNREACHABLE_PATH_REASON["${CURRENT_FILE["${issue_id}"]}"]:-}" ] \
		&& [ -z "${CI_EXEMPT_BLOCK["${current_block}"]:-}" ] \
		&& ! unreachable_lens_is_security "${CURRENT_LENS["${issue_id}"]}" "${CURRENT_FLOOR["${issue_id}"]:-}"; then
		nb_class="$(printf '%s' "${CURRENT_CLASSIFICATION["${issue_id}"]:-}" | tr '[:upper:]' '[:lower:]')"
		nb_default_summary=""
		# A finding convergence demoted to advisory-lone counts as nice-to-have
		# only when its recorded prior rating was nice-to-have.
		if [ "${nb_class}" = "advisory-lone" ] && [ "${BLOCK_CONVERGENCE_PRIOR["${current_block}"]:-}" = "nice-to-have" ]; then
			nb_class="nice-to-have"
		fi
		if [ "${nb_class}" = "nice-to-have" ]; then
			nb_default_summary="Rated nice-to-have by the review consolidator"
		fi
		if [ -n "${nb_default_summary}" ]; then
			non_blocking_note=1
			status="accepted-residual"
			nb_summary="${BLOCK_NOTE_SUMMARY["${current_block}"]:-}"
			if [ -z "${nb_summary}" ]; then
				nb_summary="${nb_default_summary}"
			fi
			no_change_site_rows+="${issue_id}"$'\t'"${CURRENT_FILE["${issue_id}"]}"$'\t'"${CURRENT_LINES["${issue_id}"]:--}"$'\t'"${CURRENT_LENS["${issue_id}"]}"$'\t'"${CURRENT_SEVERITY["${issue_id}"]:--}"$'\t'"${nb_summary}"$'\t'"non_blocking"$'\n'
		fi
	fi
	# Issue #11993 (AUD-001): a non-security finding the consolidator
	# classified `duplicate-of:<NNN>` on a path the editor cannot change is an
	# author-side note (seventh row field `duplicate`, eighth the parent block
	# number) when its parent of this round is carried elsewhere
	# (review_duplicate_parent_covered), so it opens no follow-up issue. A
	# missing, ambiguous, CI-exempt, noted or duplicate parent, or a reachable
	# parent classified `advisory-lone` or `non-actionable` (not worked by the
	# editor), keeps today's follow-up. Sticky unreachable entries, earlier note branches, CI-exempt
	# blocks, reachable paths and security findings are unaffected.
	if [ "${REVIEW_UNREACHABLE_ACTIVE}" = "1" ] && [ "${REVIEW_UNREACHABLE_DUPLICATE_ACTIVE}" = "1" ] \
		&& [ "${no_change_site_note}" = "0" ] && [ "${nonactionable_note}" = "0" ] && [ "${paired_live_copy_note}" = "0" ] \
		&& [ "${status}" != "unreachable" ] && [ -n "${current_block}" ] \
		&& [ -n "${UNREACHABLE_PATH_REASON["${CURRENT_FILE["${issue_id}"]}"]:-}" ] \
		&& [ -z "${CI_EXEMPT_BLOCK["${current_block}"]:-}" ] \
		&& ! unreachable_lens_is_security "${CURRENT_LENS["${issue_id}"]}" "${CURRENT_FLOOR["${issue_id}"]:-}" \
		&& review_duplicate_parent_covered "${issue_id}"; then
		duplicate_note=1
		status="accepted-residual"
		duplicate_summary="${BLOCK_NOTE_SUMMARY["${current_block}"]:-}"
		if [ -z "${duplicate_summary}" ]; then
			duplicate_summary="Duplicate of another review finding"
		fi
		no_change_site_rows+="${issue_id}"$'\t'"${CURRENT_FILE["${issue_id}"]}"$'\t'"${CURRENT_LINES["${issue_id}"]:--}"$'\t'"${CURRENT_LENS["${issue_id}"]}"$'\t'"${CURRENT_SEVERITY["${issue_id}"]:--}"$'\t'"${duplicate_summary}"$'\t'"duplicate"$'\t'"${duplicate_parent_block}"$'\n'
	fi
	if [ "${REVIEW_UNREACHABLE_ACTIVE}" = "1" ] && [ "${no_change_site_note}" = "0" ] && [ "${nonactionable_note}" = "0" ] && [ "${paired_live_copy_note}" = "0" ] && [ "${non_blocking_note}" = "0" ] && [ "${duplicate_note}" = "0" ] && [ "${status}" != "unreachable" ] && [ "${status}" != "accepted-residual" ] \
		&& [ -n "${UNREACHABLE_PATH_REASON["${CURRENT_FILE["${issue_id}"]}"]:-}" ] \
		&& [ -z "${CI_EXEMPT_BLOCK["${current_block:-_}"]:-}" ]; then
		status="unreachable"
		u_reason="${UNREACHABLE_PATH_REASON["${CURRENT_FILE["${issue_id}"]}"]}"
		if unreachable_lens_is_security "${CURRENT_LENS["${issue_id}"]}" "${CURRENT_FLOOR["${issue_id}"]:-}"; then
			u_security="true"
		fi
		u_followup="pending"
	fi
	if [ "${status}" != "accepted-residual" ] && [ "${status}" != "unreachable" ] && [ "${persist_count}" -ge "${REVIEW_LEDGER_PERSIST_LIMIT}" ]; then
		status="accepted-residual"
		accepted_residual_added=$((accepted_residual_added + 1))
	fi
	case "${status}" in
		unreachable)
			COUNT_TRANSITIONS[unreachable]=$((COUNT_TRANSITIONS[unreachable] + 1))
			;;
		NEW)
			COUNT_TRANSITIONS[NEW]=$((COUNT_TRANSITIONS[NEW] + 1))
			;;
		RESURGENT)
			COUNT_TRANSITIONS[RESURGENT]=$((COUNT_TRANSITIONS[RESURGENT] + 1))
			;;
		accepted-residual)
			COUNT_TRANSITIONS[accepted-residual]=$((COUNT_TRANSITIONS[accepted-residual] + 1))
			;;
		*)
			COUNT_TRANSITIONS[PERSISTING]=$((COUNT_TRANSITIONS[PERSISTING] + 1))
			;;
	esac
	FINAL_FILE["${issue_id}"]="${CURRENT_FILE["${issue_id}"]}"
	FINAL_LINES["${issue_id}"]="${CURRENT_LINES["${issue_id}"]}"
	FINAL_LENS["${issue_id}"]="${CURRENT_LENS["${issue_id}"]}"
	FINAL_SEVERITY["${issue_id}"]="${CURRENT_SEVERITY["${issue_id}"]}"
	FINAL_STATUS["${issue_id}"]="${status}"
	FINAL_FIRST_SEEN["${issue_id}"]="${first_seen}"
	last_seen="${ITERATION}"
	prior_last_seen="${PRIOR_LAST_SEEN["${issue_id}"]:-0}"
	if [[ "${prior_last_seen}" =~ ^[0-9]+$ ]] && [ "${prior_last_seen}" -gt "${last_seen}" ]; then
		last_seen="${prior_last_seen}"
	fi
	if [[ "${first_seen}" =~ ^[0-9]+$ ]] && [ "${first_seen}" -gt "${last_seen}" ]; then
		last_seen="${first_seen}"
	fi
	FINAL_LAST_SEEN["${issue_id}"]="${last_seen}"
	FINAL_PERSIST["${issue_id}"]="${persist_count}"
	FINAL_OUTCOMES["${issue_id}"]="${PRIOR_OUTCOMES["${issue_id}"]:-}"
	FINAL_U_REASON["${issue_id}"]="${u_reason}"
	FINAL_U_SECURITY["${issue_id}"]="${u_security}"
	FINAL_U_FOLLOWUP["${issue_id}"]="${u_followup}"
	FINAL_CONVERGENCE["${issue_id}"]="-"
	# Issue #11985 review: keep the note kind while the entry stays a
	# non-blocking note; a restored entry that was not reopened (switch off)
	# keeps its prior kind unless another note branch took it this round.
	FINAL_NOTE_KIND["${issue_id}"]="-"
	if [ "${status}" = "accepted-residual" ]; then
		if [ "${non_blocking_note}" = "1" ]; then
			FINAL_NOTE_KIND["${issue_id}"]="non_blocking"
		elif [ "${prior_status}" = "accepted-residual" ] && [ "${no_change_site_note}" = "0" ] \
			&& [ "${nonactionable_note}" = "0" ] && [ "${paired_live_copy_note}" = "0" ]; then
			FINAL_NOTE_KIND["${issue_id}"]="${PRIOR_NOTE_KIND["${issue_id}"]:--}"
		fi
	fi
	if [ "${CURRENT_CLASSIFICATION["${issue_id}"]}" = "advisory-lone" ] && [ -n "${CURRENT_BLOCK_ID["${issue_id}"]:-}" ]; then
		FINAL_CONVERGENCE["${issue_id}"]="${CONVERGENCE_BY_BLOCK["${CURRENT_BLOCK_ID["${issue_id}"]}"]:--}"
	fi
	SEEN_FINAL["${issue_id}"]=1
	if [ "${status}" = "unreachable" ]; then
		# Issue #11514: eighth column = this round's CLASSIFICATION (must-fix,
		# nice-to-have, ...), so the follow-up step can tell findings that keep
		# the PR blocked from the rest. Readers of the first seven columns are
		# unaffected; any value outside [a-z-] becomes "-".
		u_class="${CURRENT_CLASSIFICATION["${issue_id}"]:--}"
		[[ "${u_class}" =~ ^[a-z][a-z-]{0,39}$ ]] || u_class="-"
		unreachable_all_rows+="${issue_id}"$'\t'"${CURRENT_FILE["${issue_id}"]}"$'\t'"${CURRENT_LINES["${issue_id}"]:--}"$'\t'"${CURRENT_LENS["${issue_id}"]}"$'\t'"${u_security}"$'\t'"${u_reason:-unknown}"$'\t'"${u_followup}"$'\t'"${u_class}"$'\n'
		if [ "${u_followup}" = "pending" ]; then
			unreachable_new_rows+="${issue_id}"$'\t'"${CURRENT_FILE["${issue_id}"]}"$'\t'"${CURRENT_LINES["${issue_id}"]:--}"$'\t'"${CURRENT_LENS["${issue_id}"]}"$'\t'"${u_security}"$'\t'"${u_reason:-unknown}"$'\t'"${current_block:--}"$'\t'"${u_class}"$'\n'
		fi
	fi
	if [ "${status}" = "unreachable" ] && [ -n "${current_block}" ]; then
		if [ "${u_security}" = "true" ]; then
			# Security findings keep blocking (issue §1): the block stays
			# in the editor input, annotated, and the existing path runs.
			printf '%s\n' "${current_block}" >> "${keep_block_ids_file}"
			printf '%s\n' "${current_block}" >> "${hold_block_ids_file}"
		else
			printf '%s\t%s\t%s\n' "${current_block}" "${issue_id}" "${u_followup}" >> "${unreachable_block_ids_file}"
		fi
	elif [ "${status}" != "accepted-residual" ] && [ -n "${CURRENT_BLOCK_ID["${issue_id}"]:-}" ]; then
		printf '%s\n' "${CURRENT_BLOCK_ID["${issue_id}"]}" >> "${keep_block_ids_file}"
	elif [ "${status}" = "accepted-residual" ] && [ -n "${CURRENT_BLOCK_ID["${issue_id}"]:-}" ]; then
		printf '%s\t%s\n' "${CURRENT_BLOCK_ID["${issue_id}"]}" "${issue_id}" >> "${residual_block_ids_file}"
	fi
	display_outcomes="$(format_editor_outcomes_for_status "${FINAL_OUTCOMES["${issue_id}"]}")"
	printf '%s\t%s\t%s\t%s:%s\t%s\t%s\n' \
		"${issue_id}" "${status}" "${persist_count}" \
		"${CURRENT_FILE["${issue_id}"]}" "${CURRENT_LINES["${issue_id}"]}" \
		"${CURRENT_LENS["${issue_id}"]}" "${display_outcomes}" >> "${status_tmp_file}"
done

for issue_id in "${!PRIOR_STATUS[@]}"; do
	if [ -n "${SEEN_FINAL["${issue_id}"]:-}" ]; then
		continue
	fi
	prior_status="${PRIOR_STATUS["${issue_id}"]}"
	if [ "${prior_status}" = "FIXED" ] || [ "${prior_status}" = "accepted-residual" ] || [ "${prior_status}" = "unreachable" ]; then
		status="${prior_status}"
	else
		status="FIXED"
		COUNT_TRANSITIONS[FIXED]=$((COUNT_TRANSITIONS[FIXED] + 1))
	fi
	persist_count="${PRIOR_PERSIST["${issue_id}"]:-0}"
	if ! [[ "${persist_count}" =~ ^[0-9]+$ ]]; then
		persist_count=0
	fi
	FINAL_FILE["${issue_id}"]="${PRIOR_FILE["${issue_id}"]}"
	FINAL_LINES["${issue_id}"]="${PRIOR_LINES["${issue_id}"]}"
	FINAL_LENS["${issue_id}"]="${PRIOR_LENS["${issue_id}"]}"
	FINAL_SEVERITY["${issue_id}"]="${PRIOR_SEVERITY["${issue_id}"]}"
	FINAL_STATUS["${issue_id}"]="${status}"
	FINAL_FIRST_SEEN["${issue_id}"]="${PRIOR_FIRST_SEEN["${issue_id}"]}"
	last_seen="${ITERATION}"
	prior_last_seen="${PRIOR_LAST_SEEN["${issue_id}"]:-0}"
	if [[ "${prior_last_seen}" =~ ^[0-9]+$ ]] && [ "${prior_last_seen}" -gt "${last_seen}" ]; then
		last_seen="${prior_last_seen}"
	fi
	prior_first_seen="${PRIOR_FIRST_SEEN["${issue_id}"]:-0}"
	if [[ "${prior_first_seen}" =~ ^[0-9]+$ ]] && [ "${prior_first_seen}" -gt "${last_seen}" ]; then
		last_seen="${prior_first_seen}"
	fi
	FINAL_LAST_SEEN["${issue_id}"]="${last_seen}"
	FINAL_PERSIST["${issue_id}"]="${persist_count}"
	FINAL_OUTCOMES["${issue_id}"]="${PRIOR_OUTCOMES["${issue_id}"]}"
	FINAL_U_REASON["${issue_id}"]="${PRIOR_U_REASON["${issue_id}"]:-}"
	FINAL_U_SECURITY["${issue_id}"]="${PRIOR_U_SECURITY["${issue_id}"]:-false}"
	FINAL_U_FOLLOWUP["${issue_id}"]="${PRIOR_U_FOLLOWUP["${issue_id}"]:-pending}"
	FINAL_CONVERGENCE["${issue_id}"]="${PRIOR_CONVERGENCE["${issue_id}"]:--}"
	FINAL_NOTE_KIND["${issue_id}"]="${PRIOR_NOTE_KIND["${issue_id}"]:--}"
	SEEN_FINAL["${issue_id}"]=1
	if [ "${status}" = "unreachable" ]; then
		# Issue #11514: the ledger keeps no classification, so a finding not
		# raised this round carries "-" in the eighth column.
		unreachable_all_rows+="${issue_id}"$'\t'"${PRIOR_FILE["${issue_id}"]}"$'\t'"${PRIOR_LINES["${issue_id}"]:--}"$'\t'"${PRIOR_LENS["${issue_id}"]}"$'\t'"${FINAL_U_SECURITY["${issue_id}"]}"$'\t'"${FINAL_U_REASON["${issue_id}"]:-unknown}"$'\t'"${FINAL_U_FOLLOWUP["${issue_id}"]}"$'\t-\n'
		if [ "${FINAL_U_FOLLOWUP["${issue_id}"]}" = "pending" ]; then
			unreachable_new_rows+="${issue_id}"$'\t'"${PRIOR_FILE["${issue_id}"]}"$'\t'"${PRIOR_LINES["${issue_id}"]:--}"$'\t'"${PRIOR_LENS["${issue_id}"]}"$'\t'"${FINAL_U_SECURITY["${issue_id}"]}"$'\t'"${FINAL_U_REASON["${issue_id}"]:-unknown}"$'\t-\t-\n'
		fi
	fi
	display_outcomes="$(format_editor_outcomes_for_status "${PRIOR_OUTCOMES["${issue_id}"]}")"
	printf '%s\t%s\t%s\t%s:%s\t%s\t%s\n' \
		"${issue_id}" "${status}" "${persist_count}" \
		"${PRIOR_FILE["${issue_id}"]}" "${PRIOR_LINES["${issue_id}"]}" \
		"${PRIOR_LENS["${issue_id}"]}" "${display_outcomes}" >> "${status_tmp_file}"
done

{
	echo "=== LEDGER v1 ==="
	echo "PR_NUMBER: ${PR_NUMBER}"
	echo "FIRST_SEEN_ITERATION: ${header_first_seen}"
	echo "LAST_UPDATED_ITERATION: ${header_last_updated}"
	if [ "${REVIEW_UNREACHABLE_ACTIVE}" = "1" ] && [ -n "${header_unreachable_followup}" ]; then
		echo "UNREACHABLE_FOLLOWUP_ISSUE: ${header_unreachable_followup}"
	fi
	echo "=== END HEADER ==="
	echo
} > "${new_entries_file}"

while IFS= read -r issue_id || [ -n "${issue_id}" ]; do
	[ -n "${issue_id}" ] || continue
	write_current_entry "${new_entries_file}" \
		"${issue_id}" \
		"${FINAL_FILE["${issue_id}"]}" \
		"${FINAL_LINES["${issue_id}"]}" \
		"${FINAL_LENS["${issue_id}"]}" \
		"${FINAL_SEVERITY["${issue_id}"]}" \
		"${FINAL_STATUS["${issue_id}"]}" \
		"${FINAL_FIRST_SEEN["${issue_id}"]}" \
		"${FINAL_LAST_SEEN["${issue_id}"]}" \
		"${FINAL_PERSIST["${issue_id}"]}" \
		"${FINAL_OUTCOMES["${issue_id}"]}" \
		"${FINAL_U_REASON["${issue_id}"]:-}" \
		"${FINAL_U_SECURITY["${issue_id}"]:-}" \
		"${FINAL_U_FOLLOWUP["${issue_id}"]:-}" \
		"${FINAL_CONVERGENCE["${issue_id}"]:--}" \
		"${FINAL_NOTE_KIND["${issue_id}"]:--}"
	echo >> "${new_entries_file}"
done < <(printf '%s\n' "${!SEEN_FINAL[@]}" | LC_ALL=C sort)

mv "${new_entries_file}" "${REVIEW_LEDGER_PATH}"

if [ -s "${status_tmp_file}" ]; then
	LC_ALL=C sort -t $'\t' -k1,1 "${status_tmp_file}" > "${LEDGER_STATUS_FILE}"
else
	: > "${LEDGER_STATUS_FILE}"
fi

if [ "${REVIEW_UNREACHABLE_ACTIVE}" = "1" ]; then
	# Issue #10057: hand-off for review_apply_fixes.sh (follow-up issue) and
	# the editor-summary comment. The pre-rewrite copy keeps the reviewer
	# text of stubbed blocks for the follow-up issue body.
	if [ -n "${unreachable_new_rows}" ]; then
		cp "${REVIEW_ISSUES_FILE}" "${UNREACHABLE_PRE_ISSUES_FILE}"
	fi
	printf '%s' "${unreachable_new_rows}" | LC_ALL=C sort > "${UNREACHABLE_NEW_FILE}"
	printf '%s' "${unreachable_all_rows}" | LC_ALL=C sort > "${UNREACHABLE_ALL_FILE}"
	if [ -n "${no_change_site_rows}" ]; then
		# Every row is written (one per marked finding this round); the
		# editor-summary render lists 20 and states how many more there are.
		printf '%s' "${no_change_site_rows}" | LC_ALL=C sort > "${NO_CHANGE_SITE_NOTES_FILE}"
	fi
	rewrite_review_issues_without_residuals "${REVIEW_ISSUES_FILE}" "${keep_block_ids_file}" "${residual_block_ids_file}" "${filtered_review_issues_file}" "${unreachable_block_ids_file}" "${hold_block_ids_file}"
	# Issue #12765: this round's security-lens files (see SECURITY_RAISED_PATHS_FILE).
	for issue_id in "${!CURRENT_PRESENT[@]}"; do
		if unreachable_lens_is_security "${CURRENT_LENS["${issue_id}"]}" "${CURRENT_FLOOR["${issue_id}"]:-}"; then
			printf '%s\n' "${CURRENT_FILE["${issue_id}"]}"
		fi
	done | LC_ALL=C sort -u > "${SECURITY_RAISED_PATHS_FILE}"
else
	rewrite_review_issues_without_residuals "${REVIEW_ISSUES_FILE}" "${keep_block_ids_file}" "${residual_block_ids_file}" "${filtered_review_issues_file}"
fi
mv "${filtered_review_issues_file}" "${REVIEW_ISSUES_FILE}"
review_convergence_stub_advisory_blocks

ledger_unreachable_transition=""
if [ "${REVIEW_UNREACHABLE_ACTIVE}" = "1" ]; then
	ledger_unreachable_transition=",unreachable:${COUNT_TRANSITIONS[unreachable]}"
fi
review_log "pr=${PR_NUMBER} iteration=${ITERATION} ledger_prior_entries=${prior_entries_count} transitions=NEW:${COUNT_TRANSITIONS[NEW]},PERSISTING:${COUNT_TRANSITIONS[PERSISTING]},FIXED:${COUNT_TRANSITIONS[FIXED]},RESURGENT:${COUNT_TRANSITIONS[RESURGENT]},accepted-residual:${COUNT_TRANSITIONS[accepted-residual]}${ledger_unreachable_transition} accepted_residual_added=${accepted_residual_added} ledger_reset=${ledger_reset} hash_collision=${auto_collision_count}"

exit 0
