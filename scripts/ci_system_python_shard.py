#!/usr/bin/env python3
"""Print one `tests-system-python` leg's test functions, weighted by pinned work (#12256).

`.github/workflows/ci.yml`'s "System-Python test shard" step collects every
test function under tests/ once and calls this script with the leg index, the
leg total and the committed table `tests/ci_system_python_leg_load.json`. The
table holds, per leg, the seconds of work pinned to that leg (every step other
than the shard step) and the summed seconds of the shard steps in the measured
run. A leg with more pinned work gets fewer functions, so the expected leg
totals are as equal as possible. To rebalance the legs, change the table in a
table-only pull request; never move steps between legs in ci.yml.

Rules every leg relies on:
  * Every leg reads the same committed table and computes every leg's list
    before printing its own, so the legs always agree: each function runs on
    exactly one leg and no leg is empty.
  * A missing, malformed or wrong-length table, a uniform table (all zeros
    included), `shard_seconds_total == 0` or fewer functions than legs gives
    the equal split: line k (1-based, awk's NR) goes to leg k % total, byte
    for byte the split the step used before this script.
  * Exact `fractions.Fraction` arithmetic, so no leg can round differently.

Output: the leg's functions on stdout, one per line, and exactly one
`CI_SYSTEM_PYTHON_SHARD split=... reason=...` line on stderr. Exit 2 for an
invalid index or total, an unreadable function list or duplicate functions.
"""

from __future__ import annotations

import argparse
import json
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any

TABLE_SCHEMA = "ci_system_python_leg_load.v1"
MAX_PINNED_SECONDS = 36_000
MAX_SHARD_SECONDS_TOTAL = 2_000_000
MAX_LEG_TOTAL = 999
SHARD_LOG_PREFIX = "CI_SYSTEM_PYTHON_SHARD"


def _bounded_int(value: Any, low: int, high: int) -> bool:
	"""A plain int (bool rejected) in [low, high]."""
	return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def load_table(path: Path, total: int) -> tuple[dict[str, Any] | None, str]:
	"""The validated leg-load table and "ok", or None and the fallback reason.

	Reasons: `table_missing`, `table_malformed`, `table_length_mismatch`. Keys
	other than `schema`, `pinned_seconds` and `shard_seconds_total` (such as
	`source`) are ignored. Never raises.
	"""
	try:
		text = Path(path).read_text(encoding="utf-8")
	except FileNotFoundError:
		return None, "table_missing"
	except (OSError, UnicodeDecodeError, ValueError):
		return None, "table_malformed"
	try:
		data = json.loads(text)
	except (ValueError, RecursionError):
		return None, "table_malformed"
	if not isinstance(data, dict) or data.get("schema") != TABLE_SCHEMA:
		return None, "table_malformed"
	pinned = data.get("pinned_seconds")
	if not isinstance(pinned, list) or not all(_bounded_int(value, 0, MAX_PINNED_SECONDS) for value in pinned):
		return None, "table_malformed"
	shard_seconds_total = data.get("shard_seconds_total")
	if not _bounded_int(shard_seconds_total, 0, MAX_SHARD_SECONDS_TOTAL):
		return None, "table_malformed"
	if len(pinned) != total:
		return None, "table_length_mismatch"
	return {"pinned_seconds": list(pinned), "shard_seconds_total": shard_seconds_total}, "ok"


def leg_counts(n_functions: int, table: dict[str, Any], total: int) -> tuple[list[int] | None, str]:
	"""Functions per leg for a valid table, or None (equal split) and the reason.

	Equal-split reasons: `uniform_table`, `no_shard_seconds`,
	`too_few_functions`. Otherwise the reason is "ok" and the counts sum to
	`n_functions`, each at least 1.
	"""
	pinned = table["pinned_seconds"]
	if len(set(pinned)) <= 1:
		return None, "uniform_table"
	shard_seconds_total = table["shard_seconds_total"]
	if shard_seconds_total == 0:
		return None, "no_shard_seconds"
	if n_functions < total:
		return None, "too_few_functions"
	# Pinned load in function units (seconds per function c = S / n), plus the
	# one function every leg is guaranteed.
	load = [Fraction(value * n_functions, shard_seconds_total) + 1 for value in pinned]
	remaining = n_functions - total
	# Water-fill: the level L with sum(max(0, L - load_i)) == remaining.
	ordered = sorted(load)
	level = ordered[-1] + Fraction(remaining, total)
	running = Fraction(0)
	for active, lowest_loads in enumerate(ordered, start=1):
		running += lowest_loads
		candidate = (remaining + running) / active
		if active == total or candidate <= ordered[active]:
			level = candidate
			break
	alloc = [max(Fraction(0), level - value) for value in load]
	floors = [value.numerator // value.denominator for value in alloc]
	leftover = remaining - sum(floors)
	by_remainder = sorted(range(total), key=lambda leg: (-(alloc[leg] - floors[leg]), leg))
	for leg in by_remainder[:leftover]:
		floors[leg] += 1
	counts = [1 + value for value in floors]
	if sum(counts) != n_functions or min(counts) < 1:
		raise AssertionError(f"leg counts {counts} do not partition {n_functions} functions")
	return counts, "ok"


def assign(functions: list[str], total: int, counts: list[int] | None) -> list[list[str]]:
	"""Every leg's functions, in input order within a leg.

	counts None: line k (1-based) goes to leg k % total. Otherwise smooth
	weighted round-robin: each leg gets exactly counts[leg] functions, spread
	across the list.
	"""
	legs: list[list[str]] = [[] for _ in range(total)]
	if counts is None:
		for line_number, function in enumerate(functions, start=1):
			legs[line_number % total].append(function)
		return legs
	n_functions = len(functions)
	credit = [0] * total
	for function in functions:
		for leg in range(total):
			credit[leg] += counts[leg]
		chosen = max(range(total), key=lambda leg: (credit[leg], -leg))
		credit[chosen] -= n_functions
		legs[chosen].append(function)
	return legs


def _usage_error(message: str) -> int:
	print(f"ci_system_python_shard: {message}", file=sys.stderr)
	return 2


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--tests", required=True, help="file with one collected test function per line")
	parser.add_argument("--index", required=True, help="this leg's index (strategy.job-index)")
	parser.add_argument("--total", required=True, help="number of legs (strategy.job-total)")
	parser.add_argument("--table", required=True, help="the leg-load table (tests/ci_system_python_leg_load.json)")
	args = parser.parse_args(argv)
	try:
		total = int(args.total)
		index = int(args.index)
	except ValueError:
		return _usage_error(f"invalid index={args.index!r} total={args.total!r}")
	if not 1 <= total <= MAX_LEG_TOTAL or not 0 <= index < total:
		return _usage_error(f"invalid index={index} total={total}")
	try:
		text = Path(args.tests).read_text(encoding="utf-8")
	except (OSError, UnicodeDecodeError) as exc:
		return _usage_error(f"cannot read the function list ({exc})")
	functions = [line for line in text.split("\n") if line.strip()]
	if len(set(functions)) != len(functions):
		return _usage_error("the function list has duplicates")
	table, reason = load_table(Path(args.table), total)
	counts = None
	if table is not None:
		counts, reason = leg_counts(len(functions), table, total)
	legs = assign(functions, total, counts)
	leg = legs[index]
	if leg:
		sys.stdout.write("\n".join(leg) + "\n")
	split = "equal" if counts is None else "weighted"
	print(
		f"{SHARD_LOG_PREFIX} split={split} reason={reason} index={index} total={total} functions={len(functions)} leg_functions={len(leg)}",
		file=sys.stderr,
	)
	return 0


if __name__ == "__main__":
	sys.exit(main())
