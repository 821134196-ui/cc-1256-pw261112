"""Prepared statements: parameter-unknown fallback, parameter switching,
and replanning after index condition changes."""


def ids(rows):
    return sorted(r["id"] for r in rows)


# -- fallback when the parameter value is unknown --------------------------------

def test_generic_plan_falls_back_when_param_unknown(engine):
    engine.prepare("s", "SELECT id FROM t WHERE x = ?")
    generic = engine.explain_prepared("s")
    # x = ? cannot be proven to imply x > 0: safe fallback
    assert generic.startswith("SeqScan")


def test_parameter_switching_switches_plan(engine):
    engine.prepare("s", "SELECT id FROM t WHERE x = ?")
    # ? = 5:  x = 5 implies x > 0 -> index plan
    plan5 = engine.explain_execute("s", (5,))
    assert "IndexScan using idx_pos" in plan5
    assert ids(engine.execute("s", (5,))) == [1]
    # ? = -3: not implied -> index + complement plan
    plan_neg = engine.explain_execute("s", (-3,))
    assert "Append" in plan_neg and "ComplementScan" in plan_neg
    assert ids(engine.execute("s", (-3,))) == [2]


def test_null_parameter(engine):
    engine.prepare("s", "SELECT id FROM t WHERE x = ?")
    # x = NULL is always UNKNOWN: no rows, and no index can help
    assert engine.execute("s", (None,)) == []


def test_parameter_switching_with_aggregates(engine):
    engine.prepare("s", "SELECT g, COUNT(*) AS c FROM t WHERE x = ? GROUP BY g")
    assert engine.execute("s", (5,)) == [{"g": "a", "c": 1}]
    assert engine.execute("s", (-3,)) == [{"g": "a", "c": 1}]   # via complement
    assert engine.execute("s", (0,)) == [{"g": "b", "c": 1}]    # via complement
    assert engine.execute("s", (999,)) == []                    # empty: no groups


def test_wrong_param_count_rejected(engine):
    engine.prepare("s", "SELECT id FROM t WHERE x = ?")
    try:
        engine.execute("s", (1, 2))
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")


# -- index condition changes ------------------------------------------------------

def test_prepared_statement_survives_index_condition_change(engine):
    engine.drop_index("idx_g")  # leave only idx_pos for a focused scenario
    engine.prepare("s", "SELECT id FROM t WHERE x = 2")
    before = engine.explain_prepared("s")
    assert "IndexScan using idx_pos" in before
    assert ids(engine.execute("s")) == [8]

    engine.alter_index("idx_pos", "x > 4")  # x = 2 no longer covered

    after = engine.explain_prepared("s")
    assert "ComplementScan" in after        # replanned through the complement
    assert ids(engine.execute("s")) == [8]  # same rows as before the change


def test_param_plan_adapts_to_new_index_condition(engine):
    engine.drop_index("idx_g")  # leave only idx_pos for a focused scenario
    engine.prepare("s", "SELECT id FROM t WHERE x = ?")
    assert "IndexScan" in engine.explain_execute("s", (2,))
    engine.alter_index("idx_pos", "x > 4")
    # x = 2 is no longer implied by the new index condition
    assert "ComplementScan" in engine.explain_execute("s", (2,))
    # x = 5 still is
    assert "IndexScan" in engine.explain_execute("s", (5,))
    assert ids(engine.execute("s", (2,))) == [8]
    assert ids(engine.execute("s", (5,))) == [1]


def test_generic_plan_cache_is_invalidated(engine):
    engine.prepare("s", "SELECT id FROM t WHERE x = 2")
    engine.explain_prepared("s")
    gen_before = engine.prepared["s"].generation
    engine.alter_index("idx_pos", "x > 4")
    engine.explain_prepared("s")  # triggers replan
    assert engine.prepared["s"].generation > gen_before
    assert engine.prepared["s"].generation == engine.generation


def test_drop_index_falls_back_to_seqscan(engine):
    engine.prepare("s", "SELECT id FROM t WHERE x = 5")
    assert "IndexScan" in engine.explain_prepared("s")
    engine.drop_index("idx_pos")
    engine.drop_index("idx_g")
    assert engine.explain_prepared("s").startswith("SeqScan")
    assert ids(engine.execute("s")) == [1]


def test_results_identical_across_index_condition_change(engine):
    """Row-by-row results must not depend on the index condition."""
    engine.prepare("s", "SELECT g, COUNT(*) AS c FROM t WHERE x >= ? GROUP BY g")
    engine.prepare("p", "SELECT id FROM t WHERE x = ?")
    snapshots_before = (
        engine.execute("s", (0,)),
        engine.execute("s", (-10,)),
        engine.execute("p", (2,)),
        engine.execute("p", (None,)),
    )
    engine.alter_index("idx_pos", "x > 4 AND g IS NOT NULL")
    engine.alter_index("idx_g", "x >= 7")
    snapshots_after = (
        engine.execute("s", (0,)),
        engine.execute("s", (-10,)),
        engine.execute("p", (2,)),
        engine.execute("p", (None,)),
    )
    assert snapshots_before == snapshots_after
