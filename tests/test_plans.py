"""Plan selection: implication, equivalence, complement plans, cost model."""

from pim import Engine


def ids(rows):
    return sorted(r["id"] for r in rows)


# -- implication -> IndexScan -------------------------------------------------

def test_point_query_uses_index(engine):
    plan = engine.explain("SELECT id FROM t WHERE x = 5")
    assert "IndexScan using idx_pos" in plan
    assert "SeqScan" not in plan
    assert ids(engine.select("SELECT id FROM t WHERE x = 5")) == [1]


def test_equivalent_predicates_use_index(engine):
    # expression equivalence: flipped operands, NOT-pushing, AND reordering
    for sql in (
        "SELECT id FROM t WHERE 5 = x",
        "SELECT id FROM t WHERE NOT (x <> 5)",
        "SELECT id FROM t WHERE x = 5 AND TRUE",
    ):
        plan = engine.explain(sql)
        assert "IndexScan using idx_pos" in plan, sql
        assert ids(engine.select(sql)) == [1], sql


def test_range_implication_uses_index(engine):
    plan = engine.explain("SELECT id FROM t WHERE x >= 2 AND x <= 9")
    assert "IndexScan" in plan
    assert ids(engine.select("SELECT id FROM t WHERE x >= 2 AND x <= 9")) == [1, 4, 8, 9, 11]


def test_and_weakening_uses_index(engine):
    plan = engine.explain("SELECT id FROM t WHERE x > 0 AND g = 'a'")
    assert "IndexScan" in plan
    assert ids(engine.select("SELECT id FROM t WHERE x > 0 AND g = 'a'")) == [1]


# -- no implication -> fallback or complement plan ------------------------------

def test_non_implied_point_query_uses_append(engine):
    plan = engine.explain("SELECT id FROM t WHERE x = -3")
    assert "Append" in plan
    assert "IndexScan using idx_pos" in plan
    assert "ComplementScan using idx_pos" in plan
    assert ids(engine.select("SELECT id FROM t WHERE x = -3")) == [2]


def test_is_null_query_finds_rows_in_complement(engine):
    # NULL x -> index predicate UNKNOWN -> those rows are NOT in the index
    plan = engine.explain("SELECT id FROM t WHERE x IS NULL")
    assert "ComplementScan" in plan
    assert ids(engine.select("SELECT id FROM t WHERE x IS NULL")) == [3, 6, 7, 12]


def test_non_selective_query_falls_back_to_seqscan(engine):
    # x <> 5 matches nearly every non-NULL row: Append (1.2*5 + 7) > SeqScan (12)
    plan = engine.explain("SELECT id FROM t WHERE x <> 5")
    assert plan.startswith("SeqScan")
    # 3VL: NULL-x rows (3,6,7,12) make the predicate UNKNOWN and are dropped
    assert ids(engine.select("SELECT id FROM t WHERE x <> 5")) == [2, 4, 5, 8, 9, 10, 11]


def test_no_where_clause_uses_seqscan(engine):
    plan = engine.explain("SELECT id FROM t")
    assert plan.startswith("SeqScan")
    assert len(engine.select("SELECT id FROM t")) == 12


# -- cost model -----------------------------------------------------------------

def big_engine():
    e = Engine()
    e.create_table("t", ["id", "x"])
    e.insert("t", [{"id": i, "x": i} for i in range(200)])
    e.create_index("idx", "t", "x", "x >= 0")  # covers every row
    return e


def test_index_wins_when_selective():
    e = big_engine()
    plan = e.explain("SELECT id FROM t WHERE x = 5")
    assert "IndexScan using idx" in plan
    # cost shown for the index plan is far below a full scan (200.00)
    assert "cost=1.20" in plan


def test_seqscan_wins_when_match_is_nearly_whole_table():
    e = big_engine()
    # x >= 1 implies x >= 0, so the index is *usable* -- but scanning 199
    # rows through the index costs more than one sequential pass
    plan = e.explain("SELECT id FROM t WHERE x >= 1")
    assert plan.startswith("SeqScan")
    assert "cost=200.00" in plan
    assert len(e.select("SELECT id FROM t WHERE x >= 1")) == 199


def test_planner_picks_cheapest_candidate():
    from pim.parser import parse_select
    from pim.planner import plan_query, SeqScan

    e = big_engine()
    table = e.tables["t"]
    idxs = [i for i in e.indexes.values()]
    for sql, want_seq in (("SELECT id FROM t WHERE x = 5", False),
                          ("SELECT id FROM t WHERE x >= 1", True)):
        q = parse_select(sql)
        plan = plan_query(q, table, idxs)
        assert isinstance(plan, SeqScan) == want_seq
        seq_cost = len(table.rows)
        if want_seq:
            assert plan.cost <= seq_cost
        else:
            assert plan.cost < seq_cost


def test_empty_constraint_costs_nothing(engine):
    # contradictory range: index part examines 0 rows, complement does the work
    plan = engine.explain("SELECT id FROM t WHERE x > 5 AND x < 2")
    assert "EMPTY" in plan
    assert engine.select("SELECT id FROM t WHERE x > 5 AND x < 2") == []
