#!/usr/bin/env python3
"""scripts/ci_system_python_shard.py: the weighted tests-system-python split (#12256).

Stdlib plus pytest only: tests-system-python runs this file on the runner's
own /usr/bin/python3.
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "ci_system_python_shard.py"
TABLE = REPO_ROOT / "tests" / "ci_system_python_leg_load.json"
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import ci_system_python_shard as shard  # noqa: E402

TOTAL = 32


def _functions(count: int) -> list[str]:
	return [f"tests/test_mod_{index % 41}.py::test_case_{index}" for index in range(count)]


def _equal_split(functions: list[str], total: int, leg: int) -> list[str]:
	return [function for line_number, function in enumerate(functions, 1) if line_number % total == leg]


def _table(pinned: list[int], shard_seconds_total: int) -> dict:
	return {"schema": shard.TABLE_SCHEMA, "pinned_seconds": pinned, "shard_seconds_total": shard_seconds_total}


def _legs_for(functions: list[str], table: dict, total: int) -> list[list[str]]:
	counts, _reason = shard.leg_counts(len(functions), table, total)
	return shard.assign(functions, total, counts)


def _assert_partition(functions: list[str], legs: list[list[str]]) -> None:
	flat = [function for leg in legs for function in leg]
	assert len(flat) == len(set(flat)) == len(functions)
	assert set(flat) == set(functions)
	assert all(legs), [len(leg) for leg in legs]
	position = {function: index for index, function in enumerate(functions)}
	for leg in legs:
		assert [position[function] for function in leg] == sorted(position[function] for function in leg)


def test_committed_table_gives_a_weighted_partition() -> None:
	table, reason = shard.load_table(TABLE, TOTAL)
	assert reason == "ok" and table is not None
	# The committed table holds the measured means (#12256), so it must weight.
	assert len(set(table["pinned_seconds"])) > 1 and table["shard_seconds_total"] > 0
	functions = _functions(11_617)
	counts, split_reason = shard.leg_counts(len(functions), table, TOTAL)
	assert split_reason == "ok" and counts is not None
	legs = shard.assign(functions, TOTAL, counts)
	_assert_partition(functions, legs)
	assert [len(leg) for leg in legs] == counts
	pinned = table["pinned_seconds"]
	assert counts[pinned.index(max(pinned))] < counts[pinned.index(min(pinned))]


def test_uniform_table_gives_the_equal_split_byte_for_byte() -> None:
	functions = _functions(11_617)
	counts, split_reason = shard.leg_counts(len(functions), _table([0] * TOTAL, 0), TOTAL)
	assert counts is None and split_reason == "uniform_table"
	legs = shard.assign(functions, TOTAL, counts)
	_assert_partition(functions, legs)
	for leg in range(TOTAL):
		assert legs[leg] == _equal_split(functions, TOTAL, leg)


@pytest.mark.parametrize("seed", range(12))
def test_random_tables_partition_and_favour_lighter_legs(seed: int) -> None:
	rng = random.Random(seed)
	total = rng.choice([2, 5, 17, 32])
	count = rng.choice([total, total + 1, total + 7, 500, 11_000])
	functions = _functions(count)
	pinned = [rng.randint(0, 900) for _ in range(total)]
	if len(set(pinned)) == 1:
		pinned[0] += 1
	table = _table(pinned, rng.randint(1, 32 * 900))
	counts, reason = shard.leg_counts(count, table, total)
	assert reason == "ok" and counts is not None
	assert sum(counts) == count and min(counts) >= 1
	legs = shard.assign(functions, total, counts)
	_assert_partition(functions, legs)
	assert [len(leg) for leg in legs] == counts
	for heavier in range(total):
		for lighter in range(total):
			if pinned[heavier] > pinned[lighter]:
				assert counts[heavier] <= counts[lighter], (pinned, counts)
	# Deterministic: the same input gives the same output.
	assert _legs_for(functions, table, total) == legs


def test_weighted_split_evens_out_expected_leg_totals() -> None:
	pinned = [0, 600] * 16
	functions = _functions(3_200)
	table = _table(pinned, 32 * 600)
	counts, reason = shard.leg_counts(len(functions), table, TOTAL)
	assert reason == "ok" and counts is not None
	seconds_per_function = table["shard_seconds_total"] / len(functions)
	expected = [pinned[leg] + counts[leg] * seconds_per_function for leg in range(TOTAL)]
	assert max(expected) - min(expected) <= 2 * seconds_per_function
	assert counts[0] > counts[1]


def test_a_huge_pinned_leg_still_gets_one_function() -> None:
	pinned = [0] * TOTAL
	pinned[3] = shard.MAX_PINNED_SECONDS
	counts, reason = shard.leg_counts(TOTAL + 5, _table(pinned, 60), TOTAL)
	assert reason == "ok" and counts is not None
	assert counts[3] == 1 and sum(counts) == TOTAL + 5


@pytest.mark.parametrize("count, shard_seconds_total, reason", [(TOTAL - 1, 600, "too_few_functions"), (500, 0, "no_shard_seconds")])
def test_equal_split_fallbacks_for_a_valid_table(count: int, shard_seconds_total: int, reason: str) -> None:
	pinned = list(range(TOTAL))
	counts, got = shard.leg_counts(count, _table(pinned, shard_seconds_total), TOTAL)
	assert counts is None and got == reason


def _run(tmp_path: Path, table_text: str | None, *, index: str = "3", total: str = str(TOTAL), functions: list[str] | None = None) -> subprocess.CompletedProcess:
	tests_file = tmp_path / "tests.txt"
	tests_file.write_text("\n".join(functions if functions is not None else _functions(1_000)) + "\n", encoding="utf-8")
	table_path = tmp_path / "table.json"
	if table_text is not None:
		table_path.write_text(table_text, encoding="utf-8")
	return subprocess.run(
		[sys.executable, str(SCRIPT), "--tests", str(tests_file), "--index", index, "--total", total, "--table", str(table_path)],
		capture_output=True, text=True, check=False, timeout=60,
	)


VALID = _table(list(range(TOTAL)), 9_000)
INVALID_TABLES = {
	"missing": (None, "table_missing"),
	"bad_json": ("{not json", "table_malformed"),
	"not_object": ("[]", "table_malformed"),
	"wrong_schema": (json.dumps({**VALID, "schema": "other.v1"}), "table_malformed"),
	"wrong_length": (json.dumps({**VALID, "pinned_seconds": [5] * (TOTAL - 1)}), "table_length_mismatch"),
	"bool_value": (json.dumps({**VALID, "pinned_seconds": [True] + [5] * (TOTAL - 1)}), "table_malformed"),
	"negative_value": (json.dumps({**VALID, "pinned_seconds": [-1] + [5] * (TOTAL - 1)}), "table_malformed"),
	"huge_value": (json.dumps({**VALID, "pinned_seconds": [shard.MAX_PINNED_SECONDS + 1] + [5] * (TOTAL - 1)}), "table_malformed"),
	"float_value": (json.dumps({**VALID, "pinned_seconds": [1.5] + [5] * (TOTAL - 1)}), "table_malformed"),
	"bad_shard_total": (json.dumps({**VALID, "shard_seconds_total": "9000"}), "table_malformed"),
	"zero_shard_total": (json.dumps({**VALID, "shard_seconds_total": 0}), "no_shard_seconds"),
}


@pytest.mark.parametrize("case", sorted(INVALID_TABLES))
def test_invalid_tables_fall_back_to_the_equal_split(tmp_path: Path, case: str) -> None:
	table_text, reason = INVALID_TABLES[case]
	result = _run(tmp_path, table_text)
	assert result.returncode == 0, result.stderr
	expected = _equal_split(_functions(1_000), TOTAL, 3)
	assert result.stdout.splitlines() == expected
	assert result.stderr.strip().splitlines() == [
		f"CI_SYSTEM_PYTHON_SHARD split=equal reason={reason} index=3 total={TOTAL} functions=1000 leg_functions={len(expected)}"
	]


def test_cli_prints_only_the_legs_functions_for_a_weighted_table(tmp_path: Path) -> None:
	functions = _functions(1_000)
	result = _run(tmp_path, json.dumps(VALID), functions=functions)
	assert result.returncode == 0, result.stderr
	assert result.stdout.splitlines() == _legs_for(functions, VALID, TOTAL)[3]
	assert "CI_SYSTEM_PYTHON_SHARD split=weighted reason=ok index=3 total=32 functions=1000 " in result.stderr


def test_cli_uniform_table_matches_awk(tmp_path: Path) -> None:
	result = _run(tmp_path, json.dumps(_table([0] * TOTAL, 0)), index="0")
	assert result.returncode == 0, result.stderr
	assert result.stdout.splitlines() == _equal_split(_functions(1_000), TOTAL, 0)
	assert "split=equal reason=uniform_table index=0" in result.stderr


def test_cli_committed_table_is_weighted(tmp_path: Path) -> None:
	functions = _functions(1_000)
	result = _run(tmp_path, TABLE.read_text(encoding="utf-8"), index="0", functions=functions)
	assert result.returncode == 0, result.stderr
	table, _reason = shard.load_table(TABLE, TOTAL)
	assert result.stdout.splitlines() == _legs_for(functions, table, TOTAL)[0]
	assert "split=weighted reason=ok index=0" in result.stderr


@pytest.mark.parametrize("index, total", [("32", "32"), ("-1", "32"), ("x", "32"), ("0", "0"), ("0", "1000")])
def test_cli_rejects_an_invalid_index_or_total(tmp_path: Path, index: str, total: str) -> None:
	result = _run(tmp_path, json.dumps(VALID), index=index, total=total)
	assert result.returncode == 2
	assert result.stdout == ""


def test_cli_rejects_duplicate_functions(tmp_path: Path) -> None:
	result = _run(tmp_path, json.dumps(VALID), functions=["tests/a.py::t", "tests/a.py::t"])
	assert result.returncode == 2
	assert result.stdout == ""
