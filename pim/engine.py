"""Engine: DDL, queries, prepared statements, and plan invalidation.

Prepared statements keep a *generic* plan built with parameters unbound --
where implication cannot be proven, that plan falls back to a safe scan.
Every EXECUTE builds a *custom* plan from the bound parameter values, so
switching parameters can switch plans (SeqScan <-> IndexScan/Append).

Any change to an index condition (create / alter / drop) bumps the engine
generation; prepared statements carrying plans from an older generation are
replanned on next use.
"""

from __future__ import annotations

from dataclasses import dataclass

from .executor import execute
from .parser import Query, bind_query, parse_predicate, parse_select
from .planner import explain_plan, plan_query
from .storage import PartialIndex, Table


@dataclass
class PreparedStatement:
    name: str
    query: Query
    generic_plan: object
    generation: int


class Engine:
    def __init__(self):
        self.tables: dict[str, Table] = {}
        self.indexes: dict[str, PartialIndex] = {}
        self.prepared: dict[str, PreparedStatement] = {}
        self.generation = 0

    # -- DDL -----------------------------------------------------------------

    def create_table(self, name: str, columns):
        self.tables[name] = Table(name, columns)

    def insert(self, table: str, rows):
        t = self.tables[table]
        if isinstance(rows, dict):
            rows = [rows]
        for row in rows:
            rid = len(t.rows)
            t.rows.append(dict(row))
            for idx in self._table_indexes(t):
                idx.add_row(rid, t.rows[rid])

    def create_index(self, name: str, table: str, key_col: str, where: str):
        t = self.tables[table]
        self.indexes[name] = PartialIndex(name, t, key_col, parse_predicate(where))
        self.generation += 1

    def alter_index(self, name: str, where: str):
        """Change an index condition; rebuilds the index and invalidates plans."""
        idx = self.indexes[name]
        idx.predicate = parse_predicate(where)
        idx.rebuild()
        self.generation += 1

    def drop_index(self, name: str):
        del self.indexes[name]
        self.generation += 1

    # -- planning --------------------------------------------------------------

    def _table_indexes(self, table: Table):
        return [i for i in self.indexes.values() if i.table is table]

    def _plan(self, query: Query):
        table = self.tables[query.table]
        return plan_query(query, table, self._table_indexes(table))

    # -- ad-hoc queries --------------------------------------------------------

    def select(self, sql: str):
        q = parse_select(sql)
        return execute(q, self._plan(q))

    def explain(self, sql: str) -> str:
        return explain_plan(self._plan(parse_select(sql)))

    # -- prepared statements -----------------------------------------------------

    def prepare(self, name: str, sql: str):
        q = parse_select(sql)
        self.prepared[name] = PreparedStatement(
            name, q, self._plan(q), self.generation
        )

    def _stmt(self, name: str) -> PreparedStatement:
        st = self.prepared[name]
        if st.generation != self.generation:
            # index conditions changed since PREPARE: the cached generic
            # plan is stale, rebuild it
            st.generic_plan = self._plan(st.query)
            st.generation = self.generation
        return st

    def execute(self, name: str, params: tuple = ()):
        st = self._stmt(name)
        q = bind_query(st.query, tuple(params))
        return execute(q, self._plan(q))

    def explain_prepared(self, name: str) -> str:
        """EXPLAIN of the generic (parameters unknown) plan."""
        return explain_plan(self._stmt(name).generic_plan)

    def explain_execute(self, name: str, params: tuple = ()) -> str:
        """EXPLAIN of the custom plan for concrete parameter values."""
        st = self._stmt(name)
        return explain_plan(self._plan(bind_query(st.query, tuple(params))))
