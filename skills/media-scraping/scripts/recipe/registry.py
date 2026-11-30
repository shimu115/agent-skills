"""SQLite registry for local naming recipes and plan attempts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from . import (
    API_VERSION,
    MEDIA_TYPES,
    PLAN_STATUSES,
    RECIPE_KEY_RE,
    RECIPE_STATUSES,
    SCHEMA_VERSION,
    RecipeError,
    normalize_group_key,
)

MAX_SCRIPT_BYTES = 256 * 1024


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS recipes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    recipe_key      TEXT NOT NULL UNIQUE,
    version         INTEGER NOT NULL DEFAULT 1,
    api_version     INTEGER NOT NULL DEFAULT 1,
    release_group   TEXT NOT NULL,
    release_group_key TEXT NOT NULL,
    layout_key      TEXT NOT NULL,
    media_type      TEXT NOT NULL,
    series_key      TEXT,
    match_patterns  TEXT NOT NULL DEFAULT '[]',
    script_path     TEXT NOT NULL,
    script_sha256   TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'candidate'
                    CHECK (status IN ('candidate','active','disabled')),
    priority        INTEGER NOT NULL DEFAULT 0,
    success_count   INTEGER NOT NULL DEFAULT 0,
    failure_count   INTEGER NOT NULL DEFAULT 0,
    last_used_at    TEXT,
    note            TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_recipes_lookup
    ON recipes(release_group_key, media_type, status);

CREATE TABLE IF NOT EXISTS recipe_plans (
    plan_id             TEXT PRIMARY KEY,
    run_id              TEXT NOT NULL,
    recipe_id           INTEGER NOT NULL REFERENCES recipes(id),
    recipe_key          TEXT NOT NULL,
    recipe_version      INTEGER NOT NULL,
    script_sha256       TEXT NOT NULL,
    context_sha256      TEXT NOT NULL,
    context_json        TEXT NOT NULL,
    plan_json           TEXT NOT NULL,
    review_json         TEXT,
    status              TEXT NOT NULL,
    agent_review_note   TEXT,
    apply_manifest_json TEXT,
    verify_manifest_json TEXT,
    promote_manifest_json TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_recipe_plans_run
    ON recipe_plans(run_id);
CREATE INDEX IF NOT EXISTS idx_recipe_plans_recipe
    ON recipe_plans(recipe_id, created_at);
"""


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def workspace_paths(workspace: str) -> Tuple[str, str]:
    workspace = os.path.abspath(os.path.expanduser(workspace))
    return (
        os.path.join(workspace, "data", "recipes.db"),
        os.path.join(workspace, "recipes"),
    )


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    conn.execute("PRAGMA user_version = %d" % SCHEMA_VERSION)
    conn.commit()


def connect(workspace: str, create: bool = False) -> Optional[sqlite3.Connection]:
    db_path, _ = workspace_paths(workspace)
    exists = os.path.exists(db_path)
    if not exists and not create:
        return None
    if not exists:
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
    if version > SCHEMA_VERSION:
        conn.close()
        raise RecipeError(
            "recipes.db schema version %d is newer than supported version %d"
            % (version, SCHEMA_VERSION)
        )
    if version < SCHEMA_VERSION:
        if not create:
            conn.close()
            return None
        _create_schema(conn)
    return conn


def _check_status(value: str, allowed: set, label: str) -> str:
    if value not in allowed:
        raise RecipeError("%s must be one of %s" % (label, ", ".join(sorted(allowed))))
    return value


def resolve_script_path(workspace: str, script: str) -> Tuple[str, str]:
    """Return (absolute path, POSIX path relative to <workspace>/recipes)."""

    _, recipes_dir = workspace_paths(workspace)
    recipes_real = os.path.realpath(recipes_dir)
    candidate = script
    if not os.path.isabs(candidate):
        candidate = os.path.join(recipes_dir, candidate)
    absolute = os.path.realpath(os.path.abspath(candidate))
    if not os.path.isfile(absolute):
        raise RecipeError("recipe script does not exist: %s" % script)
    if os.path.islink(os.path.abspath(candidate)):
        raise RecipeError("recipe script must not be a symlink: %s" % script)
    try:
        common = os.path.commonpath([os.path.normcase(absolute), os.path.normcase(recipes_real)])
    except ValueError:
        common = ""
    if common != os.path.normcase(recipes_real):
        raise RecipeError("recipe script must be inside %s" % recipes_real)
    if not absolute.lower().endswith(".py"):
        raise RecipeError("recipe script must be a .py file")
    rel = os.path.relpath(absolute, recipes_real).replace(os.sep, "/")
    return absolute, rel


def script_path_for(workspace: str, row: Dict[str, Any]) -> str:
    _, recipes_dir = workspace_paths(workspace)
    recipes_real = os.path.realpath(recipes_dir)
    joined = os.path.join(recipes_dir, row["script_path"].replace("/", os.sep))
    absolute = os.path.realpath(os.path.abspath(joined))
    try:
        common = os.path.commonpath([os.path.normcase(absolute), os.path.normcase(recipes_real)])
    except ValueError:
        common = ""
    if common != os.path.normcase(recipes_real):
        raise RecipeError("registered recipe path escapes %s" % recipes_real)
    if not os.path.isfile(absolute):
        raise RecipeError("recipe script is missing: %s" % absolute)
    if os.path.islink(os.path.abspath(joined)):
        raise RecipeError("recipe script must not be a symlink: %s" % absolute)
    return absolute


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def script_hash_for(workspace: str, row: Dict[str, Any]) -> Tuple[str, str]:
    path = script_path_for(workspace, row)
    try:
        return path, file_sha256(path)
    except OSError as exc:
        raise RecipeError("cannot read recipe script %s: %s" % (path, exc))


def _public_recipe(row: sqlite3.Row) -> Dict[str, Any]:
    data = dict(row)
    try:
        data["match_patterns"] = json.loads(data.get("match_patterns") or "[]")
    except ValueError:
        data["match_patterns"] = []
    return data


def _normalize_series_key(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def register_recipe(
    conn: sqlite3.Connection,
    *,
    recipe_key: str,
    release_group: str,
    media_type: str,
    layout_key: str,
    match_patterns: List[str],
    script_path: str,
    script_sha256: str,
    series_key: Optional[str] = None,
    api_version: int = API_VERSION,
    priority: int = 0,
    note: str = "",
    update: bool = False,
) -> Dict[str, Any]:
    if not RECIPE_KEY_RE.fullmatch(recipe_key):
        raise RecipeError(
            "recipe_key must match %s" % RECIPE_KEY_RE.pattern
        )
    _check_status(media_type, MEDIA_TYPES, "media_type")
    if not layout_key.strip():
        raise RecipeError("layout_key must not be empty")
    if not match_patterns:
        raise RecipeError("at least one --match-pattern is required")
    for pattern in match_patterns:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise RecipeError("invalid match pattern %r: %s" % (pattern, exc))
    if api_version != API_VERSION:
        raise RecipeError("only recipe API version %d is supported" % API_VERSION)
    series_key = _normalize_series_key(series_key)
    group_key = normalize_group_key(release_group)
    now = now_text()
    existing = conn.execute(
        "SELECT * FROM recipes WHERE recipe_key = ?", (recipe_key,)
    ).fetchone()
    patterns_json = json.dumps(match_patterns, ensure_ascii=False)
    if existing is not None and not update:
        raise RecipeError(
            "recipe %s already exists; pass --update to replace it" % recipe_key
        )
    with conn:
        if existing is None:
            cursor = conn.execute(
                """
                INSERT INTO recipes (
                    recipe_key, version, api_version, release_group,
                    release_group_key, layout_key, media_type, series_key,
                    match_patterns, script_path, script_sha256, status,
                    priority, success_count, failure_count, note,
                    created_at, updated_at
                ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'candidate', ?, 0, 0, ?, ?, ?)
                """,
                (
                    recipe_key,
                    api_version,
                    release_group,
                    group_key,
                    layout_key,
                    media_type,
                    series_key,
                    patterns_json,
                    script_path,
                    script_sha256,
                    int(priority),
                    note,
                    now,
                    now,
                ),
            )
            recipe_id = int(cursor.lastrowid)
        else:
            recipe_id = int(existing["id"])
            conn.execute(
                """
                UPDATE recipes SET
                    version = version + 1,
                    api_version = ?,
                    release_group = ?,
                    release_group_key = ?,
                    layout_key = ?,
                    media_type = ?,
                    series_key = ?,
                    match_patterns = ?,
                    script_path = ?,
                    script_sha256 = ?,
                    status = 'candidate',
                    priority = ?,
                    success_count = 0,
                    failure_count = 0,
                    note = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    api_version,
                    release_group,
                    group_key,
                    layout_key,
                    media_type,
                    series_key,
                    patterns_json,
                    script_path,
                    script_sha256,
                    int(priority),
                    note,
                    now,
                    recipe_id,
                ),
            )
    row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    return _public_recipe(row)


def get_recipe(conn: sqlite3.Connection, ident: Any) -> Dict[str, Any]:
    if isinstance(ident, int) or (isinstance(ident, str) and ident.isdigit()):
        row = conn.execute("SELECT * FROM recipes WHERE id = ?", (int(ident),)).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM recipes WHERE recipe_key = ?", (str(ident),)
        ).fetchone()
    if row is None:
        raise RecipeError("recipe not found: %s" % ident)
    return _public_recipe(row)


def list_recipes(
    conn: sqlite3.Connection,
    status: Optional[str] = None,
    media_type: Optional[str] = None,
    release_group: Optional[str] = None,
) -> List[Dict[str, Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if status:
        clauses.append("status = ?")
        params.append(status)
    if media_type:
        clauses.append("media_type = ?")
        params.append(media_type)
    if release_group is not None:
        clauses.append("release_group_key = ?")
        params.append(normalize_group_key(release_group))
    sql = "SELECT * FROM recipes"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id"
    return [_public_recipe(row) for row in conn.execute(sql, params).fetchall()]


def set_recipe_status(conn: sqlite3.Connection, ident: Any, status: str) -> Dict[str, Any]:
    _check_status(status, RECIPE_STATUSES, "status")
    recipe = get_recipe(conn, ident)
    with conn:
        conn.execute(
            "UPDATE recipes SET status = ?, updated_at = ? WHERE id = ?",
            (status, now_text(), recipe["id"]),
        )
    return get_recipe(conn, recipe["id"])


def patterns_match(row: Dict[str, Any], names: List[str]) -> Tuple[bool, str]:
    patterns = row.get("match_patterns") or []
    if not patterns:
        return False, "no match patterns"
    compiled = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(pattern))
        except re.error as exc:
            return False, "invalid pattern %r: %s" % (pattern, exc)
    for name in names:
        if not any(regex.search(name) for regex in compiled):
            return False, "source does not match layout: %s" % name
    return True, ""


def find_matches(
    conn: sqlite3.Connection, context: Dict[str, Any]
) -> List[Dict[str, Any]]:
    group_key = normalize_group_key(context.get("release_group", ""))
    media_type = context["media_type"]
    context_series = _normalize_series_key(context.get("series_key"))
    names = [source["name"] for source in context["sources"]]
    rows = conn.execute(
        """
        SELECT * FROM recipes
        WHERE release_group_key = ? AND media_type = ? AND status != 'disabled'
        ORDER BY priority DESC, id
        """,
        (group_key, media_type),
    ).fetchall()
    matches: List[Dict[str, Any]] = []
    for raw in rows:
        row = _public_recipe(raw)
        recipe_series = _normalize_series_key(row.get("series_key"))
        if recipe_series is not None:
            if context_series is None or recipe_series.casefold() != context_series.casefold():
                continue
        pattern_ok, pattern_error = patterns_match(row, names)
        if not pattern_ok:
            continue
        score = int(row.get("priority") or 0)
        if recipe_series is not None:
            score += 40
        if row.get("status") == "active":
            score += 5
        item = dict(row)
        item["score"] = score
        item["pattern_error"] = pattern_error
        try:
            path, actual = script_hash_for(context["workspace"], row)
            item["script_abs"] = path
            item["hash_actual"] = actual
            item["hash_ok"] = actual == row["script_sha256"]
            item["hash_error"] = (
                "" if item["hash_ok"] else "script hash does not match registry"
            )
        except RecipeError as exc:
            item["script_abs"] = None
            item["hash_actual"] = None
            item["hash_ok"] = False
            item["hash_error"] = str(exc)
        matches.append(item)
    matches.sort(key=lambda item: (-item["score"], item["id"]))
    return matches


def update_recipe_success(conn: sqlite3.Connection, recipe_id: int) -> None:
    with conn:
        conn.execute(
            """
            UPDATE recipes SET success_count = success_count + 1,
                status = CASE WHEN status = 'candidate' THEN 'active' ELSE status END,
                last_used_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (now_text(), now_text(), recipe_id),
        )


def update_recipe_failure(
    conn: sqlite3.Connection, recipe_id: int, disable: bool = True
) -> None:
    with conn:
        conn.execute(
            """
            UPDATE recipes SET failure_count = failure_count + 1,
                status = CASE WHEN ? THEN 'disabled' ELSE status END,
                last_used_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (1 if disable else 0, now_text(), now_text(), recipe_id),
        )


def create_plan(
    conn: sqlite3.Connection,
    *,
    context: Dict[str, Any],
    recipe: Dict[str, Any],
    plan: Dict[str, Any],
    context_sha256: str,
) -> Dict[str, Any]:
    plan_id = uuid.uuid4().hex
    now = now_text()
    with conn:
        conn.execute(
            """
            INSERT INTO recipe_plans (
                plan_id, run_id, recipe_id, recipe_key, recipe_version,
                script_sha256, context_sha256, context_json, plan_json,
                status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'planned', ?, ?)
            """,
            (
                plan_id,
                context["run_id"],
                recipe["id"],
                recipe["recipe_key"],
                recipe["version"],
                recipe["script_sha256"],
                context_sha256,
                json.dumps(context, ensure_ascii=False, sort_keys=True),
                json.dumps(plan, ensure_ascii=False, sort_keys=True),
                now,
                now,
            ),
        )
    return get_plan(conn, plan_id)


def _plan_public(row: sqlite3.Row) -> Dict[str, Any]:
    data = dict(row)
    for key in ("context_json", "plan_json", "review_json",
                "apply_manifest_json", "verify_manifest_json",
                "promote_manifest_json"):
        if data.get(key):
            try:
                data[key[:-5] if key.endswith("_json") else key] = json.loads(data[key])
            except ValueError:
                data[key[:-5] if key.endswith("_json") else key] = None
    return data


def get_plan(conn: sqlite3.Connection, plan_id: str) -> Dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM recipe_plans WHERE plan_id = ?", (plan_id,)
    ).fetchone()
    if row is None:
        raise RecipeError("plan not found: %s" % plan_id)
    return _plan_public(row)


def update_plan(conn: sqlite3.Connection, plan_id: str, **fields: Any) -> Dict[str, Any]:
    allowed = {
        "status", "review_json", "agent_review_note",
        "apply_manifest_json", "verify_manifest_json", "promote_manifest_json",
    }
    updates: List[str] = []
    params: List[Any] = []
    for key, value in fields.items():
        if key not in allowed:
            raise RecipeError("unsupported plan field: %s" % key)
        if key == "status":
            _check_status(value, PLAN_STATUSES, "plan status")
        if key.endswith("_json") and value is not None and not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False, sort_keys=True)
        updates.append("%s = ?" % key)
        params.append(value)
    if not updates:
        return get_plan(conn, plan_id)
    updates.append("updated_at = ?")
    params.append(now_text())
    params.append(plan_id)
    with conn:
        cursor = conn.execute(
            "UPDATE recipe_plans SET %s WHERE plan_id = ?" % ", ".join(updates),
            params,
        )
        if cursor.rowcount != 1:
            raise RecipeError("plan not found: %s" % plan_id)
    return get_plan(conn, plan_id)


def list_plans(
    conn: sqlite3.Connection,
    run_id: Optional[str] = None,
    recipe_id: Optional[int] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if run_id:
        clauses.append("run_id = ?")
        params.append(run_id)
    if recipe_id is not None:
        clauses.append("recipe_id = ?")
        params.append(recipe_id)
    sql = "SELECT * FROM recipe_plans"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    return [_plan_public(row) for row in conn.execute(sql, params).fetchall()]
