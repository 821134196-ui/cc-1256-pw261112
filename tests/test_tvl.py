"""Three-valued logic: truth tables, legacy filter semantics, complement."""

from pim import Engine
from pim.expr import And, Col, Not, Or, ev, legacy_filter
from pim.parser import parse_predicate

T, F, U = True, False, None


def test_and_truth_table():
    e = And((Col("a"), Col("b")))
    cases = {
        (T, T): T, (T, F): F, (T, U): U,
        (F, T): F, (F, F): F, (F, U): F,
        (U, T): U, (U, F): F, (U, U): U,
    }
    for (a, b), want in cases.items():
        assert ev(e, {"a": a, "b": b}) is want


def test_or_truth_table():
    e = Or((Col("a"), Col("b")))
    cases = {
        (T, T): T, (T, F): T, (T, U): T,
        (F, T): T, (F, F): F, (F, U): U,
        (U, T): T, (U, F): U, (U, U): U,
    }
    for (a, b), want in cases.items():
        assert ev(e, {"a": a, "b": b}) is want


def test_not_truth_table():
    e = Not(Col("a"))
    assert ev(e, {"a": T}) is F
    assert ev(e, {"a": F}) is T
    assert ev(e, {"a": U}) is U


def test_comparison_with_null_is_unknown():
    assert ev(parse_predicate("x = 5"), {"x": None}) is None
    assert ev(parse_predicate("x <> 5"), {"x": None}) is None
    assert ev(parse_predicate("x < 5"), {"x": None}) is None
    assert ev(parse_predicate("5 < x"), {"x": None}) is None


def test_legacy_filter_keeps_only_true():
    rows = [{"x": 5}, {"x": -1}, {"x": None}]
    kept = legacy_filter(rows, parse_predicate("x > 0"))
    assert kept == [{"x": 5}]  # FALSE and UNKNOWN are both rejected


def test_is_not_true_captures_false_and_unknown():
    pred = parse_predicate("x > 0")
    not_true = parse_predicate("x > 0 IS NOT TRUE")
    rows = [{"x": 5}, {"x": -1}, {"x": None}]
    assert legacy_filter(rows, not_true) == [{"x": -1}, {"x": None}]
    # TRUE-part and NOT-TRUE-part partition the table
    assert legacy_filter(rows, pred) + legacy_filter(rows, not_true) == rows


def test_index_complement_matches_is_not_true():
    """The physical complement (rowid set) equals the logical IS NOT TRUE set."""
    e = Engine()
    e.create_table("t", ["id", "x"])
    e.insert("t", [{"id": i, "x": x} for i, x in
                   enumerate([3, -2, None, 0, 7, None, -9])])
    e.create_index("idx", "t", "x", "x > 0")
    idx = e.indexes["idx"]
    table = e.tables["t"]
    by_set = {table.rows[r]["id"] for r in idx.complement_rids()}
    by_logic = {
        r["id"] for r in table.rows
        if ev(idx.predicate, r) is not True
    }
    assert by_set == by_logic == {1, 2, 3, 5, 6}
    # indexed rows are exactly the TRUE rows
    assert {table.rows[r]["id"] for r in idx.indexed_rids} == {0, 4}
