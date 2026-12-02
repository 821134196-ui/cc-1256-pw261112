"""Plan execution."""

from __future__ import annotations

from .expr import legacy_filter
from .planner import Aggregate, Append, ComplementScan, IndexScan, Plan, SeqScan


def _scan(plan: Plan) -> list[dict]:
    """Rows produced by a scan-level plan node (filter already applied)."""
    if isinstance(plan, SeqScan):
        return legacy_filter(plan.table.rows, plan.filter)
    if isinstance(plan, IndexScan):
        table = plan.index.table
        return legacy_filter(
            (table.rows[rid] for rid in plan.index.scan(plan.constraint)),
            plan.filter,
        )
    if isinstance(plan, ComplementScan):
        # rows where the index predicate IS NOT TRUE (FALSE or UNKNOWN)
        table = plan.index.table
        return legacy_filter(
            (table.rows[rid] for rid in plan.index.complement_rids()),
            plan.filter,
        )
    if isinstance(plan, Append):
        rows = []
        for c in plan.children:
            rows.extend(_scan(c))
        return rows
    raise TypeError(f"not a scan node: {plan!r}")


def _agg_value(item, members: list[dict]):
    if item.kind == "col":
        return members[0].get(item.name)  # grouping column
    func = item.func
    if func == "count" and item.arg is None:
        return len(members)
    vals = [m.get(item.arg) for m in members]
    nn = [v for v in vals if v is not None]
    if func == "count":
        return len(nn)
    if func == "sum":
        return sum(nn) if nn else None
    if func == "min":
        return min(nn) if nn else None
    if func == "max":
        return max(nn) if nn else None
    if func == "avg":
        return sum(nn) / len(nn) if nn else None
    raise ValueError(f"unknown aggregate {func!r}")


def _group_sort_key(key):
    # NULL sorts last; values within one column are assumed comparable
    return tuple((v is None, v) for v in key)


def execute(query, plan: Plan) -> list[dict]:
    if isinstance(plan, Aggregate):
        rows = _scan(plan.child)
        if query.group_by:
            groups: dict[tuple, list] = {}
            for r in rows:
                key = tuple(r.get(c) for c in query.group_by)
                groups.setdefault(key, []).append(r)
            items = sorted(groups.items(), key=lambda kv: _group_sort_key(kv[0]))
        else:
            # aggregate without GROUP BY always yields exactly one row,
            # even for empty input (COUNT(*) -> 0, SUM -> NULL, ...)
            items = [((), rows)]
        return [
            {s.alias: _agg_value(s, members) for s in query.select}
            for _, members in items
        ]

    rows = _scan(plan)
    return [{s.alias: r.get(s.name) for s in query.select} for r in rows]
