"""Query planner: matches queries against partial indexes and costs plans.

For every partial index on the queried table the planner asks the implication
prover whether the (canonicalized, parameter-bound) query predicate implies
the index predicate:

* **proven**   -> every matching row is in the index: an ``IndexScan``
  (optionally restricted by a key constraint) is a valid candidate.
* **not proven** -> matching rows may live both inside and outside the index.
  The index is still usable via an ``Append`` of an ``IndexScan`` (covered
  rows) and a ``ComplementScan`` (rows where the index predicate IS NOT TRUE).
  This is what lets aggregate queries recover groups that are missing from
  the index.  A plain ``SeqScan`` is always a candidate too.

Costs (per examined row, in arbitrary units):

    SeqScan         rows * SEQ_ROW
    IndexScan       matched * (IDX_FETCH + IDX_KEY)
    ComplementScan  complement_rows * COMP_ROW   (complement is addressable
                                                 through index metadata)
    Append          children + rows * APPEND_ROW
    Aggregate       child + rows * AGG_ROW

The cheapest candidate wins; ties break toward IndexScan, then Append, then
SeqScan.  When a parameter is unbound the prover cannot prove implication, so
the generic (prepared) plan falls back to a safe scan; binding the parameter
at EXECUTE time may unlock an index plan.
"""

from __future__ import annotations

from dataclasses import dataclass

from .expr import And, Cmp, Col, Const, Expr, IsNull, TRUE, canon, to_str
from .match import implies
from .storage import KeyConstraint, PartialIndex, Table

SEQ_ROW = 1.0
IDX_FETCH = 1.0
IDX_KEY = 0.2
COMP_ROW = 1.0
APPEND_ROW = 0.05
AGG_ROW = 0.2


# ---------------------------------------------------------------------------
# Plan nodes
# ---------------------------------------------------------------------------

class Plan:
    cost: float
    rows: int

    def explain(self, indent=0) -> str:
        raise NotImplementedError


@dataclass
class SeqScan(Plan):
    table: Table
    filter: Expr
    cost: float
    rows: int

    def explain(self, indent=0):
        pad = "  " * indent
        return (
            f"{pad}SeqScan on {self.table.name}  "
            f"(cost={self.cost:.2f} rows={self.rows})  filter: {to_str(self.filter)}"
        )


@dataclass
class IndexScan(Plan):
    index: PartialIndex
    constraint: KeyConstraint
    filter: Expr
    cost: float
    rows: int

    def explain(self, indent=0):
        pad = "  " * indent
        return (
            f"{pad}IndexScan using {self.index.name} on {self.index.table.name}  "
            f"(cost={self.cost:.2f} rows={self.rows})  "
            f"key: {self.constraint.desc}  filter: {to_str(self.filter)}"
        )


@dataclass
class ComplementScan(Plan):
    index: PartialIndex
    filter: Expr
    cost: float
    rows: int

    def explain(self, indent=0):
        pad = "  " * indent
        return (
            f"{pad}ComplementScan using {self.index.name} on {self.index.table.name}  "
            f"(cost={self.cost:.2f} rows={self.rows})  "
            f"keeps rows where {to_str(self.index.predicate)} IS NOT TRUE  "
            f"filter: {to_str(self.filter)}"
        )


@dataclass
class Append(Plan):
    children: list
    cost: float
    rows: int

    def explain(self, indent=0):
        pad = "  " * indent
        lines = [f"{pad}Append  (cost={self.cost:.2f} rows={self.rows})"]
        for c in self.children:
            lines.append(c.explain(indent + 1))
        return "\n".join(lines)


@dataclass
class Aggregate(Plan):
    child: Plan
    group_by: tuple
    aggs: tuple  # SelectItems of kind 'agg'
    cost: float
    rows: int

    def explain(self, indent=0):
        pad = "  " * indent
        gb = ", ".join(self.group_by) if self.group_by else "(none)"
        aggs = ", ".join(
            f"{a.func}({a.arg or '*'})" for a in self.aggs
        ) or "(none)"
        lines = [
            f"{pad}Aggregate  (cost={self.cost:.2f} rows={self.rows})  "
            f"group by: {gb}  aggs: {aggs}"
        ]
        lines.append(self.child.explain(indent + 1))
        return "\n".join(lines)


def explain_plan(plan: Plan) -> str:
    return plan.explain()


# ---------------------------------------------------------------------------
# Key constraint extraction
# ---------------------------------------------------------------------------

def extract_constraint(where: Expr, key_col: str) -> KeyConstraint:
    """Pull a restriction on ``key_col`` out of a canonicalized predicate."""
    con = KeyConstraint()
    terms = where.terms if isinstance(where, And) else (where,)
    parts = []
    for t in terms:
        if con.kind == "empty":
            break
        if (
            isinstance(t, Cmp)
            and isinstance(t.left, Col)
            and t.left.name == key_col
            and isinstance(t.right, Const)
            and t.right.value is not None
            and t.op != "<>"
        ):
            v = t.right.value
            if con.kind == "null":
                con.kind = "empty"  # IS NULL conflicts with any range
                continue
            con.kind = "range"
            parts.append(f"{key_col} {t.op} {to_str(t.right)}")
            if t.op == "=":
                if con.lo is not None and (v < con.lo or (v == con.lo and not con.lo_closed)):
                    con.kind = "empty"
                if con.hi is not None and (v > con.hi or (v == con.hi and not con.hi_closed)):
                    con.kind = "empty"
                con.lo = con.hi = v
                con.lo_closed = con.hi_closed = True
            elif t.op in (">", ">="):
                closed = t.op == ">="
                if con.lo is None or v > con.lo:
                    con.lo, con.lo_closed = v, closed
                elif v == con.lo:
                    con.lo_closed = con.lo_closed and closed
            else:  # < or <=
                closed = t.op == "<="
                if con.hi is None or v < con.hi:
                    con.hi, con.hi_closed = v, closed
                elif v == con.hi:
                    con.hi_closed = con.hi_closed and closed
            if (
                con.kind == "range"
                and con.lo is not None
                and con.hi is not None
                and (con.lo > con.hi or (con.lo == con.hi and not (con.lo_closed and con.hi_closed)))
            ):
                con.kind = "empty"
        elif (
            isinstance(t, IsNull)
            and not t.negated
            and isinstance(t.child, Col)
            and t.child.name == key_col
        ):
            if con.kind == "all":
                con.kind = "null"
                parts.append(f"{key_col} IS NULL")
            else:
                con.kind = "empty"  # IS NULL conflicts with a range
    if con.kind == "empty":
        con.desc = "EMPTY"
    elif parts:
        con.desc = " AND ".join(parts)
    return con


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

def _rank(plan: Plan) -> int:
    if isinstance(plan, IndexScan):
        return 0
    if isinstance(plan, Append):
        return 1
    return 2


def plan_query(query, table: Table, indexes) -> Plan:
    where = canon(query.where) if query.where is not None else TRUE
    n = len(table.rows)

    candidates: list[Plan] = [SeqScan(table, where, cost=n * SEQ_ROW, rows=n)]

    for idx in indexes:
        con = extract_constraint(where, idx.key_col)
        matched = idx.count(con)
        iscan = IndexScan(
            idx, con, where,
            cost=matched * (IDX_FETCH + IDX_KEY), rows=matched,
        )
        if implies(where, idx.predicate):
            # every matching row is inside the index
            candidates.append(iscan)
        else:
            # matching rows may be missing from the index: combine the index
            # with a scan of its complement (predicate IS NOT TRUE rows)
            comp_rows = n - len(idx.indexed_rids)
            comp = ComplementScan(idx, where, cost=comp_rows * COMP_ROW, rows=comp_rows)
            rows = iscan.rows + comp.rows
            candidates.append(
                Append(
                    [iscan, comp],
                    cost=iscan.cost + comp.cost + rows * APPEND_ROW,
                    rows=rows,
                )
            )

    best = min(candidates, key=lambda p: (round(p.cost, 9), _rank(p)))

    if query.is_aggregate:
        aggs = tuple(s for s in query.select if s.kind == "agg")
        best = Aggregate(
            best, query.group_by, aggs,
            cost=best.cost + best.rows * AGG_ROW, rows=best.rows,
        )
    return best
