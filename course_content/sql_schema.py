"""Immutable schema shared by the SQL exercise catalogs."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[tuple[str, str], ...]
    constraints: str

    @property
    def ddl(self) -> str:
        columns = ", ".join(f'"{name}" {kind}' for name, kind in self.columns)
        return f'CREATE TABLE "{self.name}" ({columns}, {self.constraints})'

    def view(self, rows: list[list]) -> dict:
        return {"name": self.name, "columns": [c[0] for c in self.columns],
                "types": [c[1] for c in self.columns], "rows": [list(row) for row in rows]}


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    topic: str
    concepts: tuple[str, ...]
    prompt: str
    starter_sql: str
    tables: tuple[Table, ...]
    reference_sql: str
    ordered: bool = False
    # Only declare features that the public prompt explicitly requires.
    required_features: tuple[str, ...] = ()
    forbidden_features: tuple[str, ...] = ()
    allow_alternative: bool = False
