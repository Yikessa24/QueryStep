"""Python oracles independent of the SQL reference implementations."""

from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP

import pytest

from course_content.advanced import ADVANCED_TASKS, EXPO, GRAPH, POWER
from course_content.sql_tasks import SCENARIOS, _dataset
from evals.sql_audit import references


def groups(rows, key):
    by = defaultdict(list)
    for row in rows:
        by[key(row)].append(row)
    return by


def answers(task, data):
    t = task.id
    if task.tables == POWER:
        rows, = data
        if t == "meter_gap":
            return [(i, None if a is None or b is None else max(0, b-a)) for i, _, _, a, b in rows]
        if t == "meter_missing":
            return [(i, s) for i, s, _, a, b in rows if (a is None) != (b is None)]
        if t == "complete_days":
            return [(s, d, sum(r[3] for r in g), sum(r[4] for r in g))
                    for (s, d), g in groups(rows, lambda r: tuple(r[1:3])).items() if all(None not in r for r in g)]
        if t == "first_report":
            return [(i, s, d) for i, s, d, *_ in rows if d == min(r[2] for r in rows if r[1] == s)]
        if t == "rising_demand":
            return {(a[1], b[2]) for a in rows for b in rows if a[1] == b[1] and b[2] - a[2] == 1
                    and None not in (a[4], b[4]) and b[4] > a[4]}
        if t == "top_supply":
            levels = sorted({r[3] for r in rows if r[3] is not None}, reverse=True)
            return sorted((r[0], r[3]) for r in rows if r[3] in levels[1:2])
    if task.tables == EXPO:
        artists, rooms, works = data
        countries, floors = dict(artists), dict(rooms)
        if t == "exhibit_floor":
            return [(f, len({countries[a] for _, a, r, _ in works if floors.get(r) == f}))
                    for f in set(floors.values())]
        if t == "unassigned_art":
            return [(a, len(g)) for a, g in groups(works, lambda w: w[1]).items() if all(w[2] is None for w in g)]
        if t == "free_rooms":
            return [(r, f) for r, f in rooms if not any(w[2] == r for w in works)]
        if t == "catalogue":
            levels = {a: {floors[w[2]] for w in works if w[1] == a and w[2] is not None} for a in countries}
            return [(a, len(g)) for a, g in levels.items() if len(g) >= 2]
        if t == "priced_art":
            return sorted([(i, countries[a], p) for i, a, r, p in works if floors.get(r) == 1 and p is not None],
                          key=lambda r: (-r[2], r[0]))[:4]
        if t == "country_price":
            return [(c, sum(p or 0 for _, a, r, p in works if countries[a] == c and r is None))
                    for c in set(countries.values())]
    if task.tables == GRAPH:
        vertices, edges = data
        zones = dict(vertices)
        pairs = {(a, b) for _, a, b, _ in edges}
        if t == "incoming":
            return [(v, sum(b == v for _, _, b, _ in edges)) for v in zones]
        if t == "two_steps":
            return {(a, d) for a, b in pairs for c, d in pairs if b == c and a != d}
        if t == "reciprocal":
            return [(a, b) for a, b in pairs if a < b and (b, a) in pairs]
        if t == "district_cost":
            cross = [e for e in edges if zones[e[1]] != zones[e[2]]]
            return [(k, sum(e[3] for e in g)/len(g)) for k, g in groups(cross, lambda e: zones[e[1]]).items()]
        if t == "sinks":
            return [(s,) for s in {b for _, b in pairs} - {a for a, _ in pairs}]
        if t == "cheapest":
            return [(a, b, min(e[3] for e in g)) for (a, b), g in
                    groups(edges, lambda r: tuple(r[1:3])).items() if len(g) > 1]
    parents, events = data
    limit = {p: target for p, _, target in parents}
    label = {p: title for p, title, _ in parents}
    names = set(label.values())
    grouped = groups(events, lambda e: e[1])
    known = [(i, p, k, v) for i, p, k, v in events if v is not None]
    if t == "over_capacity":
        return [(i, v-limit[p]) for i, p, _, v in known if v > limit[p]]
    if t == "route_peak":
        return [(p, i, v) for i, p, _, v in known if v == max(e[3] for e in known if e[1] == p)]
    if t == "night_flow":
        return [(i, "missing" if v is None else "empty") for i, _, k, v in events if k == "night" and not v]
    if t == "line_coverage":
        return [(l, len({p for _, p, k, _ in events if label[p] == l and k == "day"})) for l in names]
    if t == "daily_mean":
        by = groups([v for v in known if v[2] == "day"], lambda e: e[1])
        return [(p, sum(e[3] for e in g)/len(g)) for p, g in by.items()
                if len(g) >= 2 and sum(e[3] for e in g) >= len(g)*30]
    if t == "unused_capacity":
        return [(p, limit[p]) for p in limit if p not in grouped]
    if t == "wet_share":
        return [(p, sum(e[3] or 0 for e in g if e[2] == "wet"), sum(e[3] or 0 for e in g)) for p, g in grouped.items()]
    if t == "crop_totals":
        by = groups([e for e in known if e[3] > 0], lambda e: label[e[1]])
        return [(k, len({e[1] for e in g})) for k, g in by.items() if len({e[2] for e in g}) == 2]
    if t == "shortfall":
        gaps = [(p, m-sum(e[3] or 0 for e in grouped[p])) for p, m in limit.items()]
        return [r for r in gaps if r[1] > 0]
    if t == "below_average":
        by = groups(known, lambda e: e[2])
        return [(i, k) for i, _, k, v in known if v*len(by[k]) < sum(e[3] for e in by[k])]
    if t == "lightest":
        return sorted([(i, v) for i, _, _, v in known], key=lambda r: (r[1], -r[0]))[:3]
    if t == "dry_only":
        return [(l,) for l in names if {k for _, p, k, _ in events if label[p] == l} == {"dry"}]
    if t == "full_shows":
        return [(p, sum((e[3] or 0) >= limit[p] for e in g), sum(e[3] is not None for e in g))
                for p, g in grouped.items()]
    if t == "seat_band":
        return [(p, "S" if m < 30 else "M" if m <= 60 else "L") for p, m in limit.items()]
    if t == "unsold":
        return [(i, None if v is None else max(0, limit[p]-v)) for i, p, _, v in events]
    if t == "city_capacity":
        totals = {s: sum(m for p, m in limit.items() if label[p] == s) for s in names}
        return [(s, m) for s, m in totals.items() if m == max(totals.values())]
    if t == "missing_play":
        return {(p,) for _, p, k, v in events if k == "play" and v is None}
    if t == "smallest_city":
        return [(p, l) for p, l, m in parents if any(j == l and h > m for _, j, h in parents)]
    if t == "net_moves":
        return [(p, sum((e[3] or 0)*(1 if e[2] == "in" else -1) for e in g)) for p, g in grouped.items()]
    if t == "zero_moves":
        return [(p, sum(e[3] == 0 for e in grouped[p])) for p in limit]
    if t == "busy_zones":
        counts = Counter(label[p] for _, p, k, _ in events if k == "out")
        return sorted(counts.items(), key=lambda x: (-x[1], x[0]))[1:3]
    if t == "small_batches":
        return [(a[0], b[0]) for a in known for b in known if a[2] == "in" and b[2] == "out"
                and a[1] == b[1] and a[3] == b[3]]
    if t == "over_limit":
        return [(i, k) for i, p, k, v in known if v > limit[p] or (v == limit[p] and k == "out")]
    if t == "no_known_move":
        return [(p, len(g)) for p, g in grouped.items() if all(e[3] is None for e in g)]
    if t == "race_best":
        return [(l, min((v for _, p, _, v in known if v > 0 and label[p] == l), default=None)) for l in names]
    if t == "race_goal":
        return [(p,) for p in limit if len({e[2] for e in grouped[p] if 0 < (e[3] or 0) <= limit[p]}) == 2]
    if t == "surface_window":
        return [(i, v) for i, _, k, v in events if (k == "road" and 30 <= (v or 0) <= 60)
                or (k == "track" and v is None)]
    if t == "race_span":
        diff = {}
        for p, g in grouped.items():
            vs = [e[3] for e in g if e[3]]
            if vs:
                diff[p] = max(vs)-min(vs)
        return [(p, v) for p, v in diff.items() if v > 30]
    if t == "race_distinct":
        return [(k, len({v for _, _, s, v in known if k == s and v > 0})) for k in {e[2] for e in events}]
    if t == "race_club":
        return list(Counter(l for p, l in label.items() if p not in grouped).items())
    if t == "main_cost":
        main = groups([e for e in events if e[2] == "main"], lambda e: label[e[1]])
        return [(l, sum(e[3] or 0 for e in main[l]), sum(e[3] is None for e in main[l])) for l in names]
    if t == "dev_budget":
        return [(i, p) for i, p, k, v in known if k == "dev" and v >= 2*limit[p]]
    if t == "slow_main":
        dev = groups([e for e in known if e[2] == "dev"], lambda e: e[1])
        return [(i,) for i, p, k, v in known if k == "main" and dev[p] and all(v > e[3] for e in dev[p])]
    if t == "duplicate_build":
        return [(*k, n) for k, n in Counter((p, k, v) for _, p, k, v in known).items() if n > 1]
    if t == "project_cohort":
        by = groups(parents, lambda r: r[1])
        return [(p, l) for p, l, m in parents if m*len(by[l]) > sum(r[2] for r in by[l])]
    if t == "build_percent":
        return [(i, None if v is None else float((Decimal(v*100)/limit[p]).quantize(Decimal(".1"), ROUND_HALF_UP)))
                for i, p, _, v in events]
    raise AssertionError(t)


@pytest.mark.parametrize("task", ADVANCED_TASKS, ids=lambda t: t.id)
def test_oracle(task):
    pairs = tuple((s, n) for n in (0, 17, 73) for s in SCENARIOS)
    for (s, n), output in zip(pairs, references(task.id, pairs), strict=True):
        assert task.required_features == tuple(f for f in task.required_features if f in output["features"])
        assert not set(task.forbidden_features).intersection(output["features"])
        expected = answers(task, [table["rows"] for table in _dataset(task.id, s, n)["tables"]])
        actual = list(map(tuple, output["rows"]))
        assert actual == expected if task.ordered else Counter(actual) == Counter(expected), (s, n)
