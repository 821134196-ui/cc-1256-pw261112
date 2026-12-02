"""Condition implication prover."""

from pim import implies
from pim.parser import parse_predicate as P


def test_reflexive_and_equivalent():
    assert implies(P("x = 5"), P("x = 5"))
    assert implies(P("5 = x"), P("x = 5"))          # equivalence via canon
    assert implies(P("x = 5 AND y = 1"), P("y = 1 AND x = 5"))


def test_point_in_range():
    assert implies(P("x = 5"), P("x > 0"))
    assert implies(P("x = 5"), P("x >= 5"))
    assert implies(P("x = 5"), P("x <= 5"))
    assert not implies(P("x = 5"), P("x > 5"))
    assert not implies(P("x = 5"), P("x < 5"))


def test_range_containment():
    assert implies(P("x < 3"), P("x < 5"))
    assert implies(P("x < 3"), P("x <= 3"))
    assert implies(P("x >= 3"), P("x > 2"))
    assert implies(P("x > 3 AND x < 9"), P("x >= 3 AND x <= 9"))
    assert not implies(P("x < 5"), P("x < 3"))
    assert not implies(P("x >= 5"), P("x > 5"))     # boundary point 5 differs


def test_and_weakening():
    assert implies(P("x = 5 AND y = 2"), P("x = 5"))
    assert implies(P("x = 5 AND y = 2"), P("x > 0"))
    assert implies(P("x = 5 AND y = 2"), P("x > 0 AND y = 2"))


def test_or_rules():
    assert implies(P("x = 5"), P("x = 5 OR x = 7"))
    assert implies(P("x = 5 OR x = 7"), P("x > 0"))
    assert not implies(P("x = 5 OR x = -7"), P("x > 0"))


def test_implies_is_not_null():
    assert implies(P("x = 5"), P("x IS NOT NULL"))
    assert implies(P("x > 0"), P("x IS NOT NULL"))
    assert not implies(P("x IS NULL"), P("x IS NOT NULL"))


def test_neq():
    assert implies(P("x = 5"), P("x <> 3"))
    assert not implies(P("x = 5"), P("x <> 5"))


def test_unsatisfiable_implies_anything():
    assert implies(P("x = 5 AND x = 7"), P("x > 100"))
    assert implies(P("x < 0 AND x > 10"), P("y = 1"))


def test_unknown_parameters_are_unprovable():
    # value of ?1 unknown at plan time: cannot prove, must fall back
    assert not implies(P("x = ?"), P("x > 0"))
    assert not implies(P("x = ?"), P("x = 5"))
    # ...but structural facts still hold
    assert implies(P("x = ? AND x > 0"), P("x > 0"))
    # if x = ? is TRUE then x is not NULL (a NULL param makes it never TRUE)
    assert implies(P("x = ?"), P("x IS NOT NULL"))


def test_non_implications():
    assert not implies(P("x > 0"), P("x = 5"))
    assert not implies(P("x IS NULL"), P("x > 0"))
    assert not implies(P("x <> 5"), P("x > 0"))
    assert not implies(P("y = 5"), P("x > 0"))
