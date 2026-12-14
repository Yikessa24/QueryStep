"""Reviewed synthetic data and SQL templates for the diagnostic lab."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Fixture:
    id: str
    topic: str
    tables: dict[str, dict[str, str]]
    rows: dict[str, tuple[tuple, ...]]
    queries: dict[str, str]


GROUPING_FIXTURE = "grouping_having@1"
GROUPING_VARIANT = "grouping_having_variant@1"
JOIN_FIXTURE = "left_join_predicate@1"
JOIN_VARIANT = "left_join_predicate_variant@1"

GROUP_COUNTS = "SELECT category, COUNT(*) AS parcel_count FROM parcels GROUP BY category"
GROUPING_QUERIES = {
    "group_counts": GROUP_COUNTS + " ORDER BY category",
    "having_gt": GROUP_COUNTS + " HAVING COUNT(*) > :min_count ORDER BY category",
    "having_gte": GROUP_COUNTS + " HAVING COUNT(*) >= :min_count ORDER BY category",
}

JOIN_FROM = " FROM accounts a LEFT JOIN orders o ON a.id = o.account_id"
JOIN_BASE = "SELECT a.id AS account_id, o.status" + JOIN_FROM
JOIN_QUERIES = {
    "join_on": JOIN_BASE + " AND o.status = 'paid' ORDER BY a.id",
    "join_where": JOIN_BASE + " WHERE o.status = 'paid' ORDER BY a.id",
    "join_count_all": "SELECT COUNT(*) AS total" + JOIN_FROM,
    "join_count_matched": "SELECT COUNT(o.account_id) AS total" + JOIN_FROM,
}
JOIN_TABLES = {
    "accounts": {"id": "INTEGER PRIMARY KEY"},
    "orders": {"account_id": "INTEGER PRIMARY KEY", "status": "TEXT NOT NULL"},
}


def grouping(fixture_id: str, counts: tuple[int, ...]) -> Fixture:
    categories = tuple((index, category) for index, category in enumerate(
        (category for category, count in zip("ABCD", counts, strict=True) for _ in range(count)), start=1
    ))
    return Fixture(fixture_id, "aggregate", {"parcels": {"id": "INTEGER PRIMARY KEY", "category": "TEXT NOT NULL"}},
                   {"parcels": categories}, GROUPING_QUERIES)


def left_join(fixture_id: str, orders: tuple[tuple, ...]) -> Fixture:
    return Fixture(fixture_id, "join", JOIN_TABLES, {"accounts": ((1,), (2,), (3,)), "orders": orders}, JOIN_QUERIES)


FIXTURES = {
    GROUPING_FIXTURE: grouping(GROUPING_FIXTURE, (4, 2, 2, 1)),
    GROUPING_VARIANT: grouping(GROUPING_VARIANT, (4, 1, 1, 1)),
    JOIN_FIXTURE: left_join(JOIN_FIXTURE, ((1, "paid"), (3, "pending"))),
    JOIN_VARIANT: left_join(JOIN_VARIANT, ((1, "paid"), (2, "paid"), (3, "paid"))),
}

# Additional synthetic distributions for evaluation; existing IDs remain immutable.
GROUP_STRESS = {
    "empty": (0, 0, 0, 0), "single": (1, 0, 0, 0), "ties": (3, 3, 3, 3),
    "imbalanced": (12, 0, 1, 5), "threshold": (50, 49, 51, 1), "gaps": (0, 2, 0, 4),
}
JOIN_STRESS = {
    "none": (), "none_paid": ((1, "pending"), (2, "pending"), (3, "cancelled")),
    "one": ((2, "paid"),), "all_but_one": ((1, "paid"), (3, "paid")),
}
for name, counts in GROUP_STRESS.items():
    key = f"grouping_stress_{name}@1"
    FIXTURES[key] = grouping(key, counts)
for name, source in JOIN_STRESS.items():
    key = f"join_stress_{name}@1"
    FIXTURES[key] = left_join(key, source)

PARAMETERIZED_QUERIES = frozenset({"having_gt", "having_gte"})
