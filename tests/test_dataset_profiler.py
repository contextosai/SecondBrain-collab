"""Tests for brain.datasets — loader, profiler, joiner, cleaner, sqlite_loader."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

import pytest

from brain.datasets.loader import load_dataset
from brain.datasets.profiler import profile_dataset, _infer_dtype
from brain.datasets.joiner import check_join
from brain.datasets.cleaner import clean_dataset
from brain.datasets.sqlite_loader import load_into_sqlite, load_file_into_sqlite


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def tmp(tmp_path: Path) -> Path:
    return tmp_path


def _write_csv(path: Path, rows: list[dict], headers: list[str] | None = None) -> Path:
    if not rows:
        path.write_text("", encoding="utf-8")
        return path
    hdrs = headers or list(rows[0].keys())
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=hdrs)
        w.writeheader()
        w.writerows(rows)
    return path


def _sample_rows() -> list[dict]:
    return [
        {"id": "1", "name": "Alice", "score": "95.5", "active": "true"},
        {"id": "2", "name": "Bob", "score": "80.0", "active": "false"},
        {"id": "3", "name": "Carol", "score": "72.3", "active": "true"},
    ]


# ===========================================================================
# Loader tests
# ===========================================================================


class TestLoader:
    def test_load_csv(self, tmp: Path) -> None:
        path = _write_csv(tmp / "data.csv", _sample_rows())
        rows, fmt = load_dataset(path)
        assert fmt == "csv"
        assert len(rows) == 3
        assert rows[0]["name"] == "Alice"

    def test_load_tsv(self, tmp: Path) -> None:
        path = tmp / "data.tsv"
        with open(path, "w", newline="") as f:
            f.write("a\tb\n1\t2\n3\t4\n")
        rows, fmt = load_dataset(path)
        assert fmt == "tsv"
        assert rows[0]["a"] == "1"

    def test_load_json_array(self, tmp: Path) -> None:
        path = tmp / "data.json"
        path.write_text(json.dumps([{"x": 1}, {"x": 2}]))
        rows, fmt = load_dataset(path)
        assert fmt == "json"
        assert len(rows) == 2

    def test_load_json_object(self, tmp: Path) -> None:
        path = tmp / "data.json"
        path.write_text(json.dumps({"key": "val"}))
        rows, fmt = load_dataset(path)
        assert rows == [{"key": "val"}]

    def test_load_jsonl(self, tmp: Path) -> None:
        path = tmp / "data.jsonl"
        path.write_text('{"a":1}\n{"a":2}\n')
        rows, fmt = load_dataset(path)
        assert fmt == "jsonl"
        assert len(rows) == 2

    def test_load_excel(self, tmp: Path) -> None:
        openpyxl = pytest.importorskip("openpyxl")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["id", "val"])
        ws.append([1, "hello"])
        path = tmp / "data.xlsx"
        wb.save(path)
        rows, fmt = load_dataset(path)
        assert fmt == "excel"
        assert len(rows) == 1
        assert str(rows[0]["id"]) == "1"

    def test_file_not_found(self, tmp: Path) -> None:
        with pytest.raises(ValueError, match="not found"):
            load_dataset(tmp / "missing.csv")

    def test_empty_csv(self, tmp: Path) -> None:
        path = tmp / "empty.csv"
        path.write_text("")
        rows, fmt = load_dataset(path)
        assert rows == []


# ===========================================================================
# Profiler tests
# ===========================================================================


class TestProfiler:
    def test_basic_profile(self, tmp: Path) -> None:
        path = _write_csv(tmp / "data.csv", _sample_rows())
        p = profile_dataset(path)
        assert p.rows == 3
        assert p.cols == 4
        assert p.format == "csv"
        assert p.path.endswith("data.csv")

    def test_candidate_key_detected(self, tmp: Path) -> None:
        path = _write_csv(tmp / "data.csv", _sample_rows())
        p = profile_dataset(path)
        assert "id" in p.candidate_keys

    def test_no_candidate_key_caveat(self, tmp: Path) -> None:
        # All columns have duplicates — no candidate key
        rows = [{"a": "x", "b": "y"}, {"a": "x", "b": "y"}]
        path = _write_csv(tmp / "data.csv", rows)
        p = profile_dataset(path)
        assert not p.candidate_keys
        assert any("candidate key" in c.lower() for c in p.caveats)

    def test_null_rate(self, tmp: Path) -> None:
        rows = [{"id": str(i), "val": "" if i % 2 else "ok"} for i in range(10)]
        path = _write_csv(tmp / "data.csv", rows)
        p = profile_dataset(path)
        val_col = next(c for c in p.columns if c.name == "val")
        assert val_col.null_count == 5
        assert abs(val_col.null_rate - 0.5) < 0.01

    def test_high_null_caveat(self, tmp: Path) -> None:
        rows = [{"id": str(i), "val": "" if i < 8 else "x"} for i in range(10)]
        path = _write_csv(tmp / "data.csv", rows)
        p = profile_dataset(path)
        assert any("null" in c.lower() for c in p.caveats)

    def test_dtype_int(self, tmp: Path) -> None:
        rows = [{"n": "1"}, {"n": "2"}, {"n": "3"}]
        path = _write_csv(tmp / "data.csv", rows)
        p = profile_dataset(path)
        assert p.columns[0].dtype == "int"

    def test_dtype_float(self, tmp: Path) -> None:
        rows = [{"x": "1.5"}, {"x": "2.5"}]
        path = _write_csv(tmp / "data.csv", rows)
        p = profile_dataset(path)
        assert p.columns[0].dtype == "float"

    def test_dtype_str(self, tmp: Path) -> None:
        rows = [{"s": "hello"}, {"s": "world"}]
        path = _write_csv(tmp / "data.csv", rows)
        p = profile_dataset(path)
        assert p.columns[0].dtype == "str"

    def test_min_max_numeric(self, tmp: Path) -> None:
        rows = [{"n": "10"}, {"n": "5"}, {"n": "20"}]
        path = _write_csv(tmp / "data.csv", rows)
        p = profile_dataset(path)
        col = p.columns[0]
        assert col.min_val == 5
        assert col.max_val == 20

    def test_sample_values(self, tmp: Path) -> None:
        path = _write_csv(tmp / "data.csv", _sample_rows())
        p = profile_dataset(path)
        name_col = next(c for c in p.columns if c.name == "name")
        assert len(name_col.sample_values) > 0

    def test_small_dataset_caveat(self, tmp: Path) -> None:
        rows = [{"id": str(i)} for i in range(3)]
        path = _write_csv(tmp / "data.csv", rows)
        p = profile_dataset(path)
        assert any("small" in c.lower() or "row" in c.lower() for c in p.caveats)

    def test_empty_dataset(self, tmp: Path) -> None:
        path = tmp / "empty.csv"
        path.write_text("")
        p = profile_dataset(path)
        assert p.rows == 0
        assert any("empty" in c.lower() for c in p.caveats)

    def test_to_dict_json(self, tmp: Path) -> None:
        path = _write_csv(tmp / "data.csv", _sample_rows())
        p = profile_dataset(path)
        d = p.to_dict()
        assert "columns" in d
        j = p.to_json()
        parsed = json.loads(j)
        assert parsed["rows"] == 3

    def test_infer_dtype_bool(self) -> None:
        assert _infer_dtype(["true", "false", "true"]) == "bool"

    def test_infer_dtype_empty(self) -> None:
        assert _infer_dtype([]) == "str"


# ===========================================================================
# Joiner tests
# ===========================================================================


class TestJoiner:
    def test_perfect_1to1(self, tmp: Path) -> None:
        left_rows = [{"id": "1", "a": "x"}, {"id": "2", "a": "y"}]
        right_rows = [{"id": "1", "b": "p"}, {"id": "2", "b": "q"}]
        left_path = _write_csv(tmp / "left.csv", left_rows)
        right_path = _write_csv(tmp / "right.csv", right_rows)
        jr = check_join(left_path, right_path, "id")
        assert jr.matched_rows == 2
        assert jr.left_orphans == 0
        assert jr.right_orphans == 0
        assert jr.cardinality == "1:1"
        assert jr.match_rate_left == 1.0
        assert not jr.caveats

    def test_orphan_left(self, tmp: Path) -> None:
        left_rows = [{"id": "1"}, {"id": "2"}, {"id": "3"}]
        right_rows = [{"id": "1"}, {"id": "2"}]
        left_path = _write_csv(tmp / "l.csv", left_rows)
        right_path = _write_csv(tmp / "r.csv", right_rows)
        jr = check_join(left_path, right_path, "id")
        assert jr.left_orphans == 1
        assert any("left" in c.lower() for c in jr.caveats)

    def test_cardinality_1n(self, tmp: Path) -> None:
        left_rows = [{"id": "1"}, {"id": "2"}]
        right_rows = [{"id": "1"}, {"id": "1"}, {"id": "2"}]
        left_path = _write_csv(tmp / "l.csv", left_rows)
        right_path = _write_csv(tmp / "r.csv", right_rows)
        jr = check_join(left_path, right_path, "id")
        assert jr.cardinality == "1:N"

    def test_cardinality_mn(self, tmp: Path) -> None:
        left_rows = [{"id": "1"}, {"id": "1"}, {"id": "2"}]
        right_rows = [{"id": "1"}, {"id": "1"}]
        left_path = _write_csv(tmp / "l.csv", left_rows)
        right_path = _write_csv(tmp / "r.csv", right_rows)
        jr = check_join(left_path, right_path, "id")
        assert jr.cardinality == "M:N"
        assert any("M:N" in c for c in jr.caveats)

    def test_missing_key_caveat(self, tmp: Path) -> None:
        left_rows = [{"id": "1"}]
        right_rows = [{"other": "1"}]
        left_path = _write_csv(tmp / "l.csv", left_rows)
        right_path = _write_csv(tmp / "r.csv", right_rows)
        jr = check_join(left_path, right_path, "id")
        assert any("not found" in c.lower() for c in jr.caveats)

    def test_to_dict(self, tmp: Path) -> None:
        left_rows = [{"id": "1"}]
        right_rows = [{"id": "1"}]
        left_path = _write_csv(tmp / "l.csv", left_rows)
        right_path = _write_csv(tmp / "r.csv", right_rows)
        jr = check_join(left_path, right_path, "id")
        d = jr.to_dict()
        assert "cardinality" in d
        assert "match_rate_left" in d


# ===========================================================================
# Cleaner tests
# ===========================================================================


class TestCleaner:
    def test_dedup(self, tmp: Path) -> None:
        rows = [{"a": "1", "b": "x"}, {"a": "1", "b": "x"}, {"a": "2", "b": "y"}]
        inp = _write_csv(tmp / "inp.csv", rows)
        out = tmp / "out.csv"
        result = clean_dataset(inp, out)
        assert result.duplicates_removed == 1
        assert result.rows_after == 2

    def test_fill_null(self, tmp: Path) -> None:
        rows = [{"a": "1", "b": ""}, {"a": "2", "b": "ok"}]
        inp = _write_csv(tmp / "inp.csv", rows)
        out = tmp / "out.csv"
        result = clean_dataset(inp, out, fill_null="N/A", dedup=False)
        assert result.nulls_filled == 1
        # Verify output file
        output_rows, _ = load_dataset(out)
        assert output_rows[0]["b"] == "N/A"

    def test_strip_whitespace(self, tmp: Path) -> None:
        rows = [{"a": "  hello  ", "b": " world "}]
        inp = _write_csv(tmp / "inp.csv", rows)
        out = tmp / "out.csv"
        clean_dataset(inp, out, dedup=False)
        output_rows, _ = load_dataset(out)
        assert output_rows[0]["a"] == "hello"
        assert output_rows[0]["b"] == "world"

    def test_output_file_written(self, tmp: Path) -> None:
        rows = [{"x": "1"}, {"x": "2"}]
        inp = _write_csv(tmp / "inp.csv", rows)
        out = tmp / "subdir" / "out.csv"
        result = clean_dataset(inp, out)
        assert out.exists()
        assert result.rows_after == 2

    def test_no_dedup(self, tmp: Path) -> None:
        rows = [{"a": "1"}, {"a": "1"}]
        inp = _write_csv(tmp / "inp.csv", rows)
        out = tmp / "out.csv"
        result = clean_dataset(inp, out, dedup=False)
        assert result.duplicates_removed == 0
        assert result.rows_after == 2

    def test_to_dict(self, tmp: Path) -> None:
        rows = [{"a": "1"}]
        inp = _write_csv(tmp / "inp.csv", rows)
        out = tmp / "out.csv"
        result = clean_dataset(inp, out)
        d = result.to_dict()
        assert "rows_before" in d
        assert "ops_applied" in d


# ===========================================================================
# SQLite loader tests
# ===========================================================================


class TestSQLiteLoader:
    def test_load_rows(self, tmp: Path) -> None:
        rows = [{"id": "1", "val": "hello"}, {"id": "2", "val": "world"}]
        db = tmp / "test.db"
        result = load_into_sqlite(rows, "mytable", db_path=db)
        assert result == db
        con = sqlite3.connect(db)
        cur = con.execute("SELECT COUNT(*) FROM mytable")
        assert cur.fetchone()[0] == 2
        con.close()

    def test_temp_file_created_when_no_path(self) -> None:
        rows = [{"a": "1"}]
        db = load_into_sqlite(rows, "t")
        assert db.exists()
        db.unlink()

    def test_integer_type_inferred(self, tmp: Path) -> None:
        rows = [{"n": "42"}, {"n": "7"}]
        db = tmp / "t.db"
        load_into_sqlite(rows, "nums", db_path=db)
        con = sqlite3.connect(db)
        cur = con.execute("SELECT typeof(n) FROM nums LIMIT 1")
        col_type = cur.fetchone()[0]
        con.close()
        assert col_type == "integer"

    def test_load_file_into_sqlite(self, tmp: Path) -> None:
        path = _write_csv(tmp / "data.csv", _sample_rows())
        db, table_name = load_file_into_sqlite(path, db_path=tmp / "out.db")
        assert db.exists()
        assert table_name == "data"
        con = sqlite3.connect(db)
        cur = con.execute(f"SELECT COUNT(*) FROM {table_name}")
        assert cur.fetchone()[0] == 3
        con.close()

    def test_empty_rows(self, tmp: Path) -> None:
        db = tmp / "empty.db"
        result = load_into_sqlite([], "t", db_path=db)
        assert result.exists()
