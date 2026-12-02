"""Tables and partial indexes.

A partial index only contains rows for which its predicate is TRUE under
three-valued logic.  Rows where the predicate is FALSE *or UNKNOWN* (NULL)
are missing from the index; together they form the index's complement, which
the planner can scan to recover groups that the index does not cover.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right

from .expr import Expr, canon, ev

_INF = float("inf")


class Table:
    def __init__(self, name: str, columns):
        self.name = name
        self.columns = tuple(columns)
        self.rows: list[dict] = []  # rowid == position

    def __repr__(self):
        return f"Table({self.name}, rows={len(self.rows)})"


class KeyConstraint:
    """Restriction on the index key extracted from a query predicate."""

    __slots__ = ("kind", "lo", "lo_closed", "hi", "hi_closed", "desc")

    def __init__(self):
        self.kind = "all"  # all | range | null | empty
        self.lo = None
        self.lo_closed = False
        self.hi = None
        self.hi_closed = False
        self.desc = "ALL"

    def __repr__(self):
        return f"KeyConstraint({self.kind}, {self.desc})"


class PartialIndex:
    """Sorted index on one key column, holding only rows matching a predicate."""

    def __init__(self, name: str, table: Table, key_col: str, predicate: Expr):
        self.name = name
        self.table = table
        self.key_col = key_col
        self.predicate = canon(predicate)
        self.entries: list[tuple] = []  # sorted (key, rowid), non-NULL keys
        self.null_key_rids: list[int] = []  # indexed rows whose key is NULL
        self.indexed_rids: set[int] = set()
        self.rebuild()

    # -- maintenance ------------------------------------------------------

    def rebuild(self):
        self.entries = []
        self.null_key_rids = []
        self.indexed_rids = set()
        for rid, row in enumerate(self.table.rows):
            self._maybe_add(rid, row)
        self.entries.sort()

    def _maybe_add(self, rid: int, row: dict):
        # 3VL: only TRUE goes into the index; FALSE and UNKNOWN stay out.
        if ev(self.predicate, row) is True:
            self.indexed_rids.add(rid)
            key = row.get(self.key_col)
            if key is None:
                self.null_key_rids.append(rid)
            else:
                self.entries.append((key, rid))

    def add_row(self, rid: int, row: dict):
        before = len(self.entries)
        self._maybe_add(rid, row)
        if len(self.entries) > before:
            self.entries.sort()

    # -- access ------------------------------------------------------------

    def _slice(self, con: KeyConstraint):
        """[lo, hi) index range into ``entries`` for a range constraint."""
        if con.lo is None:
            lo = 0
        elif con.lo_closed:
            lo = bisect_left(self.entries, (con.lo,))
        else:
            lo = bisect_right(self.entries, (con.lo, _INF))
        if con.hi is None:
            hi = len(self.entries)
        elif con.hi_closed:
            hi = bisect_right(self.entries, (con.hi, _INF))
        else:
            hi = bisect_left(self.entries, (con.hi,))
        return lo, max(lo, hi)

    def count(self, con: KeyConstraint) -> int:
        if con.kind == "empty":
            return 0
        if con.kind == "all":
            return len(self.entries) + len(self.null_key_rids)
        if con.kind == "null":
            return len(self.null_key_rids)
        lo, hi = self._slice(con)
        return hi - lo

    def scan(self, con: KeyConstraint) -> list[int]:
        if con.kind == "empty":
            return []
        if con.kind == "all":
            return [rid for _, rid in self.entries] + list(self.null_key_rids)
        if con.kind == "null":
            return list(self.null_key_rids)
        lo, hi = self._slice(con)
        return [rid for _, rid in self.entries[lo:hi]]

    def complement_rids(self) -> list[int]:
        """Rows where the index predicate IS NOT TRUE (FALSE or UNKNOWN)."""
        return [
            rid
            for rid in range(len(self.table.rows))
            if rid not in self.indexed_rids
        ]

    def __repr__(self):
        return f"PartialIndex({self.name}, indexed={len(self.indexed_rids)})"
