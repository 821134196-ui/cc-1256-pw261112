"""Condition implication: decide whether one predicate implies another.

``implies(a, b)`` returns True only when it is *provable* that every row for
which ``a`` is TRUE also makes ``b`` TRUE (three-valued logic).  It is
deliberately incomplete: anything it cannot prove -- including anything that
depends on the *value* of an unbound parameter -- returns False, and the
planner falls back to a safe plan.  Soundness matters, completeness does not.

Rules implemented:

* reflexivity after canonicalization (expression equivalence)
* ``FALSE`` implies everything; everything implies ``TRUE``
* an unsatisfiable antecedent (e.g. ``x = 5 AND x = 7``) implies anything
* AND-weakening:  ``A1 AND A2`` implies ``B`` if any ``Ai`` implies ``B``
* OR-splitting:   ``A1 OR A2`` implies ``B`` if every ``Ai`` implies ``B``
* consequent AND: ``A`` implies ``B1 AND B2`` if it implies each
* consequent OR:  ``A`` implies ``B1 OR B2`` if it implies one
* interval containment on one column: ``x = 5`` implies ``x > 0``,
  ``x < 3`` implies ``x <= 5``, ...
* ``x <cmp> <const>`` implies ``x IS NOT NULL``
* ``x = c1`` implies ``x <> c2`` when ``c1 <> c2``
"""

from __future__ import annotations

from .expr import (
    And,
    Cmp,
    Col,
    Const,
    Expr,
    IsNull,
    IsTrue,
    Or,
    Param,
    TRUE,
    FALSE,
    canon,
)


def _interval(e: Expr):
    """Map ``col <op> const`` to ``(col, lo, lo_closed, hi, hi_closed)``.

    Returns None for anything that is not a simple column-vs-constant range
    (in particular for ``<>`` and for comparisons against parameters, whose
    values are unknown at plan time).
    """
    if (
        isinstance(e, Cmp)
        and isinstance(e.left, Col)
        and isinstance(e.right, Const)
    ):
        v = e.right.value
        if v is None or isinstance(v, bool):
            return None
        if e.op == "=":
            return (e.left.name, v, True, v, True)
        if e.op == "<":
            return (e.left.name, None, False, v, False)
        if e.op == "<=":
            return (e.left.name, None, False, v, True)
        if e.op == ">":
            return (e.left.name, v, False, None, False)
        if e.op == ">=":
            return (e.left.name, v, True, None, False)
    return None


def _iv_contains(a, b) -> bool:
    """Interval ``a`` is fully contained in interval ``b`` (same column)."""
    _, alo, aloc, ahi, ahic = a
    _, blo, bloc, bhi, bhic = b
    try:
        if blo is not None:
            if alo is None or alo < blo:
                return False
            if alo == blo and aloc and not bloc:
                return False  # a includes a boundary point that b excludes
        if bhi is not None:
            if ahi is None or ahi > bhi:
                return False
            if ahi == bhi and ahic and not bhic:
                return False
    except TypeError:
        return False  # incomparable types: cannot prove
    return True


def _iv_empty(lo, loc, hi, hic) -> bool:
    if lo is None or hi is None:
        return False
    try:
        if lo > hi:
            return True
        if lo == hi and not (loc and hic):
            return True
    except TypeError:
        pass
    return False


def _unsatisfiable(a: Expr) -> bool:
    """Cheap contradiction check for conjunctions of range constraints."""
    terms = a.terms if isinstance(a, And) else (a,)
    ivs = {}
    neqs = {}
    for t in terms:
        r = _interval(t)
        if r is not None:
            col, lo, loc, hi, hic = r
            if col in ivs:
                plo, ploc, phi, phic = ivs[col]
                # intersect: tighter lower bound wins, tighter upper bound wins
                if lo is not None and (plo is None or lo > plo):
                    plo, ploc = lo, loc
                elif lo is not None and lo == plo:
                    ploc = ploc and loc
                if hi is not None and (phi is None or hi < phi):
                    phi, phic = hi, hic
                elif hi is not None and hi == phi:
                    phic = phic and hic
                ivs[col] = (plo, ploc, phi, phic)
            else:
                ivs[col] = (lo, loc, hi, hic)
        elif (
            isinstance(t, Cmp)
            and t.op == "<>"
            and isinstance(t.left, Col)
            and isinstance(t.right, Const)
        ):
            neqs.setdefault(t.left.name, set()).add(t.right.value)
    for col, (lo, loc, hi, hic) in ivs.items():
        if _iv_empty(lo, loc, hi, hic):
            return True
        if lo is not None and lo == hi and loc and hic and lo in neqs.get(col, ()):
            return True  # x = c AND x <> c
    return False


def _atom_implies(a: Expr, b: Expr) -> bool:
    ia = _interval(a)
    ib = _interval(b)
    if ia is not None and ib is not None and ia[0] == ib[0]:
        return _iv_contains(ia, ib)

    # x <cmp> const  implies  x IS NOT NULL   (a TRUE comparison needs a value;
    # a parameter works too: if it were NULL the predicate is never TRUE)
    if isinstance(b, IsNull) and b.negated and isinstance(b.child, Col):
        if (
            isinstance(a, Cmp)
            and isinstance(a.left, Col)
            and a.left.name == b.child.name
            and (
                (isinstance(a.right, Const) and a.right.value is not None)
                or isinstance(a.right, Param)
            )
        ):
            return True

    # x = c1  implies  x <> c2  when c1 and c2 differ
    if (
        isinstance(a, Cmp)
        and a.op == "="
        and isinstance(a.left, Col)
        and isinstance(a.right, Const)
        and isinstance(b, Cmp)
        and b.op == "<>"
        and isinstance(b.left, Col)
        and b.left.name == a.left.name
        and isinstance(b.right, Const)
    ):
        try:
            return bool(a.right.value != b.right.value)
        except TypeError:
            return False

    # A implies (B IS TRUE) exactly when A implies B
    if isinstance(b, IsTrue) and not b.negated:
        return implies(a, b.child)

    return False


def implies(a: Expr, b: Expr) -> bool:
    """True when it is provable that ``a`` TRUE forces ``b`` TRUE (3VL)."""
    a = canon(a)
    b = canon(b)

    if a == b:
        return True
    if b == TRUE:
        return True
    if a == FALSE:
        return True
    if _unsatisfiable(a):
        return True

    if isinstance(a, And) and any(implies(t, b) for t in a.terms):
        return True
    if isinstance(a, Or) and all(implies(t, b) for t in a.terms):
        return True
    if isinstance(b, And):
        return all(implies(a, t) for t in b.terms)
    if isinstance(b, Or) and any(implies(a, t) for t in b.terms):
        return True

    return _atom_implies(a, b)
