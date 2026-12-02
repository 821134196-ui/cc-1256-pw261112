"""End-to-end: engine results vs a brute-force reference, row by row.

Random tables, random partial-index conditions, random queries (including
parameterized prepared statements).  Whatever plan the matcher picks --
IndexScan, Append+ComplementScan or SeqScan -- the rows must equal a direct
evaluation of the query over the whole table under 3VL filter semantics.
"""

import random

import pytest

from pim import Engine
from pim.expr import ev
from pim.parser import parse_select

X_VALS = [None, -7, -3, -1, 0, 1, 2, 3, 5, 8, 13, 21]
G_VALS = [None, "a", "b", "c", "d"]

INDEX_PREDS = [
    "x > 0",
    "x >= 3",
    "x < 10",
    "g = 'a'",
    "g IS NOT NULL",
    "x > 0 AND g <> 'q'",
    "x IS NOT NULL",
]
KEY_COLS = ["x", "g"]

SELECT_TEMPLATES = [
    "SELECT id FROM t WHERE x = {v}",
    "SELECT id FROM t WHERE x < {v}",
    "SELECT id FROM t WHERE x >= {v}",
    "SELECT id FROM t WHERE x <> {v}",
    "SELECT id FROM t WHERE x > {a} AND x < {b}",
    "SELECT id FROM t WHERE x IS NULL",
    "SELECT id FROM t WHERE x IS NOT NULL",
    "SELECT id FROM t WHERE g = '{g}'",
    "SELECT id FROM t WHERE g IS NULL",
    "SELECT id FROM t WHERE g = '{g}' AND x > {v}",
    "SELECT id FROM t WHERE x = {a} OR x = {b}",
    "SELECT id FROM t WHERE NOT (x < {v})",
    "SELECT id FROM t WHERE x = {v} AND g = '{g}'",
    "SELECT g, COUNT(*) AS c FROM t WHERE x >= {v} GROUP BY g",
    "SELECT g, COUNT(*) AS c, SUM(x) AS s FROM t WHERE g >= '{g}' GROUP BY g",
    "SELECT g, COUNT(*) AS c FROM t WHERE x = {v} GROUP BY g",
    "SELECT COUNT(*) AS c FROM t WHERE x <> {v}",
    "SELECT COUNT(*) AS c, AVG(x) AS a FROM t WHERE x > {v}",
    "SELECT g, MIN(x) AS mn, MAX(x) AS mx FROM t GROUP BY g",
]

PARAM_TEMPLATES = [
    ("SELECT id FROM t WHERE x = ?", 1),
    ("SELECT id FROM t WHERE x > ? AND x < ?", 2),
    ("SELECT g, COUNT(*) AS c FROM t WHERE x >= ? GROUP BY g", 1),
    ("SELECT g, COUNT(*) AS c FROM t WHERE g = ? GROUP BY g", 1),
]


def make_rows(rng, n):
    return [
        {"id": i, "g": rng.choice(G_VALS), "x": rng.choice(X_VALS)}
        for i in range(n)
    ]


def reference(rows, sql, params=()):
    """Brute-force: filter every row with 3VL, then project/aggregate."""
    q = parse_select(sql)
    pred = q.where
    matched = [r for r in rows if pred is None or ev(pred, r, params) is True]
    if not q.is_aggregate:
        return [{s.alias: r.get(s.name) for s in q.select} for r in matched]
    if q.group_by:
        groups = {}
        for r in matched:
            groups.setdefault(tuple(r.get(c) for c in q.group_by), []).append(r)
        items = sorted(groups.items(),
                       key=lambda kv: tuple((v is None, v) for v in kv[0]))
    else:
        items = [((), matched)]
    out = []
    for _, members in items:
        row = {}
        for s in q.select:
            if s.kind == "col":
                row[s.alias] = members[0].get(s.name)
            elif s.func == "count" and s.arg is None:
                row[s.alias] = len(members)
            else:
                nn = [m[s.arg] for m in members if m.get(s.arg) is not None]
                if s.func == "count":
                    row[s.alias] = len(nn)
                elif s.func == "sum":
                    row[s.alias] = sum(nn) if nn else None
                elif s.func == "min":
                    row[s.alias] = min(nn) if nn else None
                elif s.func == "max":
                    row[s.alias] = max(nn) if nn else None
                elif s.func == "avg":
                    row[s.alias] = sum(nn) / len(nn) if nn else None
        out.append(row)
    return out


def sort_rows(rows):
    return sorted(rows, key=lambda r: tuple((v is None, str(v)) for v in r.values()))


@pytest.mark.parametrize("seed", range(40))
def test_engine_matches_reference(seed):
    rng = random.Random(seed)
    rows = make_rows(rng, rng.choice([0, 1, 5, 30, 80]))
    e = Engine()
    e.create_table("t", ["id", "g", "x"])
    e.insert("t", rows)
    e.create_index("idx1", "t", rng.choice(KEY_COLS), rng.choice(INDEX_PREDS))
    e.create_index("idx2", "t", rng.choice(KEY_COLS), rng.choice(INDEX_PREDS))

    for _ in range(6):
        sql = rng.choice(SELECT_TEMPLATES).format(
            v=rng.choice(X_VALS[1:]), a=rng.choice(X_VALS[1:]),
            b=rng.choice(X_VALS[1:]), g=rng.choice(G_VALS[1:]),
        )
        got = e.select(sql)
        want = reference(rows, sql)
        assert sort_rows(got) == sort_rows(want), sql
        # GROUP BY output is additionally checked in engine order
        if "GROUP BY" in sql:
            assert got == want, sql


@pytest.mark.parametrize("seed", range(20))
def test_prepared_matches_reference(seed):
    rng = random.Random(10_000 + seed)
    rows = make_rows(rng, 40)
    e = Engine()
    e.create_table("t", ["id", "g", "x"])
    e.insert("t", rows)
    e.create_index("idx1", "t", rng.choice(KEY_COLS), rng.choice(INDEX_PREDS))

    for i, (sql, nparams) in enumerate(PARAM_TEMPLATES):
        e.prepare(f"s{i}", sql)
        for _ in range(4):
            params = tuple(
                rng.choice(X_VALS) if "g = ?" not in sql else rng.choice(G_VALS)
                for _ in range(nparams)
            )
            got = e.execute(f"s{i}", params)
            want = reference(rows, sql, params)
            assert sort_rows(got) == sort_rows(want), (sql, params)

        # index condition changes mid-life: results must not change
        e.alter_index("idx1", rng.choice(INDEX_PREDS))
        params = tuple(
            rng.choice(X_VALS) if "g = ?" not in sql else rng.choice(G_VALS)
            for _ in range(nparams)
        )
        got = e.execute(f"s{i}", params)
        want = reference(rows, sql, params)
        assert sort_rows(got) == sort_rows(want), (sql, params)
