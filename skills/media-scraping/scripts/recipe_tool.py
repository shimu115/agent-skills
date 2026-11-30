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
import sys

sys.dont_write_bytecode = True

from recipe import (
    APPLY_SCHEMA,
    FIND_SCHEMA,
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


def cmd_verify(args):
    workspace = _resolve_workspace(args)
    conn = _require_db(workspace)
    plan_row = get_plan(conn, args.plan_id)
    manifest = verify_recorded_plan(conn, plan_row, workspace)
    _print_json(
        {
            "schema": VERIFY_SCHEMA,
            "action": "verify",
            "plan_id": plan_row["plan_id"],
            "manifest": manifest,
        }
    )
    return 0 if manifest.get("status") == "verified" else 1


def cmd_promote(args):
    workspace = _resolve_workspace(args)
    conn = _require_db(workspace)
    plan_row = get_plan(conn, args.plan_id)
    manifest = promote_recorded_plan(conn, plan_row, workspace)
    _print_json(
        {
            "schema": PROMOTE_SCHEMA,
            "action": "promote",
            "plan_id": plan_row["plan_id"],
            "manifest": manifest,
        }
    )
    return 0 if manifest.get("status") == "promoted" else 1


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
