"""Aggregates over partial indexes: recovering groups missing from the index."""


def test_group_by_full_table(engine):
    rows = engine.select("SELECT g, COUNT(*) AS c FROM t GROUP BY g")
    got = {r["g"]: r["c"] for r in rows}
    assert got == {"a": 3, "b": 2, "c": 2, "d": 2, "e": 1, None: 2}


def test_group_present_in_index_and_complement(engine):
    # group 'a' has rows inside the index (id 1) and outside it (ids 2,3):
    # the Append plan must merge both parts into one group
    plan = engine.explain("SELECT g, COUNT(*) AS c FROM t WHERE g = 'a' GROUP BY g")
    assert "Append" in plan and "ComplementScan" in plan
    rows = engine.select("SELECT g, COUNT(*) AS c, SUM(x) AS s FROM t WHERE g = 'a' GROUP BY g")
    assert rows == [{"g": "a", "c": 3, "s": 2}]  # 5 + (-3), NULL ignored


def test_group_missing_from_index_is_recovered(engine):
    # group 'c' has only NULL-x rows: entirely absent from the index
    plan = engine.explain("SELECT g, COUNT(*) AS c FROM t WHERE g = 'c' GROUP BY g")
    assert "Append" in plan and "ComplementScan" in plan
    rows = engine.select("SELECT g, COUNT(*) AS c FROM t WHERE g = 'c' GROUP BY g")
    assert rows == [{"g": "c", "c": 2}]


def test_null_group_key(engine):
    rows = engine.select("SELECT g, COUNT(*) AS c FROM t WHERE g IS NULL GROUP BY g")
    assert rows == [{"g": None, "c": 2}]


def test_empty_group_produces_no_row(engine):
    rows = engine.select("SELECT g, COUNT(*) AS c FROM t WHERE g = 'zzz' GROUP BY g")
    assert rows == []


def test_aggregate_without_group_by_on_empty_input(engine):
    rows = engine.select("SELECT COUNT(*) AS c, SUM(x) AS s, MIN(x) AS mn, MAX(x) AS mx FROM t WHERE x = 999")
    assert rows == [{"c": 0, "s": None, "mn": None, "mx": None}]


def test_count_star_vs_count_col(engine):
    rows = engine.select("SELECT COUNT(*) AS ca, COUNT(x) AS cx FROM t WHERE g = 'a'")
    assert rows == [{"ca": 3, "cx": 2}]  # one NULL x in group 'a'


def test_avg_min_max_ignore_nulls(engine):
    rows = engine.select("SELECT AVG(x) AS a, MIN(x) AS mn, MAX(x) AS mx FROM t WHERE g = 'a'")
    assert rows == [{"a": 1.0, "mn": -3, "mx": 5}]


def test_aggregate_fully_inside_index(engine):
    # x = 5 implies x > 0: pure IndexScan, no complement needed
    plan = engine.explain("SELECT g, COUNT(*) AS c FROM t WHERE x = 5 GROUP BY g")
    assert "IndexScan" in plan and "ComplementScan" not in plan
    rows = engine.select("SELECT g, COUNT(*) AS c FROM t WHERE x = 5 GROUP BY g")
    assert rows == [{"g": "a", "c": 1}]


def test_groups_sorted_with_null_last(engine):
    rows = engine.select("SELECT g, COUNT(*) AS c FROM t GROUP BY g")
    assert [r["g"] for r in rows] == ["a", "b", "c", "d", "e", None]
