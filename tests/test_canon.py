"""Canonicalization and expression equivalence."""

from pim import canon, equivalent
from pim.expr import Const
from pim.parser import parse_predicate as P


def test_commutative_equality():
    assert equivalent(P("x = 5"), P("5 = x"))
    assert equivalent(P("x <> 5"), P("5 <> x"))


def test_flipped_comparison():
    assert equivalent(P("x > 5"), P("5 < x"))
    assert equivalent(P("x <= 5"), P("5 >= x"))


def test_and_or_order_and_duplicates():
    assert equivalent(P("a = 1 AND b = 2"), P("b = 2 AND a = 1"))
    assert equivalent(P("a = 1 AND a = 1 AND b = 2"), P("b = 2 AND a = 1"))
    assert equivalent(P("a = 1 OR b = 2"), P("b = 2 OR a = 1"))


def test_double_negation():
    assert equivalent(P("NOT NOT x = 5"), P("x = 5"))


def test_comparison_negation():
    assert equivalent(P("NOT (x < 5)"), P("x >= 5"))
    assert equivalent(P("NOT (x = 5)"), P("x <> 5"))


def test_de_morgan():
    assert equivalent(P("NOT (a = 1 AND b = 2)"), P("a <> 1 OR b <> 2"))
    assert equivalent(P("NOT (a = 1 OR b = 2)"), P("a <> 1 AND b <> 2"))


def test_identity_absorption():
    assert equivalent(P("x = 5 AND TRUE"), P("x = 5"))
    assert equivalent(P("x = 5 OR FALSE"), P("x = 5"))


def test_annihilator():
    assert canon(P("x = 5 AND FALSE")) == Const(False)
    assert canon(P("x = 5 OR TRUE")) == Const(True)


def test_constant_folding():
    assert canon(P("1 = 1")) == Const(True)
    assert canon(P("1 > 2")) == Const(False)
    assert canon(P("1 = NULL")) == Const(None)  # UNKNOWN


def test_comparison_with_null_is_unknown():
    assert canon(P("x = NULL")) == Const(None)
    assert canon(P("NULL < x")) == Const(None)


def test_is_null_folding():
    assert canon(P("NULL IS NULL")) == Const(True)
    assert canon(P("5 IS NULL")) == Const(False)
    assert equivalent(P("x IS NOT NULL"), P("NOT (x IS NULL)"))


def test_inequivalence():
    assert not equivalent(P("x = 5"), P("x = 6"))
    assert not equivalent(P("x > 5"), P("x >= 5"))
    assert not equivalent(P("a = 1 AND b = 2"), P("a = 1 OR b = 2"))
