"""Synthetic finite instances for the external SQL grader audit.

Schema adapted from Wang Jinshui (2020), https://doi.org/10.5281/zenodo.6526769,
CC BY 4.0, https://creativecommons.org/licenses/by/4.0/. The published diagram
specifies keys, and the pinned course database provides SQLite affinities.
Only the supplemental rows are synthetic. The original database stays local.
No DDL, function, source DB path or learner identifier comes from submitted SQL.
"""

from collections import Counter
from dataclasses import dataclass

INTEGER = frozenset({"id", "year_born", "production_year", "year_of_award"})
REAL = {"crew": {"id"}, "scene": {"production_year"}, "restriction": {"production_year"},
        "crew_award": {"id"}, "writer_award": {"id", "production_year", "year_of_award"}}


@dataclass(frozen=True)
class Relation:
    columns: str
    key: str
    references: tuple[str, ...] = ()


MOVIE = "title production_year"
WORK = "id title production_year"
HONOR = "award_name year_of_award category"
MOVIE_AWARD = f"{MOVIE} {HONOR}"
WORK_AWARD = f"{WORK} {HONOR}"
ROLE = f"{MOVIE} description"
SCENE = f"{MOVIE} scene_no"
SCHEMA = {
    "movie": Relation(f"{MOVIE} country run_time major_genre", MOVIE),
    "person": Relation("id first_name last_name year_born", "id"),
    "award": Relation("award_name institution country", "award_name"),
    "restriction_category": Relation("description country", "description country"),
    "director": Relation(WORK, MOVIE, ("movie", "person")),
    "writer": Relation(f"{WORK} credits", WORK, ("movie", "person")),
    "crew": Relation(f"{WORK} contribution", WORK, ("movie", "person")),
    "scene": Relation(f"{SCENE} description", SCENE, ("movie",)),
    "role": Relation(f"{WORK} description credits", ROLE, ("movie", "person")),
    "restriction": Relation(f"{ROLE} country", f"{ROLE} country", ("movie", "restriction_category")),
    "appearance": Relation(f"{ROLE} scene_no", f"{ROLE} scene_no", ("scene", "role")),
    "movie_award": Relation(f"{MOVIE_AWARD} result", MOVIE_AWARD, ("movie", "award")),
    "crew_award": Relation(f"{WORK_AWARD} result", WORK_AWARD, ("crew", "award")),
    "director_award": Relation(f"{MOVIE_AWARD} result", MOVIE_AWARD, ("director", "award")),
    "writer_award": Relation(f"{WORK_AWARD} result", WORK_AWARD, ("writer", "award")),
    "actor_award": Relation(f"{ROLE} {HONOR} result", f"{ROLE} {HONOR}", ("role", "award")),
}


def affinity(table, col):
    if col in {"scene_no", "run_time"} or col in REAL.get(table, set()):
        return "REAL"
    return "INTEGER" if col in INTEGER else "TEXT"


def _ddl(table, relation, *, keys=True):
    columns = [f'{col} {affinity(table, col)}' + (" NOT NULL" if col in relation.key.split() else "")
               for col in relation.columns.split()]
    if not keys:
        # Original course tables have no indexes, matching the archival DDL.
        return f'CREATE TABLE "{table}" ({", ".join(columns)})'

    columns.append(f'PRIMARY KEY ({", ".join(relation.key.split())})')
    for parent in relation.references:
        key = ", ".join(SCHEMA[parent].key.split())
        columns.append(f"FOREIGN KEY ({key}) REFERENCES {parent} ({key})")
    return f'CREATE TABLE "{table}" ({", ".join(columns)})'


DDL = [_ddl(name, relation) for name, relation in SCHEMA.items()]


def as_tables(rows):
    if not set(rows) <= SCHEMA.keys():
        raise ValueError("Unknown relation.")
    return [{"name": k, "columns": relation.columns.split(), "rows": rows.get(k, [])} for k, relation in SCHEMA.items()]


# Extra tables named by a submission are included too. No arbitrary identifier can create a table.
REQUIRED = {
    1: "writer person", 2: "movie", 3: "person", 4: "person director writer", 5: "person writer",
    6: "restriction", 7: "person", 8: "person director movie_award", 9: "person writer writer_award",
    10: "scene role appearance", 11: "movie movie_award crew_award actor_award director_award writer_award",
    12: "director person", 13: "director_award director", 14: "writer director", 15: "person role",
}
WIDTHS = (0, 1, 2, 1, 3, 2, 1, 3, 4, 1, 1, 1, 1, 4, 1, 5)


def solutions(rows):
    """Independent bag-valued Python semantics for all 15 assignments."""
    people = {i: (f, l, year) for i, f, l, year in rows["person"]}
    years = sorted({y for _, _, y in people.values() if y is not None}, reverse=True)
    films = {(title, year) for title, year, *_ in rows["movie"]}
    writers = {(i, t, y) for i, t, y, _ in rows["writer"]}
    directors = {(t, y): i for i, t, y in rows["director"]}
    both = Counter(i for i, t, y in rows["director"] if (i, t, y) in writers)
    ndirectors = set(directors.values())
    works = Counter(i for i, _, _ in writers | set(map(tuple, rows["director"])) if i is not None)
    roles = Counter(i for i, *_ in rows["role"] if i is not None)
    honors = set()
    for table in ("crew_award", "writer_award", "actor_award", "director_award", "movie_award"):
        offset = int(table in ("crew_award", "writer_award"))
        honors.update(tuple(row[offset:offset+2]) for row in rows[table] if (row[-1] or "").lower() == "won")
    winners = {directors[t, y] for t, y, *_, result in rows["director_award"]
               if (result or "").lower() == "won" and (t, y) in directors}
    scenes = {(t, y, n) for t, y, n, _ in rows["scene"]}
    actors = {(t, y, desc): i for i, t, y, desc, _ in rows["role"]}
    seen = Counter(actors[t, y, desc] for t, y, desc, n in rows["appearance"]
                   if t.lower() == "psycho" and y == 1960 and (t, y, n) in scenes and (t, y, desc) in actors)

    def name(person):
        return tuple((s or "").lower() for s in people[person][:2])

    return {
        1: [(len({i for i, _, _ in writers if i in people and people[i][2] == 1935}),)],
        2: list(Counter(y for _, y in films if 1991 <= y <= 1993).items()),
        3: [(i,) for i, (_, _, year) in people.items() if len(years) > 1 and year == years[1]],
        4: [(i, *people[i][:2]) for i, n in both.items() if n >= 2 and i in people],
        5: [(t, y) for i, t, y in writers if i in people and name(i) == ("kevin", "williamson")],
        6: [(country,) for t, _, desc, country in rows["restriction"] if t.lower() == "shakespeare in love" and desc == "M"],
        7: [(i, *people[i][:2]) for i, (_, _, year) in people.items() if years and year == years[0]],
        8: [(t, y, *people[directors[t, y]][:2]) for t, y, award, _, cat, result in rows["movie_award"]
            if award.lower() == "bafta film award" and cat.lower() == "best film" and (result or "").lower() == "won"
            and directors.get((t, y)) in people],
        9: [(sum(1 for i, t, y, _, award_year, _, result in rows["writer_award"]
                 if (i, t, y) in writers and i in people and name(i) == ("woody", "allen")
                 and (result or "").lower() == "won" and 1991 <= award_year <= 1995),)],
        10: [(i,) for i, n in seen.items() if n == 1],
        11: [(len(films - honors),)],
        12: [(len(set(people) - ndirectors),)],
        13: [(directors[t, y], award, year, cat) for t, y, award, year, cat, result in rows["director_award"]
             if (result or "").lower() == "nominated" and (t, y) in directors and directors[t, y] not in winners],
        14: [(i,) for i, n in works.items() if n == max(works.values())],
        15: [(*people[i][:2], t, y, desc) for i, t, y, desc, _ in rows["role"]
             if i in people and roles[i] == max(roles.values())],
    }


def synthetic(variant=0):
    """Preserve declared keys and the unique youngest, vary ties, genre, credit overlap and award boundary."""
    if variant not in range(3):
        raise ValueError("Use one of the three declared external stress instances.")
    # Fictional entries; names and films explicitly named in the assignment are kept as query constants.
    rows = {name: [] for name in SCHEMA}
    shift = 3000*(variant+1)
    a, b, c, d, e, f, h = [shift+n for n in (63, 31, 4, 96, 11, 40, 55)]
    rows["person"] = [(b, "Kevin", "Williamson", 1935), (a, "Woody", "Allen", 1934),
                      (c, "Lea", "Sun", 1978), (d, "Ben", "Lin", 1988), (e, "May", "Xi", 1935),
                      (f, "Kai", "Lu", 1978 if variant != 1 else 1962), (h, "Ena", "Xu", 1935)]
    films = [("Spring", 1990), ("River", 1991), ("Spring", 1992), ("Fall", 1993),
             ("West", 1994), ("Psycho", 1960), ("Psycho", 1992), ("Shakespeare in Love", 1998)]
    if variant == 1:
        films[3] = ("East", 1991)
    rows["movie"] = [(*key, "NZ", 90+i, "Drama") for i, key in enumerate(films)]
    rows["director"] = [(actor, *key) for actor, key in zip([a, a, a, b, b, c, c, e], films, strict=True)]
    credits = [(a, 0), (a, 1), (a, 2), (b, 1), (b, 3), (b, 4), (c, 3), (d, 0), (e, 5)]
    if variant != 1:
        credits.append((a, 6))
    if variant == 2:
        credits.append((b, 6))
    rows["writer"] = [(i, *films[k], "screenplay") for i, k in credits]
    rows["crew"] = [(c, *films[1], "sound")]
    rows["restriction_category"] = [("M", "NZ"), ("M", "AU"), ("PG", "CA")]
    rows["restriction"] = [(*films[-1], "M", "NZ"), (*films[-1], "PG", "CA"), (*films[1], "M", "AU")]
    if variant != 1:
        rows["restriction"].append((*films[-1], "M", "AU"))
    rows["scene"] = [(*films[k], i, "part") for k in (5, 6) for i in (1, 2)]
    rows["role"] = [(f, *films[5], "Guard", "cast"), (d, *films[5], "Nurse", "cast"),
                    (e, *films[5], "Poet", "cast"), (d, *films[6], "Poet", "cast"),
                    (e, *films[2], "Guest", "cast")]
    if variant == 1:
        rows["role"].append((d, *films[3], "Singer", "cast"))
    rows["appearance"] = [(*films[5], "Guard", 2), (*films[5], "Nurse", 1), (*films[5], "Nurse", 2),
                          (*films[6], "Poet", 2), (*films[5], "Poet", 2)]
    award = "BAFTA Film Award"
    rows["award"] = [(award, "Academy", "UK"), ("Award X", "Guild", "NZ")]
    rows["movie_award"] = [(*films[0], award, 1991, "Best Film", "Won"),
                           (*films[2], award, 1993, "Best Film", "nominated"),
                           (*films[4], award, 1995, "Other", "won")]
    rows["writer_award"] = [(a, *films[0], "Award X", 1991, "Script", "won"),
                            (a, *films[1], "Award X", 1995, "Script", "WON"),
                            (a, *films[2], "Award X", 1996, "Script", "won"),
                            (b, *films[1], "Award X", 1994, "Script", "won")]
    rows["director_award"] = [(*films[0], "Award X", 1991, "Directing", "nominated"),
                              (*films[2], "Award X", 1993, "Directing", "Won"),
                              (*films[3], "Award X", 1994, "Directing", "nominated")]
    rows["actor_award"] = [(*films[5], "Poet", "Award X", 1961, "Cast", "won")]
    rows["crew_award"] = [(c, *films[1], "Award X", 1992, "Sound", "won")]
    if variant == 2:
        for name in ("director_award", "writer_award", "crew_award", "actor_award", "movie_award"):
            rows[name] = []
        rows["restriction"] = [(*films[1], "M", "AU")]
        rows["writer"] = [r for r in rows["writer"] if r[0] != b]
        rows["appearance"] = []
        rows["person"].reverse()
    return rows


def review_control(exercise):
    """One-factor follow-ups on synthetic(0), selected after inspecting aggregate disagreements."""
    tables = synthetic(0)
    if exercise == 3:
        key = "break_second_youngest_tie"
        person = tables["person"][5]
        tables["person"][5] = (*person[:-1], 1968)
    elif exercise == 8:
        key = "distinguish_films_with_the_same_title"
        for name, relation in SCHEMA.items():
            fields = relation.columns.split()
            if "title" not in fields or "production_year" not in fields:
                continue
            title, year = fields.index("title"), fields.index("production_year")
            for index, row in enumerate(tables[name]):
                if (row[title], row[year]) == ("Spring", 1992):
                    tables[name][index] = (*row[:title], "Spring Two", *row[title+1:])
    elif exercise == 9:
        key = "use_distinct_award_names_for_two_wins"
        row = tables["writer_award"][1]
        tables["writer_award"][1] = (*row[:3], "BAFTA Film Award", *row[4:])
    elif exercise == 15:
        key = "break_top_role_count_tie"
        # The guest role has no scene or award dependents.
        tables["role"] = [row for row in tables["role"] if row[3] != "Guest"]
    else:
        raise ValueError("No registered follow-up for this exercise.")
    return key, tables

def sensitivity_probes(exercise):
    """Post-hoc, one change at a time. Always start with the first stress instance."""
    if exercise in (3, 8, 9, 15):
        yield review_control(exercise)
    if exercise == 13:
        yield review_control(8)  # The two films are also both in director_award.
        tables = synthetic(0)
        # The original nominee won an award for a different film. Reassign just
        # the winning film to a third director with no other awards.
        role = tables["director"][2]
        tables["director"][2] = (tables["person"][2][0], *role[1:])
        yield "separate_nominee_from_winner", tables
    award_table = {8: "movie_award", 9: "writer_award", 13: "director_award"}.get(exercise)
    if award_table:
        tables = synthetic(0)
        tables[award_table] = [(*row[:-1], row[-1].lower()) for row in tables[award_table]]
        yield "lowercase_award_results", tables
