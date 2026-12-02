#!/usr/bin/env python3
"""Local recipe registry, plan review, hard-link apply, and promotion.

Usage examples are in ``references/recipe-tool.md``.  This tool is local-only
and uses only the Python standard library.  Recipes never touch files: they
only return a naming plan, which this tool reviews before creating links.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time

sys.dont_write_bytecode = True

from recipe import (
    APPLY_SCHEMA,
    ARTWORK_EXTENSIONS,
    DANMAKU_EXTENSIONS,
    FIND_SCHEMA,
    SUB_EXTENSIONS,
    VIDEO_EXTENSIONS,
    MEDIA_TYPES,
    PLAN_LIST_SCHEMA,
    PLAN_SCHEMA,
    PROMOTE_SCHEMA,
    RECIPE_STATUSES,
    REGISTRY_SCHEMA,
    REVIEW_SCHEMA,
    REJECT_SCHEMA,
    VERIFY_SCHEMA,
    RecipeError,
)
from recipe.context import load_context
from recipe.registry import (
    MAX_SCRIPT_BYTES,
    connect,
    file_sha256,
    find_matches,
    get_plan,
    get_recipe,
    list_plans,
    list_recipes,
    register_recipe,
    resolve_script_path,
    script_hash_for,
    set_recipe_status,
)
from recipe.review import validate_recipe_ast
from recipe.runtime import (
    apply_plan,
    create_plan_for_context,
    promote_recorded_plan,
    reject_recorded_plan,
    review_and_record,
    verify_recorded_plan,
)


def _print_json(payload):
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError, ValueError):
        pass
    print(text)


def _read_config(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise RecipeError("cannot read config %s: %s" % (path, exc))
    if not isinstance(data, dict):
        raise RecipeError("config must be a JSON object: %s" % path)
    return data


def _resolve_workspace(args):
    if args.config and args.workspace:
        raise RecipeError("use --config or --workspace, not both")
    config = _read_config(args.config) if args.config else {}
    workspace = args.workspace or config.get("workspace")
    if not workspace:
        raise RecipeError("--workspace is required (or --config with workspace)")
    workspace = os.path.realpath(
        os.path.abspath(os.path.expanduser(str(workspace)))
    )
    if not os.path.isdir(workspace):
        raise RecipeError("workspace does not exist: %s" % workspace)
    return workspace


def _require_db(workspace):
    conn = connect(workspace, create=False)
    if conn is None:
        raise RecipeError(
            "recipe registry does not exist: %s"
            % os.path.join(workspace, "data", "recipes.db")
        )
    return conn


def _recipe_summary(recipe):
    return {
        "id": recipe["id"],
        "recipe_key": recipe["recipe_key"],
        "version": recipe["version"],
        "release_group": recipe["release_group"],
        "media_type": recipe["media_type"],
        "series_key": recipe.get("series_key"),
        "layout_key": recipe["layout_key"],
        "status": recipe["status"],
        "script_path": recipe["script_path"],
        "script_sha256": recipe["script_sha256"],
        "success_count": recipe["success_count"],
        "failure_count": recipe["failure_count"],
        "last_used_at": recipe["last_used_at"],
        "updated_at": recipe["updated_at"],
    }


def cmd_register(args):
    workspace = _resolve_workspace(args)
    script_abs, script_rel = resolve_script_path(workspace, args.script)
    try:
        size = os.path.getsize(script_abs)
    except OSError as exc:
        raise RecipeError("cannot stat recipe script: %s" % exc)
    if size > MAX_SCRIPT_BYTES:
        raise RecipeError("recipe script is larger than 256 KiB")
    validate_recipe_ast(script_abs)
    conn = connect(workspace, create=True)
    recipe = register_recipe(
        conn,
        recipe_key=args.recipe_key,
        release_group=args.release_group,
        media_type=args.media_type,
        layout_key=args.layout_key,
        match_patterns=args.match_pattern,
        script_path=script_rel,
        script_sha256=file_sha256(script_abs),
        series_key=args.series_key,
        api_version=args.api_version,
        priority=args.priority,
        note=args.note,
        update=args.update,
    )
    _print_json(
        {
            "schema": REGISTRY_SCHEMA,
            "action": "register",
            "recipe": recipe,
        }
    )
    return 0


def cmd_list(args):
    workspace = _resolve_workspace(args)
    conn = connect(workspace, create=False)
    recipes = (
        list_recipes(
            conn,
            status=args.status,
            media_type=args.media_type,
            release_group=args.release_group,
        )
        if conn is not None
        else []
    )
    _print_json(
        {
            "schema": REGISTRY_SCHEMA,
            "action": "list",
            "count": len(recipes),
            "recipes": recipes,
        }
    )
    return 0


def cmd_show(args):
    workspace = _resolve_workspace(args)
    conn = _require_db(workspace)
    recipe = get_recipe(conn, args.recipe)
    _print_json(
        {"schema": REGISTRY_SCHEMA, "action": "show", "recipe": recipe}
    )
    return 0


def cmd_set_status(args):
    workspace = _resolve_workspace(args)
    conn = _require_db(workspace)
    recipe = set_recipe_status(conn, args.recipe, args.status)
    _print_json(
        {"schema": REGISTRY_SCHEMA, "action": "set-status", "recipe": recipe}
    )
    return 0


def cmd_find(args):
    workspace = _resolve_workspace(args)
    context = load_context(args.context, expected_workspace=workspace)
    conn = connect(workspace, create=False)
    matches = find_matches(conn, context) if conn is not None else []
    if not matches:
        status = "none"
        recommended_id = None
    elif len(matches) > 1:
        status = "ambiguous"
        recommended_id = None
    elif matches[0]["hash_ok"]:
        status = "recommended"
        recommended_id = matches[0]["id"]
    else:
        status = "invalid"
        recommended_id = None
    _print_json(
        {
            "schema": FIND_SCHEMA,
            "action": "find",
            "status": status,
            "recommended_id": recommended_id,
            "release_group": context["release_group"],
            "media_type": context["media_type"],
            "source_count": len(context["sources"]),
            "matches": matches,
        }
    )
    return 0


def cmd_plan(args):
    workspace = _resolve_workspace(args)
    if args.timeout < 1 or args.timeout > 120:
        raise RecipeError("--timeout must be between 1 and 120 seconds")
    context = load_context(args.context, expected_workspace=workspace)
    conn = connect(workspace, create=True)
    recipe = get_recipe(conn, args.recipe_id)
    plan_row, items, errors = create_plan_for_context(
        conn, workspace, context, recipe, timeout=args.timeout
    )
    if errors:
        plan_row = get_plan(conn, plan_row["plan_id"])
        _print_json(
            {
                "schema": PLAN_SCHEMA,
                "action": "plan",
                "status": "failed",
                "plan_id": plan_row["plan_id"],
                "recipe": _recipe_summary(recipe),
                "errors": errors,
                "review": plan_row.get("review"),
            }
        )
        return 1
    _print_json(
        {
            "schema": PLAN_SCHEMA,
            "action": "plan",
            "status": "planned",
            "plan_id": plan_row["plan_id"],
            "recipe": _recipe_summary(recipe),
            "items": items,
            "review_required": True,
        }
    )
    return 0


def cmd_review(args):
    workspace = _resolve_workspace(args)
    conn = _require_db(workspace)
    plan_row = get_plan(conn, args.plan_id)
    report = review_and_record(conn, plan_row, workspace)
    _print_json(
        {
            "schema": REVIEW_SCHEMA,
            "action": "review",
            "plan_id": plan_row["plan_id"],
            "report": report,
        }
    )
    return 0 if report.get("status") == "passed" else 1


def cmd_apply(args):
    if not args.agent_reviewed:
        raise RecipeError(
            "apply requires --agent-reviewed; review the plan against SKILL.md first"
        )
    workspace = _resolve_workspace(args)
    conn = _require_db(workspace)
    plan_row = get_plan(conn, args.plan_id)
    manifest = apply_plan(conn, plan_row, workspace, args.note)
    _print_json(
        {
            "schema": APPLY_SCHEMA,
            "action": "apply",
            "plan_id": plan_row["plan_id"],
            "manifest": manifest,
        }
    )
    return 0 if manifest.get("status") == "applied" else 1


def _artifact_identity(context, source):
    unit = None
    if source.get("unit") is not None:
        unit = context["units"][source["unit"]]
    episodic = context["media_type"] in ("tv", "anime", "special")
    role = source["role"]
    if role == "artwork":
        season = episode = 0
        variant = source.get("artwork_kind") or ""
    elif episodic and unit is not None:
        season, episode = unit["season"], unit["episode"]
        variant = ""
    else:
        season = episode = 0
        variant = (unit or {}).get("version") or ""
    language = source.get("language") or ""
    label = None
    match = re.search(r"\[(\d+(?:\.\d+)?)\]", source.get("name") or "")
    if match:
        label = match.group(1)
    return {
        "season": int(season),
        "episode": int(episode),
        "role": role,
        "language": language,
        "variant": variant,
        "source_label": label,
    }


def _logging_available(workspace):
    return os.path.isfile(os.path.join(workspace, "config.json"))


def _record_plan(workspace, plan_row, context, items, unlinks=None):
    """Write the v2 run/artifact/event rows after verify or promote succeeds.

    ``items`` are the successful manifest entries.  In ingest mode each entry
    becomes a staging hardlink event plus a move event; in_place becomes one
    hardlink event.  Artifact state always points at the final library path.
    """
    config = _workspace_config(workspace)
    try:
        from database import connection, models
        from database.repository import Repository
    except ImportError as exc:
        raise RecipeError("logging requires the database dependencies: %s" % exc)

    engine, _settings = connection.build_engine(config)
    connection.create_schema(engine)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    run_id = context["run_id"]
    library_root = context.get("library_root") or workspace
    sources = {source["id"]: source for source in context["sources"]}
    series_key = context.get("series_key")
    recipe = {
        "id": plan_row.get("recipe_id"),
        "recipe_key": plan_row.get("recipe_key"),
        "version": plan_row.get("recipe_version"),
        "script_sha256": plan_row.get("script_sha256"),
    }
    recipe_fields = {
        "plan_id": plan_row.get("plan_id"),
        "recipe_id": recipe.get("id"),
        "recipe_key": recipe.get("recipe_key"),
        "recipe_version": recipe.get("version"),
        "script_sha256": recipe.get("script_sha256"),
    }
    library_dir = context["category"]
    if context["series"].get("collection_dir"):
        library_dir += "/" + context["series"]["collection_dir"]
    library_dir += "/" + context["series"]["folder_name"]
    mode = context["mode"]
    added = 0
    skipped = 0
    errors = 0

    try:
        with engine.begin() as conn:
            repo = Repository(conn)
            if series_key:
                existing = repo.get_series(series_key)
                repo.upsert_series({
                    "series_key": series_key,
                    "title": context["series"]["folder_name"],
                    "original_title": None,
                    "year": context["series"].get("year"),
                    "media_type": context["media_type"],
                    "category": context["category"],
                    "library_dir": library_dir,
                    "source_root": context.get("source_root"),
                    "release_group": context.get("release_group") or "",
                    "active_recipe_id": recipe.get("id"),
                    "airing_status": (existing or {}).get("airing_status") or "airing",
                    "last_checked_at": now,
                    "created_at": (existing or {}).get("created_at") or now,
                    "updated_at": now,
                })
            if not repo.run_exists(run_id):
                started = "%s-%s-%s %s:%s:%s" % (
                    run_id[0:4], run_id[4:6], run_id[6:8],
                    run_id[9:11], run_id[11:13], run_id[13:15],
                )
                repo.insert_run({
                    "run_id": run_id,
                    "started_at": started,
                    "finished_at": now,
                    "workspace": workspace,
                    "mode": mode,
                    "library_path": context.get("library_root") if mode == "ingest" else None,
                    "summary_added": 0,
                    "summary_skipped": 0,
                    "summary_needs_review": 0,
                    "summary_errors": 0,
                    "summary_removed": 0,
                })
            seq = repo.next_item_seq(run_id)
            removed = 0
            for old in unlinks or []:
                repo.insert_item({
                    "run_id": run_id,
                    "seq": seq,
                    "action": "unlink",
                    "media_type": context["media_type"],
                    "series_key": old.get("series_key"),
                    "season": old.get("season"),
                    "episode": old.get("episode"),
                    "role": old.get("role"),
                    "language": old.get("language"),
                    "variant": old.get("variant"),
                    "source_path": old.get("source_path"),
                    "target_path": old.get("target_path"),
                    "status": "done",
                    "note": "replace",
                    **recipe_fields,
                    "artifact_id": old.get("id"),
                    "created_at": now,
                })
                seq += 1
                removed += 1
            for entry in items:
                status = entry.get("status")
                source = sources.get(entry.get("source_id"))
                if source is None or status not in ("ok", "moved", "skipped"):
                    errors += 1
                    continue
                already_present = status == "skipped"
                identity = _artifact_identity(context, source)
                target_rel = entry["target"]
                final_abs = entry.get("target_path") or os.path.join(library_root, target_rel)
                try:
                    info = os.lstat(final_abs)
                    size = int(info.st_size)
                    ino = int(getattr(info, "st_ino", 0) or 0)
                    dev = int(getattr(info, "st_dev", 0) or 0)
                except OSError:
                    size = ino = dev = None
                artifact_id = None
                if series_key:
                    artifact_row = {
                        "series_key": series_key,
                        "season": identity["season"],
                        "episode": identity["episode"],
                        "role": identity["role"],
                        "language": identity["language"],
                        "variant": identity["variant"],
                        "status": "verified",
                        "source_path": source["path"],
                        "target_path": target_rel,
                        "source_label": identity["source_label"],
                        "size": size,
                        "ino": ino,
                        "dev": dev,
                        "recipe_id": recipe.get("id"),
                        "recipe_key": recipe.get("recipe_key"),
                        "recipe_version": recipe.get("version"),
                        "script_sha256": recipe.get("script_sha256"),
                        "run_id": run_id,
                        "updated_at": now,
                    }
                    repo.upsert_artifact(artifact_row)
                    stored = repo.get_artifact(
                        series_key, identity["season"], identity["episode"],
                        identity["role"], identity["language"], identity["variant"],
                    )
                    artifact_id = stored["id"] if stored else None
                events = []
                if already_present:
                    events.append(("skip", source["path"], target_rel))
                elif mode == "ingest":
                    staging_rel = "tmp/%s/%s" % (run_id, target_rel)
                    events.append(("hardlink", source["path"], staging_rel))
                    events.append(("move", staging_rel, target_rel))
                else:
                    events.append(("hardlink", source["path"], target_rel))
                for action, src_path, tgt_path in events:
                    media_type = {
                        "subtitle": "subtitle",
                        "danmaku": "danmaku",
                        "artwork": "artwork",
                    }.get(identity["role"], context["media_type"])
                    repo.insert_item({
                        "run_id": run_id,
                        "seq": seq,
                        "action": action,
                        "media_type": media_type,
                        "series_key": series_key,
                        "season": identity["season"],
                        "episode": identity["episode"],
                        "role": identity["role"],
                        "language": identity["language"],
                        "variant": identity["variant"],
                        "source_path": src_path,
                        "target_path": tgt_path,
                        "status": "done",
                        "note": entry.get("error") or None,
                        **recipe_fields,
                        "artifact_id": artifact_id,
                        "created_at": now,
                    })
                    seq += 1
                if already_present:
                    skipped += 1
                else:
                    added += 1
            conn.execute(
                models.scrape_runs.update()
                .where(models.scrape_runs.c.run_id == run_id)
                .values(
                    finished_at=now,
                    summary_added=models.scrape_runs.c.summary_added + added,
                    summary_skipped=models.scrape_runs.c.summary_skipped + skipped,
                    summary_errors=models.scrape_runs.c.summary_errors + errors,
                    summary_removed=models.scrape_runs.c.summary_removed + removed,
                )
            )
    finally:
        engine.dispose()


def cmd_verify(args):
    workspace = _resolve_workspace(args)
    conn = _require_db(workspace)
    plan_row = get_plan(conn, args.plan_id)
    manifest = verify_recorded_plan(conn, plan_row, workspace)
    payload = {
        "schema": VERIFY_SCHEMA,
        "action": "verify",
        "plan_id": plan_row["plan_id"],
        "manifest": manifest,
    }
    log_ok = True
    if (
        manifest.get("status") == "verified"
        and plan_row["context"].get("mode") == "in_place"
        and _logging_available(workspace)
    ):
        try:
            _record_plan(workspace, plan_row, plan_row["context"], manifest["items"])
            payload["log"] = {"status": "written"}
        except Exception as exc:  # logging must not hide a partial failure
            payload["log"] = {"status": "failed", "error": str(exc)}
            log_ok = False
    _print_json(payload)
    return 0 if manifest.get("status") == "verified" and log_ok else 1


def cmd_promote(args):
    workspace = _resolve_workspace(args)
    conn = _require_db(workspace)
    plan_row = get_plan(conn, args.plan_id)
    manifest = promote_recorded_plan(conn, plan_row, workspace)
    payload = {
        "schema": PROMOTE_SCHEMA,
        "action": "promote",
        "plan_id": plan_row["plan_id"],
        "manifest": manifest,
    }
    log_ok = True
    if (
        manifest.get("status") in ("promoted", "promote_partial")
        and plan_row["context"].get("mode") == "ingest"
        and _logging_available(workspace)
    ):
        try:
            _record_plan(workspace, plan_row, plan_row["context"], manifest["items"])
            payload["log"] = {"status": "written"}
        except Exception as exc:
            payload["log"] = {"status": "failed", "error": str(exc)}
            log_ok = False
    _print_json(payload)
    return 0 if manifest.get("status") == "promoted" and log_ok else 1


def cmd_reject(args):
    workspace = _resolve_workspace(args)
    conn = _require_db(workspace)
    plan_row = get_plan(conn, args.plan_id)
    result = reject_recorded_plan(conn, plan_row, args.reason)
    _print_json(
        {
            "schema": REJECT_SCHEMA,
            "action": "reject",
            "plan_id": result["plan_id"],
            "status": result["status"],
            "reason": result["reason"],
        }
    )
    return 0


def _plan_summary(row):
    return {
        "plan_id": row["plan_id"],
        "run_id": row["run_id"],
        "recipe_id": row["recipe_id"],
        "recipe_key": row["recipe_key"],
        "recipe_version": row["recipe_version"],
        "script_sha256": row["script_sha256"],
        "context_sha256": row["context_sha256"],
        "status": row["status"],
        "agent_review_note": row.get("agent_review_note"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def cmd_plans(args):
    workspace = _resolve_workspace(args)
    conn = connect(workspace, create=False)
    if args.plan_id:
        if conn is None:
            raise RecipeError("recipe registry does not exist")
        row = get_plan(conn, args.plan_id)
        _print_json(
            {"schema": PLAN_LIST_SCHEMA, "action": "plans", "plans": [row]}
        )
        return 0
    rows = (
        list_plans(
            conn,
            run_id=args.run_id,
            recipe_id=args.recipe_id,
            limit=args.limit,
        )
        if conn is not None
        else []
    )
    if not args.full:
        rows = [_plan_summary(row) for row in rows]
    _print_json(
        {
            "schema": PLAN_LIST_SCHEMA,
            "action": "plans",
            "count": len(rows),
            "plans": rows,
        }
    )
    return 0


PRUNE_SCHEMA = "media-scraping-prune/v1"


def _workspace_config(workspace, config_path=None):
    path = config_path or os.path.join(workspace, "config.json")
    if not os.path.isfile(path):
        raise RecipeError(
            "workspace config.json is required for prune: %s" % path
        )
    return _read_config(path)


def _safe_target(base, target):
    path = os.path.realpath(os.path.join(base, target))
    root = os.path.realpath(base)
    try:
        if os.path.commonpath([path, root]) != root:
            return None, "target escapes the media library: %s" % target
    except (OSError, ValueError):
        return None, "invalid target: %s" % target
    if os.path.isabs(target) or target.startswith("../") or "/../" in target:
        return None, "target must be a relative path inside the media library: %s" % target
    return path, ""


SERIES_SYNC_SCHEMA = "media-scraping-series-sync/v1"


def _scan_source_root(root):
    counts = {"files": 0, "video": 0, "subtitle": 0, "danmaku": 0, "artwork": 0}
    for _base, _dirs, names in os.walk(root):
        for name in names:
            extension = os.path.splitext(name)[1].lower()
            counts["files"] += 1
            if extension in VIDEO_EXTENSIONS:
                counts["video"] += 1
            elif extension in SUB_EXTENSIONS:
                counts["subtitle"] += 1
            elif extension in DANMAKU_EXTENSIONS:
                counts["danmaku"] += 1
            elif extension in ARTWORK_EXTENSIONS:
                counts["artwork"] += 1
    return counts


def cmd_sync(args):
    workspace = _resolve_workspace(args)
    config = _workspace_config(workspace)
    try:
        from database import connection
        from database.repository import Repository
    except ImportError as exc:
        raise RecipeError("sync requires the log database dependencies: %s" % exc)
    recipe_conn = connect(workspace, create=False)
    if recipe_conn is None:
        raise RecipeError(
            "recipe registry does not exist: %s"
            % os.path.join(workspace, "data", "recipes.db")
        )

    engine, _settings = connection.build_engine(config)
    if not args.dry_run:
        connection.create_schema(engine)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    report = {
        "schema": SERIES_SYNC_SCHEMA,
        "action": "sync",
        "dry_run": bool(args.dry_run),
        "checked_at": now,
        "series": [],
        "errors": [],
    }
    try:
        with engine.begin() as conn:
            repo = Repository(conn)
            rows = repo.list_series(
                series_key=args.series, airing_only=bool(args.airing_only)
            )
            if not rows:
                raise RecipeError("no tracked series matches the sync filter")
            for series in rows:
                entry = {
                    "series_key": series["series_key"],
                    "title": series["title"],
                    "source_root": series.get("source_root"),
                    "status": "ok",
                    "files": 0,
                    "video": 0,
                    "subtitle": 0,
                    "recipe": None,
                    "error": None,
                }
                report["series"].append(entry)
                root = series.get("source_root")
                if not root:
                    entry["status"] = "no_source_root"
                    entry["error"] = "source_root is not set"
                elif not os.path.isdir(root):
                    entry["status"] = "source_unreachable"
                    entry["error"] = "source_root is missing or not a directory: %s" % root
                else:
                    entry.update(_scan_source_root(root))
                recipe_id = series.get("active_recipe_id")
                if recipe_id:
                    try:
                        recipe = get_recipe(recipe_conn, int(recipe_id))
                        entry["recipe"] = {
                            "id": recipe["id"],
                            "recipe_key": recipe["recipe_key"],
                            "version": recipe["version"],
                            "status": recipe["status"],
                        }
                        if recipe["status"] == "disabled":
                            entry["status"] = "recipe_disabled"
                            entry["error"] = "active recipe is disabled: %s" % recipe["recipe_key"]
                        else:
                            _path, actual = script_hash_for(workspace, recipe)
                            if actual != recipe["script_sha256"]:
                                entry["status"] = "recipe_changed"
                                entry["error"] = "recipe script hash changed: %s" % recipe["recipe_key"]
                    except RecipeError as exc:
                        entry["status"] = "recipe_missing"
                        entry["error"] = str(exc)
                if entry["error"]:
                    report["errors"].append("%s: %s" % (series["series_key"], entry["error"]))
                elif not args.dry_run:
                    repo.touch_series(series["series_key"], now)
    finally:
        engine.dispose()
        recipe_conn.close()

    report["status"] = "ok" if not report["errors"] else "needs_review"
    _print_json(report)
    return 0 if report["status"] == "ok" else 1


REPLACE_SCHEMA = "media-scraping-replace/v1"


def _load_series_artifacts(workspace, series_key):
    config = _workspace_config(workspace)
    try:
        from database import connection
        from database.repository import Repository
    except ImportError as exc:
        raise RecipeError("replace requires the database dependencies: %s" % exc)
    engine, _settings = connection.build_engine(config)
    connection.create_schema(engine)
    try:
        with engine.connect() as conn:
            return Repository(conn).list_artifacts(series_key=series_key)
    finally:
        engine.dispose()


def _identity_key(identity):
    return (
        identity["season"],
        identity["episode"],
        identity["role"],
        identity["language"],
        identity["variant"],
    )


def cmd_replace(args):
    if not args.agent_reviewed:
        raise RecipeError("replace requires --agent-reviewed")
    note = (args.note or "").strip()
    if not note:
        raise RecipeError("replace requires a non-empty --note")
    workspace = _resolve_workspace(args)
    context = load_context(args.context, expected_workspace=workspace)
    if context["mode"] != "ingest":
        raise RecipeError("replace is only valid in ingest mode")
    series_key = context.get("series_key")
    if not series_key or series_key != args.series:
        raise RecipeError(
            "replace --series must match context.series_key (%s)" % series_key
        )
    if not _logging_available(workspace):
        raise RecipeError("replace requires a workspace config.json")
    config = _workspace_config(workspace)
    library = config.get("jellyfin_library")
    if not library or not os.path.isdir(
        os.path.realpath(os.path.abspath(os.path.expanduser(str(library))))
    ):
        raise RecipeError("config.jellyfin_library is required and must exist")
    library = os.path.realpath(os.path.abspath(os.path.expanduser(str(library))))

    conn = connect(workspace, create=True)
    recipe = get_recipe(conn, args.recipe_id)
    plan_row, _items, plan_errors = create_plan_for_context(
        conn, workspace, context, recipe, timeout=args.timeout
    )
    plan_id = plan_row["plan_id"]
    if plan_errors:
        _print_json({
            "schema": REPLACE_SCHEMA,
            "action": "replace",
            "status": "failed",
            "stage": "plan",
            "plan_id": plan_id,
            "errors": plan_errors,
        })
        return 1

    report = review_and_record(conn, get_plan(conn, plan_id), workspace)
    if report.get("status") != "passed":
        _print_json({
            "schema": REPLACE_SCHEMA,
            "action": "replace",
            "status": "failed",
            "stage": "review",
            "plan_id": plan_id,
            "review": report,
        })
        return 1

    apply_manifest = apply_plan(conn, get_plan(conn, plan_id), workspace, note)
    if apply_manifest.get("status") != "applied":
        _print_json({
            "schema": REPLACE_SCHEMA,
            "action": "replace",
            "status": "failed",
            "stage": "apply",
            "plan_id": plan_id,
            "manifest": apply_manifest,
        })
        return 1

    verify_manifest = verify_recorded_plan(conn, get_plan(conn, plan_id), workspace)
    if verify_manifest.get("status") != "verified":
        _print_json({
            "schema": REPLACE_SCHEMA,
            "action": "replace",
            "status": "failed",
            "stage": "verify",
            "plan_id": plan_id,
            "manifest": verify_manifest,
        })
        return 1

    old_artifacts = {
        _identity_key(artifact): artifact
        for artifact in _load_series_artifacts(workspace, series_key)
    }
    promote_manifest = promote_recorded_plan(conn, get_plan(conn, plan_id), workspace)
    if promote_manifest.get("status") not in ("promoted", "promote_partial"):
        _print_json({
            "schema": REPLACE_SCHEMA,
            "action": "replace",
            "status": "failed",
            "stage": "promote",
            "plan_id": plan_id,
            "manifest": promote_manifest,
        })
        return 1

    sources = {source["id"]: source for source in context["sources"]}
    unlinks = []
    cleanup_errors = []
    for item in promote_manifest.get("items", []):
        if item.get("status") not in ("moved", "skipped"):
            continue
        source = sources.get(item.get("source_id"))
        if source is None:
            continue
        old = old_artifacts.get(_identity_key(_artifact_identity(context, source)))
        if old is None or old.get("target_path") == item.get("target"):
            continue
        old_abs, path_error = _safe_target(library, old["target_path"])
        if path_error:
            cleanup_errors.append(path_error)
            continue
        if os.path.lexists(old_abs):
            try:
                os.unlink(old_abs)
            except OSError as exc:
                cleanup_errors.append("cannot unlink %s: %s" % (old_abs, exc))
                continue
        unlinks.append(old)

    log_error = None
    if _logging_available(workspace):
        try:
            _record_plan(
                workspace, get_plan(conn, plan_id), context,
                promote_manifest["items"], unlinks=unlinks,
            )
        except Exception as exc:
            log_error = str(exc)

    payload = {
        "schema": REPLACE_SCHEMA,
        "action": "replace",
        "status": "replaced" if not cleanup_errors and not log_error else "needs_review",
        "plan_id": plan_id,
        "series_key": series_key,
        "release_group": context.get("release_group"),
        "removed": len(unlinks),
        "promote": promote_manifest,
        "cleanup_errors": cleanup_errors,
        "log_error": log_error,
    }
    _print_json(payload)
    return 0 if payload["status"] == "replaced" else 1


def cmd_prune(args):
    if args.series is None and not args.all_airing:
        raise RecipeError("prune requires --series or --all-airing")
    if args.threshold < 0 or args.threshold > 1:
        raise RecipeError("--threshold must be between 0 and 1")
    if args.min_missing < 1:
        raise RecipeError("--min-missing must be >= 1")
    workspace = _resolve_workspace(args)
    config = _workspace_config(workspace, args.config)
    library = config.get("jellyfin_library")
    if not library:
        raise RecipeError("config.jellyfin_library is required for prune")
    library = os.path.realpath(os.path.abspath(os.path.expanduser(str(library))))
    if not os.path.isdir(library):
        raise RecipeError("media library does not exist: %s" % library)

    try:
        from database import connection, models
        from database.repository import Repository
    except ImportError as exc:
        raise RecipeError(
            "prune requires the log database dependencies: %s" % exc
        )

    engine, _settings = connection.build_engine(config)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    run_id = args.run_id or time.strftime("%Y%m%d-%H%M%S")
    report = {
        "schema": PRUNE_SCHEMA,
        "action": "prune",
        "dry_run": bool(args.dry_run),
        "run_id": run_id,
        "library": library,
        "threshold": args.threshold,
        "series": [],
        "errors": [],
    }
    removed_total = 0
    try:
        if not args.dry_run:
            connection.create_schema(engine)
        with engine.begin() as conn:
            repo = Repository(conn)
            series_rows = repo.list_series(
                series_key=args.series, airing_only=bool(args.all_airing)
            )
            if not series_rows:
                raise RecipeError("no tracked series matches the prune filter")
            if not args.dry_run:
                repo.insert_run({
                    "run_id": run_id,
                    "started_at": now,
                    "finished_at": now,
                    "workspace": workspace,
                    "mode": "prune",
                    "library_path": library,
                    "summary_added": 0,
                    "summary_skipped": 0,
                    "summary_needs_review": 0,
                    "summary_errors": 0,
                    "summary_removed": 0,
                })
            seq = 1
            for series in series_rows:
                entry = {
                    "series_key": series["series_key"],
                    "scanned": 0,
                    "missing": 0,
                    "removed": 0,
                    "skipped": 0,
                    "status": "ok",
                    "error": None,
                }
                report["series"].append(entry)
                source_root = series.get("source_root")
                if not source_root or not os.path.isdir(source_root):
                    entry["status"] = "error"
                    entry["error"] = "source_root is missing or not a directory: %s" % source_root
                    report["errors"].append(entry["error"])
                    continue
                artifacts = repo.list_artifacts(series_key=series["series_key"])
                entry["scanned"] = len(artifacts)
                if not artifacts:
                    continue
                missing = [
                    artifact for artifact in artifacts
                    if artifact.get("source_path")
                    and not os.path.lexists(artifact["source_path"])
                ]
                entry["missing"] = len(missing)
                ratio = float(len(missing)) / float(len(artifacts))
                if (
                    missing
                    and len(missing) >= args.min_missing
                    and ratio > args.threshold
                    and not args.force
                ):
                    entry["status"] = "needs_review"
                    entry["error"] = (
                        "source missing %d artifacts (%.0f%%) reaches the guard "
                        "(%d artifacts, %.0f%%); rerun with --force after checking "
                        "the mount"
                        % (
                            len(missing),
                            ratio * 100,
                            args.min_missing,
                            args.threshold * 100,
                        )
                    )
                    report["errors"].append(entry["error"])
                    continue
                for artifact in missing:
                    target_rel = artifact.get("target_path")
                    if not target_rel:
                        entry["skipped"] += 1
                        continue
                    target_abs, error = _safe_target(library, target_rel)
                    if error:
                        entry["status"] = "error"
                        entry["error"] = error
                        report["errors"].append(error)
                        continue
                    if args.dry_run:
                        entry["removed"] += 1
                        removed_total += 1
                        continue
                    if os.path.lexists(target_abs):
                        info = os.lstat(target_abs)
                        if os.path.isdir(target_abs) and not os.path.islink(target_abs):
                            entry["status"] = "error"
                            entry["error"] = "target is a directory: %s" % target_abs
                            report["errors"].append(entry["error"])
                            continue
                        os.unlink(target_abs)
                    repo.delete_artifact(int(artifact["id"]))
                    repo.insert_item({
                        "run_id": run_id,
                        "seq": seq,
                        "action": "unlink",
                        "media_type": series["media_type"],
                        "series_key": series["series_key"],
                        "season": artifact["season"],
                        "episode": artifact["episode"],
                        "role": artifact["role"],
                        "language": artifact["language"],
                        "variant": artifact["variant"],
                        "source_path": artifact["source_path"],
                        "target_path": target_rel,
                        "status": "done",
                        "note": "source missing",
                        "plan_id": None,
                        "recipe_id": artifact.get("recipe_id"),
                        "recipe_key": artifact.get("recipe_key"),
                        "recipe_version": artifact.get("recipe_version"),
                        "script_sha256": artifact.get("script_sha256"),
                        "artifact_id": artifact["id"],
                        "created_at": now,
                    })
                    seq += 1
                    entry["removed"] += 1
                    removed_total += 1
            if not args.dry_run:
                conn.exec_driver_sql(
                    "UPDATE scrape_runs SET summary_removed = ? WHERE run_id = ?",
                    (removed_total, run_id),
                )
    finally:
        engine.dispose()

    report["removed_total"] = removed_total
    report["status"] = "ok" if not report["errors"] else "needs_review"
    _print_json(report)
    if args.dry_run:
        return 0 if not report["errors"] else 1
    return 0 if report["status"] == "ok" else 1


def _add_common(parser):
    parser.add_argument("--config", help="config.json to read workspace from")
    parser.add_argument("--workspace", help="workspace absolute path")


def build_parser():
    parser = argparse.ArgumentParser(
        description="Local recipe registry and review for media-scraping"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    register = sub.add_parser("register", help="register or update a recipe")
    _add_common(register)
    register.add_argument("--script", required=True, help="recipe .py under <workspace>/recipes")
    register.add_argument("--recipe-key", required=True)
    register.add_argument("--release-group", default="")
    register.add_argument("--media-type", required=True, choices=sorted(MEDIA_TYPES))
    register.add_argument("--layout-key", required=True)
    register.add_argument("--match-pattern", action="append", required=True)
    register.add_argument("--series-key")
    register.add_argument("--api-version", type=int, default=1)
    register.add_argument("--priority", type=int, default=0)
    register.add_argument("--note", default="")
    register.add_argument("--update", action="store_true")
    register.set_defaults(func=cmd_register)

    list_parser = sub.add_parser("list", help="list recipes")
    _add_common(list_parser)
    list_parser.add_argument("--status", choices=sorted(RECIPE_STATUSES))
    list_parser.add_argument("--media-type", choices=sorted(MEDIA_TYPES))
    list_parser.add_argument("--release-group")
    list_parser.set_defaults(func=cmd_list)

    show = sub.add_parser("show", help="show one recipe")
    _add_common(show)
    show.add_argument("--recipe", required=True)
    show.set_defaults(func=cmd_show)

    set_status = sub.add_parser("set-status", help="set recipe status")
    _add_common(set_status)
    set_status.add_argument("--recipe", required=True)
    set_status.add_argument("--status", required=True, choices=sorted(RECIPE_STATUSES))
    set_status.set_defaults(func=cmd_set_status)

    find = sub.add_parser("find", help="find matching recipes for a context")
    _add_common(find)
    find.add_argument("--context", required=True)
    find.set_defaults(func=cmd_find)

    plan = sub.add_parser("plan", help="run a recipe and save its plan")
    _add_common(plan)
    plan.add_argument("--context", required=True)
    plan.add_argument("--recipe-id", required=True)
    plan.add_argument("--timeout", type=int, default=10)
    plan.set_defaults(func=cmd_plan)

    review = sub.add_parser("review", help="run deterministic plan review")
    _add_common(review)
    review.add_argument("--plan-id", required=True)
    review.set_defaults(func=cmd_review)

    apply_parser = sub.add_parser("apply", help="create reviewed hard links")
    _add_common(apply_parser)
    apply_parser.add_argument("--plan-id", required=True)
    apply_parser.add_argument("--agent-reviewed", action="store_true")
    apply_parser.add_argument("--note", required=True)
    apply_parser.set_defaults(func=cmd_apply)

    verify = sub.add_parser("verify", help="verify links after apply")
    _add_common(verify)
    verify.add_argument("--plan-id", required=True)
    verify.set_defaults(func=cmd_verify)

    promote = sub.add_parser("promote", help="move verified staging links to the library")
    _add_common(promote)
    promote.add_argument("--plan-id", required=True)
    promote.set_defaults(func=cmd_promote)

    reject = sub.add_parser("reject", help="reject a plan without touching files")
    _add_common(reject)
    reject.add_argument("--plan-id", required=True)
    reject.add_argument("--reason", required=True)
    reject.set_defaults(func=cmd_reject)

    sync = sub.add_parser(
        "sync", help="refresh tracked series state from source_root and recipe"
    )
    _add_common(sync)
    sync.add_argument("--series", help="exact series_key (default: all)")
    sync.add_argument(
        "--airing-only", action="store_true", help="only airing_status=airing"
    )
    sync.add_argument("--dry-run", action="store_true", help="report without updating")
    sync.set_defaults(func=cmd_sync)

    replace = sub.add_parser(
        "replace", help="replace a series' library links with a new source set"
    )
    _add_common(replace)
    replace.add_argument("--context", required=True, help="new source context JSON")
    replace.add_argument("--recipe-id", required=True)
    replace.add_argument("--series", required=True, help="exact series_key")
    replace.add_argument("--agent-reviewed", action="store_true")
    replace.add_argument("--note", required=True)
    replace.add_argument("--timeout", type=int, default=10)
    replace.set_defaults(func=cmd_replace)

    prune = sub.add_parser(
        "prune", help="remove library links whose source file disappeared"
    )
    _add_common(prune)
    prune_filter = prune.add_mutually_exclusive_group(required=True)
    prune_filter.add_argument("--series", help="exact series_key")
    prune_filter.add_argument(
        "--all-airing", action="store_true", help="all series with airing_status=airing"
    )
    prune.add_argument(
        "--threshold",
        type=float,
        default=0.2,
        help="max missing-source ratio before stopping (default 0.2)",
    )
    prune.add_argument(
        "--min-missing",
        type=int,
        default=3,
        help="only apply --threshold when at least N artifacts are missing (default 3)",
    )
    prune.add_argument("--dry-run", action="store_true", help="report without changes")
    prune.add_argument(
        "--force", action="store_true", help="ignore the missing-source threshold"
    )
    prune.add_argument("--run-id", help="run id for the log (default: now)")
    prune.set_defaults(func=cmd_prune)

    plans = sub.add_parser("plans", help="list plan history")
    _add_common(plans)
    plans.add_argument("--plan-id")
    plans.add_argument("--run-id")
    plans.add_argument("--recipe-id", type=int)
    plans.add_argument("--limit", type=int, default=100)
    plans.add_argument("--full", action="store_true")
    plans.set_defaults(func=cmd_plans)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except RecipeError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
