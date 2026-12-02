import pytest

from pim import Engine

# 12 rows; x>0 rows: ids 1,4,8,9,11 -- the rest (incl. NULL x) is complement
ROWS = [
    {"id": 1, "g": "a", "x": 5},
    {"id": 2, "g": "a", "x": -3},
    {"id": 3, "g": "a", "x": None},
    {"id": 4, "g": "b", "x": 7},
    {"id": 5, "g": "b", "x": 0},
    {"id": 6, "g": "c", "x": None},
    {"id": 7, "g": "c", "x": None},
    {"id": 8, "g": "d", "x": 2},
    {"id": 9, "g": "d", "x": 9},
    {"id": 10, "g": "e", "x": -1},
    {"id": 11, "g": None, "x": 4},
    {"id": 12, "g": None, "x": None},
]


@pytest.fixture
def engine():
    e = Engine()
    e.create_table("t", ["id", "g", "x"])
    e.insert("t", ROWS)
    e.create_index("idx_pos", "t", "x", "x > 0")
    e.create_index("idx_g", "t", "g", "x > 0")
    return e
