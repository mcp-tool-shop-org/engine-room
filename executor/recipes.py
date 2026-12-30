"""Read the verified recipe layer from the tensor-engine-knowledge DB.

engine-room is the ACTION side; the recipe (knowledge) lives in the readouts KB. This module is
the read-only seam: it loads a recipe + its baselines / constraints / artifacts / compensators /
cross-KB techniques into plain dataclasses the executor acts on. It NEVER writes the KB.
"""

from __future__ import annotations
import contextlib, os, re, sqlite3
from dataclasses import dataclass, field
from pathlib import Path

# default DB location; override with --db or $ER_RECIPES_DB
_HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.environ.get(
    "ER_RECIPES_DB",
    os.path.normpath(os.path.join(_HERE, "..", "..", "readouts", "tensor-engine-knowledge", "engines.db")),
)

_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_WIN_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def validate_slug(slug: str) -> str:
    """Validate a recipe slug against a strict filesystem-safe allowlist.

    Rejects empty values, path separators, drive letters, `..`, characters outside
    `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`, and Windows reserved device names (bare or before a dot).
    """
    if not isinstance(slug, str) or not slug:
        raise RuntimeError("invalid recipe slug: must be a non-empty string")
    if ".." in slug or "/" in slug or "\\" in slug or ":" in slug:
        raise RuntimeError(f"invalid recipe slug (unsafe path characters): {slug!r}")
    if not _SLUG_RE.match(slug):
        raise RuntimeError(f"invalid recipe slug (must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}$): {slug!r}")
    stem = slug.split(".", 1)[0].upper()
    if stem in _WIN_RESERVED_NAMES:
        raise RuntimeError(f"invalid recipe slug (reserved Windows device name): {slug!r}")
    return slug


@dataclass
class Baseline:
    model: str | None
    axis: str
    bound: str | None
    value: float | None
    unit: str | None
    compat_band: str | None


@dataclass
class Constraint:
    ctype: str
    expr: str
    reason: str | None


@dataclass
class Artifact:
    kind: str | None
    ref: str
    sha256: str | None
    store_expect: str | None
    resolvable_ok: int | None


@dataclass
class Compensator:
    step: str
    undo_cmd: str | None
    post_state: str | None
    owner: str | None
    compensatable: str


@dataclass
class Technique:
    kb: str
    slug: str
    name: str | None
    category: str | None  # cross-KB link (training-knowledge)


@dataclass
class RecipeSummary:
    slug: str
    kind: str
    backend: str | None
    verified: int
    executable: int

    def __post_init__(self) -> None:
        validate_slug(self.slug)


@dataclass
class Recipe:
    slug: str
    name: str
    kind: str
    backend: str | None
    axis: str | None
    engine_slug: str | None
    lane: str | None
    summary: str | None
    body: str | None
    verified: int
    executable: int
    baselines: list[Baseline] = field(default_factory=list)
    constraints: list[Constraint] = field(default_factory=list)
    artifacts: list[Artifact] = field(default_factory=list)
    compensators: list[Compensator] = field(default_factory=list)
    techniques: list[Technique] = field(default_factory=list)

    def __post_init__(self) -> None:
        validate_slug(self.slug)


def _conn(db: str) -> sqlite3.Connection:
    if not os.path.exists(db):
        raise SystemExit(f"recipe DB not found: {db}\n  set $ER_RECIPES_DB or pass --db")
    uri = f"{Path(db).resolve().as_uri()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def list_recipe_summaries(db: str = DEFAULT_DB, executable_only: bool = True) -> list[RecipeSummary]:
    """List lightweight recipe summaries in one read-only connection and one SQL query."""
    with contextlib.closing(_conn(db)) as con:
        cur = con.cursor()
        where = "WHERE executable=1" if executable_only else ""
        rows = cur.execute(
            f"SELECT slug, recipe_kind, backend_kind, verified, executable "
            f"FROM recipes {where} ORDER BY recipe_kind, slug"
        ).fetchall()
    return [RecipeSummary(slug=r[0], kind=r[1], backend=r[2], verified=r[3], executable=r[4]) for r in rows]


def list_recipes(db: str = DEFAULT_DB, executable_only: bool = True) -> list[Recipe]:
    """Load full Recipe objects in one read-only connection and at most 6 bulk queries."""
    with contextlib.closing(_conn(db)) as con:
        cur = con.cursor()
        where = "WHERE r.executable=1" if executable_only else ""
        rows = cur.execute(
            f"""SELECT r.id, r.slug, r.name, r.recipe_kind, r.backend_kind, r.measured_axis,
                       r.engine_slug, c.slug, r.summary, r.body, r.verified, r.executable
                FROM recipes r LEFT JOIN categories c ON c.id=r.category_id
                {where}
                ORDER BY r.recipe_kind, r.slug"""
        ).fetchall()
        if not rows:
            return []

        by_id: dict[int, Recipe] = {}
        ordered: list[Recipe] = []
        for row in rows:
            rec = Recipe(
                slug=row[1],
                name=row[2],
                kind=row[3],
                backend=row[4],
                axis=row[5],
                engine_slug=row[6],
                lane=row[7],
                summary=row[8],
                body=row[9],
                verified=row[10],
                executable=row[11],
            )
            by_id[row[0]] = rec
            ordered.append(rec)

        for rid, *cols in cur.execute(
            "SELECT recipe_id, model_name, axis, bound_dir, value, unit, compat_band FROM recipe_baselines"
        ):
            target = by_id.get(rid)
            if target is not None:
                target.baselines.append(Baseline(*cols))

        for rid, *cols in cur.execute("SELECT recipe_id, ctype, expr, reason FROM recipe_constraints"):
            target = by_id.get(rid)
            if target is not None:
                target.constraints.append(Constraint(*cols))

        for rid, *cols in cur.execute(
            "SELECT recipe_id, kind, ref, sha256, store_expect, resolvable_ok FROM recipe_artifacts"
        ):
            target = by_id.get(rid)
            if target is not None:
                target.artifacts.append(Artifact(*cols))

        for rid, *cols in cur.execute(
            "SELECT recipe_id, step, undo_cmd, post_state, owner, compensatable FROM recipe_compensators"
        ):
            target = by_id.get(rid)
            if target is not None:
                target.compensators.append(Compensator(*cols))

        for rid, *cols in cur.execute(
            "SELECT recipe_id, kb, technique_slug, technique_name, technique_cat FROM recipe_techniques"
        ):
            target = by_id.get(rid)
            if target is not None:
                target.techniques.append(Technique(*cols))

        return ordered


def load_recipe(slug: str, db: str = DEFAULT_DB) -> Recipe | None:
    validate_slug(slug)
    with contextlib.closing(_conn(db)) as con:
        cur = con.cursor()
        row = cur.execute(
            """select r.id, r.slug, r.name, r.recipe_kind, r.backend_kind, r.measured_axis,
                                    r.engine_slug, c.slug, r.summary, r.body, r.verified, r.executable
                             from recipes r left join categories c on c.id=r.category_id
                             where r.slug=?""",
            (slug,),
        ).fetchone()
        if not row:
            return None
        rid = row[0]
        rec = Recipe(
            slug=row[1],
            name=row[2],
            kind=row[3],
            backend=row[4],
            axis=row[5],
            engine_slug=row[6],
            lane=row[7],
            summary=row[8],
            body=row[9],
            verified=row[10],
            executable=row[11],
        )
        rec.baselines = [
            Baseline(*r)
            for r in cur.execute(
                "select model_name,axis,bound_dir,value,unit,compat_band from recipe_baselines where recipe_id=?",
                (rid,),
            )
        ]
        rec.constraints = [
            Constraint(*r)
            for r in cur.execute("select ctype,expr,reason from recipe_constraints where recipe_id=?", (rid,))
        ]
        rec.artifacts = [
            Artifact(*r)
            for r in cur.execute(
                "select kind,ref,sha256,store_expect,resolvable_ok from recipe_artifacts where recipe_id=?", (rid,)
            )
        ]
        rec.compensators = [
            Compensator(*r)
            for r in cur.execute(
                "select step,undo_cmd,post_state,owner,compensatable from recipe_compensators where recipe_id=?", (rid,)
            )
        ]
        rec.techniques = [
            Technique(*r)
            for r in cur.execute(
                "select kb,technique_slug,technique_name,technique_cat from recipe_techniques where recipe_id=?", (rid,)
            )
        ]
        return rec
