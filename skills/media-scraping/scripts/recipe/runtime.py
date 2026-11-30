"""Controlled execution: recipe subprocess, apply, verify, and promote."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

from . import (
    APPLY_SCHEMA,
    PROMOTE_SCHEMA,
    REVIEW_SCHEMA,
    VERIFY_SCHEMA,
    RecipeError,
    normalize_group_key,
)
from .context import (
    context_hash,
    ensure_same_device,
    snapshot_matches,
    target_root_for,
    validate_context,
)
from .registry import (
    create_plan,
    get_recipe,
    patterns_match,
    script_hash_for,
    update_plan,
    update_recipe_failure,
    update_recipe_success,
)
from .review import review_plan, safe_target, validate_plan_structure, validate_recipe_ast


def _child_env() -> Dict[str, str]:
    env: Dict[str, str] = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    for key in (
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "PATH",
        "PATHEXT",
        "COMSPEC",
    ):
        value = os.environ.get(key)
        if value:
            env[key] = value
    return env


def _run_recipe(
    workspace: str,
    context: Dict[str, Any],
    recipe: Dict[str, Any],
    timeout: int,
) -> Dict[str, Any]:
    script_path, current_hash = script_hash_for(workspace, recipe)
    try:
        with open(script_path, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        raise RecipeError("cannot read recipe script: %s" % exc)
    if len(raw) > 256 * 1024:
        raise RecipeError("recipe script is larger than 256 KiB")
    actual_hash = hashlib.sha256(raw).hexdigest()
    if actual_hash != recipe.get("script_sha256") or current_hash != actual_hash:
        raise RecipeError(
            "recipe script hash does not match the registry; re-register the recipe"
        )
    runner = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runner.py")
    with tempfile.TemporaryDirectory(prefix="media-scraping-recipe-") as temp_dir:
        recipe_copy = os.path.join(temp_dir, "recipe.py")
        context_copy = os.path.join(temp_dir, "context.json")
        with open(recipe_copy, "wb") as handle:
            handle.write(raw)
        with open(context_copy, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(context, handle, ensure_ascii=False, sort_keys=True)
        validate_recipe_ast(recipe_copy)
        command = [sys.executable, "-I", "-B", runner, recipe_copy, context_copy]
        kwargs: Dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000
        try:
            completed = subprocess.run(
                command,
                cwd=temp_dir,
                env=_child_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
                **kwargs
            )
        except subprocess.TimeoutExpired:
            raise RecipeError("recipe timed out after %s seconds" % timeout)
        except OSError as exc:
            raise RecipeError("cannot start recipe process: %s" % exc)
    stdout = completed.stdout.decode("utf-8", "replace")
    stderr = completed.stderr.decode("utf-8", "replace")
    payload: Optional[Dict[str, Any]] = None
    for line in reversed([line for line in stdout.splitlines() if line.strip()]):
        try:
            candidate = json.loads(line)
        except ValueError:
            continue
        if isinstance(candidate, dict):
            payload = candidate
            break
    if payload is None:
        detail = (stderr or stdout).strip()
        if len(detail) > 4000:
            detail = detail[-4000:]
        raise RecipeError(
            "recipe process failed (exit %s): %s"
            % (completed.returncode, detail or "no output")
        )
    if not payload.get("ok"):
        raise RecipeError(str(payload.get("error") or "recipe process failed"))
    if payload.get("api_version") != 1:
        raise RecipeError("recipe process returned an unsupported API version")
    plan = payload.get("plan")
    if not isinstance(plan, dict):
        raise RecipeError("recipe process did not return a plan object")
    return plan


def verify_recipe_applicable(
    context: Dict[str, Any], recipe: Dict[str, Any]
) -> None:
    if recipe.get("status") == "disabled":
        raise RecipeError("recipe is disabled: %s" % recipe.get("recipe_key"))
    if recipe.get("media_type") != context.get("media_type"):
        raise RecipeError("recipe media type does not match the context")
    if normalize_group_key(recipe.get("release_group", "")) != normalize_group_key(
        context.get("release_group", "")
    ):
        raise RecipeError("recipe release group does not match the context")
    recipe_series = recipe.get("series_key")
    context_series = context.get("series_key")
    if recipe_series:
        if not context_series or str(recipe_series).casefold() != str(context_series).casefold():
            raise RecipeError("recipe series_key does not match the context")
    names = [source["name"] for source in context["sources"]]
    ok, message = patterns_match(recipe, names)
    if not ok:
        raise RecipeError("recipe layout does not match the sources: %s" % message)


def _failed_report(plan_id: str, message: str, recipe_fault: bool = False) -> Dict[str, Any]:
    return {
        "schema": REVIEW_SCHEMA,
        "plan_id": plan_id,
        "status": "failed",
        "checks": [{"name": "runtime", "status": "fail", "message": message}],
        "errors": [message],
        "warnings": [],
        "agent_review_required": True,
        "expected_targets": {},
        "recipe_fault": recipe_fault,
    }


def create_plan_for_context(
    conn,
    workspace: str,
    context: Dict[str, Any],
    recipe: Dict[str, Any],
    timeout: int = 10,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[str]]:
    verify_recipe_applicable(context, recipe)
    context_sha = context_hash(context)
    try:
        plan = _run_recipe(workspace, context, recipe, timeout)
    except RecipeError as exc:
        plan_row = create_plan(
            conn,
            context=context,
            recipe=recipe,
            plan={"items": [], "error": str(exc)},
            context_sha256=context_sha,
        )
        report = _failed_report(plan_row["plan_id"], str(exc), recipe_fault=True)
        update_plan(
            conn,
            plan_row["plan_id"],
            status="review_failed",
            review_json=report,
        )
        update_recipe_failure(conn, recipe["id"], disable=True)
        return plan_row, [], [str(exc)]
    plan_row = create_plan(
        conn,
        context=context,
        recipe=recipe,
        plan=plan,
        context_sha256=context_sha,
    )
    items, errors = validate_plan_structure(context, plan)
    if errors:
        report = _failed_report(
            plan_row["plan_id"], "; ".join(errors), recipe_fault=True
        )
        update_plan(
            conn,
            plan_row["plan_id"],
            status="review_failed",
            review_json=report,
        )
        update_recipe_failure(conn, recipe["id"], disable=True)
    return plan_row, items, errors


def review_and_record(conn, plan_row: Dict[str, Any], workspace: str) -> Dict[str, Any]:
    plan_id = plan_row["plan_id"]
    if plan_row.get("status") != "planned":
        raise RecipeError(
            "plan %s is %s; review requires status planned"
            % (plan_id, plan_row.get("status"))
        )
    recipe = get_recipe(conn, int(plan_row["recipe_id"]))
    try:
        context = validate_context(
            plan_row["context"], workspace, verify_snapshot=True
        )
        report = review_plan(
            context,
            plan_row["plan"],
            plan_id=plan_id,
            plan_row=plan_row,
            recipe=recipe,
            workspace=workspace,
        )
    except RecipeError as exc:
        report = _failed_report(plan_id, str(exc), recipe_fault=False)
    passed = report.get("status") == "passed"
    update_plan(
        conn,
        plan_id,
        status="review_passed" if passed else "review_failed",
        review_json=report,
    )
    if not passed:
        update_recipe_failure(
            conn, int(recipe["id"]), disable=bool(report.get("recipe_fault", True))
        )
    return report


def _source_by_id(context: Dict[str, Any], source_id: str) -> Dict[str, Any]:
    for source in context["sources"]:
        if source["id"] == source_id:
            return source
    raise RecipeError("unknown source id: %s" % source_id)


def _source_ok(source: Dict[str, Any]) -> Tuple[bool, str]:
    if os.path.islink(source["path"]):
        return False, "source is a symlink: %s" % source["path"]
    if not os.path.isfile(source["path"]):
        return False, "source is missing: %s" % source["path"]
    return snapshot_matches(source["path"], source)


def _same_file(first: str, second: str) -> bool:
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def _prepare_apply(
    conn, plan_row: Dict[str, Any], workspace: str, agent_note: str
) -> Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    if plan_row.get("status") != "review_passed":
        raise RecipeError(
            "plan %s is %s; apply requires status review_passed"
            % (plan_row["plan_id"], plan_row.get("status"))
        )
    note = (agent_note or "").strip()
    if not note:
        raise RecipeError("--note is required after the Agent review")
    if len(note) > 2000:
        raise RecipeError("--note is too long (max 2000 characters)")
    recipe = get_recipe(conn, int(plan_row["recipe_id"]))
    try:
        context = validate_context(
            plan_row["context"], workspace, verify_snapshot=True
        )
    except RecipeError as exc:
        report = _failed_report(plan_row["plan_id"], str(exc), recipe_fault=False)
        update_plan(
            conn,
            plan_row["plan_id"],
            status="review_failed",
            review_json=report,
        )
        raise RecipeError(
            "plan cannot be applied because the context is no longer valid: %s" % exc
        )
    report = review_plan(
        context,
        plan_row["plan"],
        plan_id=plan_row["plan_id"],
        plan_row=plan_row,
        recipe=recipe,
        workspace=workspace,
    )
    if report.get("status") != "passed":
        update_plan(
            conn,
            plan_row["plan_id"],
            status="review_failed",
            review_json=report,
        )
        update_recipe_failure(
            conn, int(recipe["id"]), disable=bool(report.get("recipe_fault", True))
        )
        raise RecipeError("plan no longer passes review; create a new plan")
    items, errors = validate_plan_structure(context, plan_row["plan"])
    if errors:
        raise RecipeError("plan structure is invalid: %s" % "; ".join(errors))
    return recipe, context, items


def apply_plan(
    conn,
    plan_row: Dict[str, Any],
    workspace: str,
    agent_note: str,
) -> Dict[str, Any]:
    recipe, context, items = _prepare_apply(conn, plan_row, workspace, agent_note)
    plan_id = plan_row["plan_id"]
    mode = context["mode"]
    if mode == "ingest":
        base = target_root_for(context)
        if os.path.exists(base):
            if not os.path.isdir(base):
                raise RecipeError("staging path is not a directory: %s" % base)
            if os.listdir(base):
                raise RecipeError(
                    "staging directory is not empty; refusing to reuse it: %s" % base
                )
        else:
            os.makedirs(base)
        ensure_same_device(
            [source["path"] for source in context["sources"]],
            base,
            "staging directory",
        )
        ensure_same_device(
            [context["library_root"]],
            base,
            "media library",
        )
    else:
        base = context["workspace"]
        ensure_same_device(
            [source["path"] for source in context["sources"]],
            base,
            "workspace",
        )
    manifest: Dict[str, Any] = {
        "schema": APPLY_SCHEMA,
        "plan_id": plan_id,
        "mode": mode,
        "base": base,
        "items": [],
        "errors": [],
        "status": "applied",
    }
    for item in items:
        source = _source_by_id(context, item["source_id"])
        target_rel = item["target"]
        entry: Dict[str, Any] = {
            "source_id": source["id"],
            "source": source["path"],
            "target": target_rel,
            "status": "linked",
        }
        target_abs, path_error = safe_target(base, target_rel)
        if path_error:
            entry.update({"status": "error", "error": path_error})
            manifest["errors"].append(path_error)
            manifest["items"].append(entry)
            continue
        entry["target_path"] = target_abs
        source_ok, source_message = _source_ok(source)
        if not source_ok:
            entry.update({"status": "error", "error": source_message})
            manifest["errors"].append("%s: %s" % (source["id"], source_message))
            manifest["items"].append(entry)
            continue
        if os.path.lexists(target_abs):
            if _same_file(source["path"], target_abs):
                entry["status"] = "skipped"
                manifest["items"].append(entry)
                continue
            message = "target already exists with different content: %s" % target_abs
            entry.update({"status": "error", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        try:
            os.makedirs(os.path.dirname(target_abs), exist_ok=True)
            target_abs, path_error = safe_target(base, target_rel)
            if path_error:
                raise RecipeError(path_error)
            os.link(source["path"], target_abs)
        except OSError as exc:
            if exc.errno == errno.EXDEV:
                message = (
                    "cross-filesystem hard link is not possible: %s -> %s; "
                    "copy/move fallback is forbidden"
                    % (source["path"], target_abs)
                )
            elif exc.errno == errno.EEXIST:
                message = "target already exists: %s" % target_abs
            else:
                message = "hard link failed for %s: %s" % (target_abs, exc)
            entry.update({"status": "error", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        except RecipeError as exc:
            entry.update({"status": "error", "error": str(exc)})
            manifest["errors"].append(str(exc))
            manifest["items"].append(entry)
            continue
        if not _same_file(source["path"], target_abs):
            message = "hard link verification failed: %s" % target_abs
            entry.update({"status": "error", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        source_ok, source_message = _source_ok(source)
        if not source_ok:
            message = "source changed after linking: %s" % source_message
            entry.update({"status": "error", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        try:
            info = os.stat(target_abs)
            entry["size"] = int(info.st_size)
            entry["inode"] = int(getattr(info, "st_ino", 0) or 0)
        except OSError:
            pass
        manifest["items"].append(entry)
    if manifest["errors"]:
        manifest["status"] = "failed"
    update_plan(
        conn,
        plan_id,
        status="applied" if manifest["status"] == "applied" else "apply_failed",
        apply_manifest_json=manifest,
        agent_review_note=agent_note.strip(),
    )
    if manifest["status"] != "applied":
        update_recipe_failure(conn, int(recipe["id"]), disable=False)
    return manifest


def verify_recorded_plan(
    conn, plan_row: Dict[str, Any], workspace: str
) -> Dict[str, Any]:
    plan_id = plan_row["plan_id"]
    if plan_row.get("status") != "applied":
        raise RecipeError(
            "plan %s is %s; verify requires status applied"
            % (plan_id, plan_row.get("status"))
        )
    recipe = get_recipe(conn, int(plan_row["recipe_id"]))
    context = validate_context(plan_row["context"], workspace, verify_snapshot=True)
    items, errors = validate_plan_structure(context, plan_row["plan"])
    if errors:
        raise RecipeError("plan structure is invalid: %s" % "; ".join(errors))
    base = target_root_for(context) if context["mode"] == "ingest" else context["workspace"]
    manifest: Dict[str, Any] = {
        "schema": VERIFY_SCHEMA,
        "plan_id": plan_id,
        "mode": context["mode"],
        "base": base,
        "items": [],
        "errors": [],
        "status": "verified",
    }
    for item in items:
        source = _source_by_id(context, item["source_id"])
        target_rel = item["target"]
        target_abs, path_error = safe_target(base, target_rel)
        entry: Dict[str, Any] = {
            "source_id": source["id"],
            "source": source["path"],
            "target": target_rel,
            "status": "ok",
        }
        if path_error:
            entry.update({"status": "error", "error": path_error})
            manifest["errors"].append(path_error)
            manifest["items"].append(entry)
            continue
        entry["target_path"] = target_abs
        source_checked, source_message = _source_ok(source)
        if not source_checked:
            entry.update({"status": "error", "error": source_message})
            manifest["errors"].append(source_message)
            manifest["items"].append(entry)
            continue
        if not os.path.exists(target_abs):
            message = "target is missing: %s" % target_abs
            entry.update({"status": "error", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        if not _same_file(source["path"], target_abs):
            message = "target is not the same inode as the source: %s" % target_abs
            entry.update({"status": "error", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        try:
            entry["size"] = int(os.stat(target_abs).st_size)
        except OSError:
            pass
        manifest["items"].append(entry)
    if manifest["errors"]:
        manifest["status"] = "failed"
    update_plan(
        conn,
        plan_id,
        status="verified" if manifest["status"] == "verified" else "verify_failed",
        verify_manifest_json=manifest,
    )
    if manifest["status"] == "verified":
        update_recipe_success(conn, int(recipe["id"]))
    else:
        update_recipe_failure(conn, int(recipe["id"]), disable=False)
    return manifest


def _prune_empty_dirs(start: str, stop: str) -> None:
    current = os.path.abspath(start)
    stop = os.path.abspath(stop)
    while current != stop and current.startswith(stop + os.sep):
        try:
            os.rmdir(current)
        except OSError:
            return
        current = os.path.dirname(current)


def promote_recorded_plan(
    conn, plan_row: Dict[str, Any], workspace: str
) -> Dict[str, Any]:
    plan_id = plan_row["plan_id"]
    if plan_row.get("status") != "verified":
        raise RecipeError(
            "plan %s is %s; promote requires status verified"
            % (plan_id, plan_row.get("status"))
        )
    recipe = get_recipe(conn, int(plan_row["recipe_id"]))
    context = validate_context(plan_row["context"], workspace, verify_snapshot=True)
    if context["mode"] != "ingest":
        raise RecipeError("promote is only valid in ingest mode")
    library_root = context["library_root"]
    staging = target_root_for(context)
    ensure_same_device([staging], library_root, "media library")
    items, errors = validate_plan_structure(context, plan_row["plan"])
    if errors:
        raise RecipeError("plan structure is invalid: %s" % "; ".join(errors))
    manifest: Dict[str, Any] = {
        "schema": PROMOTE_SCHEMA,
        "plan_id": plan_id,
        "staging": staging,
        "library": library_root,
        "items": [],
        "errors": [],
        "status": "promoted",
        "moved": 0,
        "skipped": 0,
    }
    for item in items:
        source = _source_by_id(context, item["source_id"])
        target_rel = item["target"]
        src, src_error = safe_target(staging, target_rel)
        dst, dst_error = safe_target(library_root, target_rel)
        entry: Dict[str, Any] = {
            "source_id": source["id"],
            "target": target_rel,
            "status": "moved",
        }
        if src_error or dst_error:
            message = src_error or dst_error
            entry.update({"status": "error", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        entry["staging_path"] = src
        entry["target_path"] = dst
        if not os.path.exists(src):
            message = "staging file is missing: %s" % src
            entry.update({"status": "error", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        source_checked, source_message = _source_ok(source)
        if not source_checked:
            entry.update({"status": "error", "error": source_message})
            manifest["errors"].append(source_message)
            manifest["items"].append(entry)
            continue
        if not _same_file(source["path"], src):
            message = "staging file is not linked to the source: %s" % src
            entry.update({"status": "error", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        if os.path.lexists(dst):
            if _same_file(src, dst):
                entry["status"] = "skipped"
                manifest["skipped"] += 1
                manifest["items"].append(entry)
                continue
            message = "target already exists with different content: %s" % dst
            entry.update({"status": "conflict", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            dst, dst_error = safe_target(library_root, target_rel)
            if dst_error:
                raise RecipeError(dst_error)
            os.link(src, dst)
        except OSError as exc:
            if exc.errno == errno.EXDEV:
                message = (
                    "cross-filesystem move is not possible: %s -> %s; "
                    "copy fallback is forbidden"
                    % (src, dst)
                )
            elif exc.errno == errno.EEXIST:
                message = "target already exists: %s" % dst
            else:
                message = "cannot create library link %s: %s" % (dst, exc)
            entry.update({"status": "error", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        except RecipeError as exc:
            entry.update({"status": "error", "error": str(exc)})
            manifest["errors"].append(str(exc))
            manifest["items"].append(entry)
            continue
        if not _same_file(src, dst):
            message = "library link verification failed: %s" % dst
            entry.update({"status": "error", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        try:
            os.unlink(src)
            manifest["moved"] += 1
            _prune_empty_dirs(os.path.dirname(src), staging)
        except OSError as exc:
            message = "moved to library but could not remove staging link: %s" % exc
            entry.update({"status": "partial", "error": message})
            manifest["errors"].append(message)
            manifest["items"].append(entry)
            continue
        manifest["items"].append(entry)
    if manifest["errors"]:
        conflicts = any(item["status"] == "conflict" for item in manifest["items"])
        if manifest["moved"] or manifest["skipped"] or conflicts:
            manifest["status"] = "partial"
        else:
            manifest["status"] = "failed"
    status = {
        "promoted": "promoted",
        "partial": "promote_partial",
        "failed": "promote_failed",
    }[manifest["status"]]
    update_plan(
        conn,
        plan_id,
        status=status,
        promote_manifest_json=manifest,
    )
    return manifest


def reject_recorded_plan(
    conn, plan_row: Dict[str, Any], reason: str
) -> Dict[str, Any]:
    reason = (reason or "").strip()
    if not reason:
        raise RecipeError("--reason is required")
    if len(reason) > 2000:
        raise RecipeError("--reason is too long (max 2000 characters)")
    if plan_row.get("status") not in ("planned", "review_failed", "review_passed"):
        raise RecipeError(
            "plan %s is %s; reject is only allowed before apply"
            % (plan_row["plan_id"], plan_row.get("status"))
        )
    row = update_plan(
        conn,
        plan_row["plan_id"],
        status="rejected",
        agent_review_note=reason,
    )
    return {
        "schema": "media-scraping-recipe-reject/v1",
        "plan_id": row["plan_id"],
        "status": row["status"],
        "reason": reason,
    }
