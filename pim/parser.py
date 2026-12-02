"""A tiny SQL subset parser producing Query objects.

Supported grammar:

    SELECT item [AS alias], ... FROM table
        [WHERE predicate] [GROUP BY col, ...]

    item      := col | COUNT(*) | COUNT(col) | SUM(col) | AVG(col)
               | MIN(col) | MAX(col)
    predicate := or_expr
    or_expr   := and_expr (OR and_expr)*
    and_expr  := unary (AND unary)*
    unary     := NOT unary | primary
    primary   := '(' predicate ')'
               | operand [ cmp_op operand | IS [NOT] (NULL | TRUE) ]
    operand   := col | number | 'string' | NULL | TRUE | FALSE | ?

``?`` is a positional parameter (numbered ?1, ?2, ... in order of appearance).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .expr import (
    And,
    Cmp,
    Col,
    Const,
    Expr,
    IsNull,
    IsTrue,
    Not,
    Or,
    Param,
    bind,
    canon,
)

AGG_FUNCS = ("count", "sum", "avg", "min", "max")

_TOKEN = re.compile(
    r"""
      (?P<num>-?\d+\.\d+|-?\d+)
    | (?P<str>'(?:[^']|'')*')
    | (?P<op><>|!=|<=|>=|=|<|>)
    | (?P<punct>[(),*?])
    | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
    """,
    re.VERBOSE,
)


@dataclass(frozen=True)
class SelectItem:
    kind: str  # 'col' | 'agg'
    name: str | None = None  # column name for kind='col'
    func: str | None = None  # aggregate function for kind='agg'
    arg: str | None = None  # aggregated column (None == COUNT(*))
    alias: str = ""


@dataclass(frozen=True)
class Query:
    table: str
    select: tuple
    where: Expr | None
    group_by: tuple
    nparams: int = 0

    @property
    def is_aggregate(self) -> bool:
        return bool(self.group_by) or any(s.kind == "agg" for s in self.select)


class _Parser:
    def __init__(self, sql: str):
        self.toks = []
        i = 0
        while i < len(sql):
            if sql[i].isspace():
                i += 1
                continue
            m = _TOKEN.match(sql, i)
            if not m:
                raise ValueError(f"unexpected character {sql[i]!r} in {sql!r}")
            i = m.end()
            self.toks.append((m.lastgroup, m.group()))
        self.i = 0
        self.nparams = 0

    # -- token helpers -----------------------------------------------------

    def _peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def _next(self):
        t = self._peek()
        self.i += 1
        return t

    def _at_kw(self, kw):
        k, v = self._peek()
        return k == "ident" and v.lower() == kw

    def _accept_kw(self, kw):
        if self._at_kw(kw):
            self.i += 1
            return True
        return False

    def _expect_kw(self, kw):
        if not self._accept_kw(kw):
            raise ValueError(f"expected {kw.upper()} at token {self.i}")

    def _accept_punct(self, p):
        if self._peek() == ("punct", p):
            self.i += 1
            return True
        return False

    def _expect_punct(self, p):
        if not self._accept_punct(p):
            raise ValueError(f"expected {p!r} at token {self.i}")

    def _expect_ident(self):
        k, v = self._next()
        if k != "ident":
            raise ValueError(f"expected identifier, got {v!r}")
        return v

    def _expect_end(self):
        if self.i != len(self.toks):
            raise ValueError(f"trailing tokens: {self.toks[self.i:]}")

    # -- SELECT ------------------------------------------------------------

    def parse_select(self) -> Query:
        self._expect_kw("select")
        items = [self._parse_item()]
        while self._accept_punct(","):
            items.append(self._parse_item())
        self._expect_kw("from")
        table = self._expect_ident()
        where = None
        if self._accept_kw("where"):
            where = self._parse_or()
        group_by = []
        if self._accept_kw("group"):
            self._expect_kw("by")
            group_by.append(self._expect_ident())
            while self._accept_punct(","):
                group_by.append(self._expect_ident())
        self._expect_end()
        return Query(table, tuple(items), where, tuple(group_by), self.nparams)

    def _parse_item(self) -> SelectItem:
        k, v = self._next()
        if k != "ident":
            raise ValueError(f"expected select item, got {v!r}")
        low = v.lower()
        if low in AGG_FUNCS and self._accept_punct("("):
            if self._accept_punct("*"):
                arg = None
            else:
                arg = self._expect_ident()
            self._expect_punct(")")
            if arg is None and low != "count":
                raise ValueError(f"{low}(*) is not supported")
            item = SelectItem("agg", func=low, arg=arg)
        else:
            item = SelectItem("col", name=v)
        if self._accept_kw("as"):
            alias = self._expect_ident()
        elif item.kind == "col":
            alias = item.name
        else:
            alias = f"{item.func}({item.arg or '*'})"
        return replace(item, alias=alias)

    # -- predicates ----------------------------------------------------------

    def parse_predicate(self) -> Expr:
        e = self._parse_or()
        self._expect_end()
        return e

    def _parse_or(self) -> Expr:
        terms = [self._parse_and()]
        while self._accept_kw("or"):
            terms.append(self._parse_and())
        return terms[0] if len(terms) == 1 else Or(tuple(terms))

    def _parse_and(self) -> Expr:
        terms = [self._parse_unary()]
        while self._accept_kw("and"):
            terms.append(self._parse_unary())
        return terms[0] if len(terms) == 1 else And(tuple(terms))

    def _parse_unary(self) -> Expr:
        if self._accept_kw("not"):
            return Not(self._parse_unary())
        return self._parse_primary()

    def _parse_primary(self) -> Expr:
        if self._accept_punct("("):
            e = self._parse_or()
            self._expect_punct(")")
        else:
            left = self._parse_operand()
            k, v = self._peek()
            if k == "op":
                self._next()
                right = self._parse_operand()
                e = Cmp("<>" if v == "!=" else v, left, right)
            else:
                e = left  # bare boolean operand, or IS-suffix below
        # IS [NOT] (NULL|TRUE) applies to the whole preceding predicate
        if self._at_kw("is"):
            self._next()
            negated = self._accept_kw("not")
            k2, v2 = self._next()
            low2 = v2.lower() if k2 == "ident" else ""
            if low2 == "null":
                return IsNull(e, negated)
            if low2 == "true":
                return IsTrue(e, negated)
            raise ValueError(f"expected NULL or TRUE after IS, got {v2!r}")
        return e

    def _parse_operand(self) -> Expr:
        k, v = self._next()
        if k == "num":
            return Const(float(v) if "." in v else int(v))
        if k == "str":
            return Const(v[1:-1].replace("''", "'"))
        if k == "punct" and v == "?":
            p = Param(self.nparams)
            self.nparams += 1
            return p
        if k == "ident":
            low = v.lower()
            if low == "null":
                return Const(None)
            if low == "true":
                return Const(True)
            if low == "false":
                return Const(False)
            return Col(v)
        raise ValueError(f"expected operand, got {v!r}")


def parse_select(sql: str) -> Query:
    return _Parser(sql).parse_select()


def parse_predicate(text: str) -> Expr:
    """Parse a standalone predicate (used for index conditions)."""
    return _Parser(text).parse_predicate()


def bind_query(q: Query, params: tuple) -> Query:
    """Return a copy of ``q`` with parameters substituted and canonicalized."""
    if len(params) != q.nparams:
        raise ValueError(f"expected {q.nparams} parameters, got {len(params)}")
    where = canon(bind(q.where, params)) if q.where is not None else None
    return replace(q, where=where)
