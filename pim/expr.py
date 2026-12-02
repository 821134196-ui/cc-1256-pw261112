"""Expression AST, three-valued-logic evaluation, and canonicalization.

The engine follows *legacy filter semantics*: a row passes a filter only when
the predicate evaluates to TRUE under SQL three-valued logic (3VL).  Rows for
which the predicate is FALSE or UNKNOWN (NULL) are dropped.

Canonicalization (`canon`) rewrites expressions into a normal form so that
semantically equivalent predicates compare structurally equal:

* commutative operators get their operands sorted  (``5 = x``  ->  ``x = 5``)
* comparisons with a literal on the left are flipped (``5 < x`` -> ``x > 5``)
* NOT is pushed down through De Morgan and comparison negation
* double negation is eliminated
* constant-only comparisons are folded (respecting NULL -> UNKNOWN)
* AND/OR are flattened, de-duplicated, sorted, and absorb identities
  (``x AND TRUE -> x``, ``x OR FALSE -> x``) -- all valid in 3VL.
"""

from __future__ import annotations

from dataclasses import dataclass


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Expr:
    """Base class of all expression nodes."""
    __slots__ = ()


@dataclass(frozen=True)
class Const(Expr):
    value: object  # None represents SQL NULL


@dataclass(frozen=True)
class Param(Expr):
    idx: int  # positional parameter (?1, ?2, ...)


@dataclass(frozen=True)
class Col(Expr):
    name: str


CMP_OPS = ("=", "<>", "<", "<=", ">", ">=")


@dataclass(frozen=True)
class Cmp(Expr):
    op: str  # one of CMP_OPS
    left: Expr
    right: Expr


@dataclass(frozen=True)
class Not(Expr):
    child: Expr


@dataclass(frozen=True)
class And(Expr):
    terms: tuple


@dataclass(frozen=True)
class Or(Expr):
    terms: tuple


@dataclass(frozen=True)
class IsNull(Expr):
    child: Expr
    negated: bool = False


@dataclass(frozen=True)
class IsTrue(Expr):
    child: Expr
    negated: bool = False


TRUE = Const(True)
FALSE = Const(False)
NULL = Const(None)


# ---------------------------------------------------------------------------
# Three-valued evaluation
# ---------------------------------------------------------------------------

def ev(e: Expr, row: dict, params: tuple = ()):
    """Evaluate ``e`` on ``row``.  Returns True / False / None (UNKNOWN)."""
    if isinstance(e, Const):
        return e.value
    if isinstance(e, Param):
        return params[e.idx]
    if isinstance(e, Col):
        return row.get(e.name)
    if isinstance(e, Cmp):
        l = ev(e.left, row, params)
        r = ev(e.right, row, params)
        if l is None or r is None:
            return None
        if e.op == "=":
            return l == r
        if e.op == "<>":
            return l != r
        if e.op == "<":
            return l < r
        if e.op == "<=":
            return l <= r
        if e.op == ">":
            return l > r
        if e.op == ">=":
            return l >= r
        raise ValueError(f"bad comparison op {e.op!r}")
    if isinstance(e, Not):
        v = ev(e.child, row, params)
        return None if v is None else (not v)
    if isinstance(e, And):
        unknown = False
        for t in e.terms:
            v = ev(t, row, params)
            if v is False:
                return False
            if v is None:
                unknown = True
        return None if unknown else True
    if isinstance(e, Or):
        unknown = False
        for t in e.terms:
            v = ev(t, row, params)
            if v is True:
                return True
            if v is None:
                unknown = True
        return None if unknown else False
    if isinstance(e, IsNull):
        res = ev(e.child, row, params) is None
        return (not res) if e.negated else res
    if isinstance(e, IsTrue):
        res = ev(e.child, row, params) is True
        return (not res) if e.negated else res
    raise TypeError(f"cannot evaluate {e!r}")


def legacy_filter(rows, pred: Expr, params: tuple = ()):
    """Legacy filter semantics: keep only rows where ``pred`` is TRUE.

    FALSE and UNKNOWN are both rejected -- this is the classic SQL WHERE.
    """
    return [r for r in rows if ev(pred, r, params) is True]


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def to_str(e: Expr) -> str:
    if isinstance(e, Const):
        if e.value is None:
            return "NULL"
        if e.value is True:
            return "TRUE"
        if e.value is False:
            return "FALSE"
        if isinstance(e.value, str):
            return "'" + e.value.replace("'", "''") + "'"
        return repr(e.value)
    if isinstance(e, Param):
        return f"?{e.idx + 1}"
    if isinstance(e, Col):
        return e.name
    if isinstance(e, Cmp):
        return f"({to_str(e.left)} {e.op} {to_str(e.right)})"
    if isinstance(e, Not):
        return f"(NOT {to_str(e.child)})"
    if isinstance(e, And):
        return "(" + " AND ".join(to_str(t) for t in e.terms) + ")"
    if isinstance(e, Or):
        return "(" + " OR ".join(to_str(t) for t in e.terms) + ")"
    if isinstance(e, IsNull):
        return f"({to_str(e.child)} IS {'NOT ' if e.negated else ''}NULL)"
    if isinstance(e, IsTrue):
        return f"({to_str(e.child)} IS {'NOT ' if e.negated else ''}TRUE)"
    raise TypeError(f"cannot render {e!r}")


# ---------------------------------------------------------------------------
# Canonicalization
# ---------------------------------------------------------------------------

_NEG_CMP = {"=": "<>", "<>": "=", "<": ">=", ">=": "<", ">": "<=", "<=": ">"}
_SWAP_CMP = {"=": "=", "<>": "<>", "<": ">", ">": "<", "<=": ">=", ">=": "<="}


def _key(e: Expr) -> str:
    return to_str(e)


def canon(e: Expr) -> Expr:
    """Return the canonical form of ``e`` (see module docstring)."""
    if isinstance(e, (Const, Param, Col)):
        return e

    if isinstance(e, Cmp):
        op = e.op
        l = canon(e.left)
        r = canon(e.right)
        # literal/parameter on the left, column-ish on the right -> flip
        if isinstance(l, (Const, Param)) and not isinstance(r, (Const, Param)):
            op = _SWAP_CMP[op]
            l, r = r, l
        if isinstance(l, Const) and isinstance(r, Const):
            return Const(ev(Cmp(op, l, r), {}))
        # any comparison with NULL is always UNKNOWN
        if (isinstance(l, Const) and l.value is None) or (
            isinstance(r, Const) and r.value is None
        ):
            return NULL
        # commutative operators: keep operands in a fixed order (but never
        # move a literal/parameter back to the left)
        if (
            op in ("=", "<>")
            and not isinstance(l, (Const, Param))
            and not isinstance(r, (Const, Param))
            and _key(l) > _key(r)
        ):
            l, r = r, l
        return Cmp(op, l, r)

    if isinstance(e, Not):
        c = canon(e.child)
        if isinstance(c, Const):
            if c.value is None:
                return NULL
            return FALSE if c.value else TRUE
        if isinstance(c, Not):
            return canon(c.child)
        if isinstance(c, And):
            return canon(Or(tuple(Not(t) for t in c.terms)))
        if isinstance(c, Or):
            return canon(And(tuple(Not(t) for t in c.terms)))
        if isinstance(c, Cmp):
            return canon(Cmp(_NEG_CMP[c.op], c.left, c.right))
        if isinstance(c, IsNull):
            return IsNull(c.child, not c.negated)
        if isinstance(c, IsTrue):
            return IsTrue(c.child, not c.negated)
        return Not(c)

    if isinstance(e, (And, Or)):
        cls = type(e)
        identity = TRUE if cls is And else FALSE
        annihilator = FALSE if cls is And else TRUE
        flat = []
        seen = set()
        for t in e.terms:
            ct = canon(t)
            sub = ct.terms if isinstance(ct, cls) else (ct,)
            for s in sub:
                if s == annihilator:
                    return annihilator
                if s == identity or s in seen:
                    continue
                seen.add(s)
                flat.append(s)
        if not flat:
            return identity
        flat.sort(key=_key)
        if len(flat) == 1:
            return flat[0]
        return cls(tuple(flat))

    if isinstance(e, IsNull):
        c = canon(e.child)
        if isinstance(c, Const):
            res = c.value is None
            return Const((not res) if e.negated else res)
        return IsNull(c, e.negated)

    if isinstance(e, IsTrue):
        c = canon(e.child)
        if isinstance(c, Const):
            res = c.value is True
            return Const((not res) if e.negated else res)
        return IsTrue(c, e.negated)

    raise TypeError(f"cannot canonicalize {e!r}")


def equivalent(a: Expr, b: Expr) -> bool:
    """Expression equivalence: same canonical form."""
    return canon(a) == canon(b)


# ---------------------------------------------------------------------------
# Parameter binding
# ---------------------------------------------------------------------------

def bind(e: Expr, params: tuple) -> Expr:
    """Substitute ``?`` parameters with constants (not yet canonicalized)."""
    if isinstance(e, Param):
        return Const(params[e.idx])
    if isinstance(e, (Const, Col)):
        return e
    if isinstance(e, Cmp):
        return Cmp(e.op, bind(e.left, params), bind(e.right, params))
    if isinstance(e, Not):
        return Not(bind(e.child, params))
    if isinstance(e, And):
        return And(tuple(bind(t, params) for t in e.terms))
    if isinstance(e, Or):
        return Or(tuple(bind(t, params) for t in e.terms))
    if isinstance(e, IsNull):
        return IsNull(bind(e.child, params), e.negated)
    if isinstance(e, IsTrue):
        return IsTrue(bind(e.child, params), e.negated)
    raise TypeError(f"cannot bind {e!r}")
