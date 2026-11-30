"""Recipe source validation and deterministic plan review."""

from __future__ import annotations

import ast
import os
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

from . import (
    ARTWORK_EXTENSIONS,
    CATEGORIES,
    DANMAKU_EXTENSIONS,
    EPISODIC_MEDIA_TYPES,
    PLAN_SCHEMA,
    REVIEW_SCHEMA,
    SUB_EXTENSIONS,
    VIDEO_EXTENSIONS,
    RecipeError,
)
from .context import context_hash, snapshot_matches, target_root_for
from .registry import script_hash_for

MAX_PLAN_ITEMS = 2000
MAX_REPORT_ERRORS = 200

# Modules that are safe for a pure naming recipe.  This list is intentionally
# short: recipes only transform strings from the context.
ALLOWED_IMPORTS = {
    "__future__",
    "re",
    "math",
    "unicodedata",
    "json",
    "string",
    "itertools",
    "functools",
    "collections",
    "typing",
    "datetime",
    "decimal",
    "fractions",
    "textwrap",
    "html",
}

FORBIDDEN_NAMES = {
    "__builtins__",
    "__loader__",
    "__spec__",
    "__file__",
    "open",
    "eval",
    "exec",
    "compile",
    "__import__",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "input",
    "breakpoint",
    "help",
    "exit",
    "quit",
    "memoryview",
    "object",
    "type",
    "super",
}

FORBIDDEN_ATTRS = {
    "system",
    "popen",
    "spawn",
    "spawnl",
    "spawnle",
    "spawnlp",
    "spawnlpe",
    "spawnv",
    "spawnve",
    "spawnvp",
    "spawnvpe",
    "fork",
    "execv",
    "execve",
    "execvp",
    "execvpe",
    "open",
    "fdopen",
    "write",
    "writelines",
    "truncate",
    "unlink",
    "remove",
    "rename",
    "rmdir",
    "removedirs",
    "mkdir",
    "makedirs",
    "link",
    "symlink",
    "chmod",
    "chown",
    "utime",
    "stat",
    "lstat",
    "listdir",
    "scandir",
    "walk",
    "glob",
    "iglob",
    "read_text",
    "write_text",
    "read_bytes",
    "write_bytes",
}


def normalize_title_for_filename(value: str) -> str:
    """Apply §12.2 title rules used by both recipes and this review."""

    text = str(value or "").strip()
    text = re.sub(r"\s+", ".", text)
    text = re.sub(r"[/:;,]+", ".", text)
    text = re.sub(r'[<>"\\|?*]+', "", text)
    text = re.sub(r"[\x00-\x1f\x7f]+", "", text)
    text = re.sub(r"\.{2,}", ".", text)
    return text.strip(".")


def _module_allowed(name: Optional[str]) -> bool:
    if not name:
        return False
    first = name.split(".", 1)[0]
    return first in ALLOWED_IMPORTS


class _RecipeVisitor(ast.NodeVisitor):
    def __init__(self) -> None:
        self.errors: List[str] = []

    def _error(self, node: ast.AST, message: str) -> None:
        line = getattr(node, "lineno", 0)
        self.errors.append("line %d: %s" % (line, message))

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if not _module_allowed(alias.name):
                self._error(node, "import of %s is not allowed" % alias.name)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            self._error(node, "relative imports are not allowed")
        elif not _module_allowed(node.module):
            self._error(node, "import from %s is not allowed" % node.module)
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._error(node, "class definitions are not allowed")

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._error(node, "async functions are not allowed")

    def visit_Await(self, node: ast.Await) -> None:
        self._error(node, "await is not allowed")

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._error(node, "async for is not allowed")

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._error(node, "async with is not allowed")

    def visit_Global(self, node: ast.Global) -> None:
        self._error(node, "global declarations are not allowed")

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self._error(node, "nonlocal declarations are not allowed")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr.startswith("__") and node.attr.endswith("__"):
            self._error(node, "dunder attribute access is not allowed: %s" % node.attr)
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id in FORBIDDEN_NAMES:
            self._error(node, "use of %s is not allowed" % node.id)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Name) and func.id in FORBIDDEN_NAMES:
            self._error(node, "call to %s is not allowed" % func.id)
        if isinstance(func, ast.Attribute) and func.attr in FORBIDDEN_ATTRS:
            self._error(node, "call to .%s is not allowed" % func.attr)
        self.generic_visit(node)


def _literal_value(node: ast.AST) -> bool:
    if isinstance(node, (ast.Constant, ast.NameConstant, ast.Num, ast.Str)):
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_literal_value(item) for item in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            key is not None and _literal_value(key) and _literal_value(value)
            for key, value in zip(node.keys, node.values)
        )
    if isinstance(node, ast.UnaryOp):
        return _literal_value(node.operand)
    return False


def _module_function(node: ast.AST) -> bool:
    if not isinstance(node, ast.FunctionDef):
        return False
    if node.decorator_list:
        return False
    args = node.args
    return not args.vararg and not args.kwarg


def validate_recipe_ast(path: str) -> Dict[str, Any]:
    """Parse and validate a recipe without importing it."""

    try:
        with open(path, "rb") as handle:
            raw = handle.read(256 * 1024 + 1)
    except OSError as exc:
        raise RecipeError("cannot read recipe script %s: %s" % (path, exc))
    if len(raw) > 256 * 1024:
        raise RecipeError("recipe script is larger than 256 KiB: %s" % path)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise RecipeError("recipe script is not UTF-8: %s" % exc)
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as exc:
        raise RecipeError(
            "recipe script has a syntax error at line %s: %s" % (exc.lineno, exc.msg)
        )
    errors: List[str] = []
    api_assignments = 0
    build_functions = 0
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(
            getattr(node, "value", None), (ast.Str, ast.Constant)
        ):
            value = getattr(node.value, "s", None)
            if isinstance(node.value, ast.Constant):
                value = node.value.value
            if isinstance(value, str):
                continue
            errors.append("module level expression is not allowed")
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if not isinstance(target, ast.Name):
                    errors.append("only simple module constants may be assigned")
                    continue
                if target.id == "API_VERSION":
                    api_assignments += 1
                    value = node.value
                    if not (
                        isinstance(value, ast.Constant)
                        and value.value == 1
                        and not isinstance(value.value, bool)
                    ):
                        errors.append("API_VERSION must be the integer 1")
                elif not _literal_value(node.value):
                    errors.append(
                        "module constant %s must use a literal value" % target.id
                    )
            continue
        if _module_function(node):
            if node.name == "build_plan":
                build_functions += 1
                args = node.args
                if len(args.args) != 1 or args.kwonlyargs:
                    errors.append(
                        "build_plan must accept exactly one positional argument"
                    )
            if node.name in FORBIDDEN_NAMES:
                errors.append("function name %s is not allowed" % node.name)
            continue
        errors.append(
            "unsupported module level statement: %s" % type(node).__name__
        )
    if api_assignments == 0:
        errors.append("API_VERSION = 1 is required")
    elif api_assignments > 1:
        errors.append("API_VERSION must be assigned exactly once")
    if build_functions == 0:
        errors.append("build_plan(context) is required")
    elif build_functions > 1:
        errors.append("build_plan must be defined exactly once")
    visitor = _RecipeVisitor()
    visitor.visit(tree)
    errors.extend(visitor.errors)
    if errors:
        raise RecipeError("recipe validation failed: " + "; ".join(errors[:20]))
    try:
        compile(tree, path, "exec")
    except (SyntaxError, ValueError) as exc:
        raise RecipeError("recipe cannot be compiled: %s" % exc)
    return {
        "path": path,
        "api_version": 1,
        "has_build_plan": True,
        "size": len(raw),
    }


def validate_plan_structure(
    context: Dict[str, Any], plan: Any
) -> Tuple[List[Dict[str, Any]], List[str]]:
    errors: List[str] = []
    if not isinstance(plan, dict):
        return [], ["plan must be a JSON object"]
    extra = set(plan) - {"items", "schema"}
    if extra:
        errors.append("plan has unsupported keys: %s" % ", ".join(sorted(extra)))
    if "schema" in plan and plan["schema"] != PLAN_SCHEMA:
        errors.append("plan.schema must be %s" % PLAN_SCHEMA)
    items = plan.get("items")
    if not isinstance(items, list) or not items:
        return [], errors + ["plan.items must be a non-empty array"]
    if len(items) > MAX_PLAN_ITEMS:
        errors.append("plan.items has too many entries (%d)" % len(items))
    known = {source["id"] for source in context["sources"]}
    seen: Dict[str, int] = {}
    clean: List[Dict[str, Any]] = []
    for index, item in enumerate(items):
        label = "items[%d]" % index
        if not isinstance(item, dict):
            errors.append("%s must be an object" % label)
            continue
        extra_item = set(item) - {"source_id", "target"}
        if extra_item:
            errors.append(
                "%s has unsupported keys: %s"
                % (label, ", ".join(sorted(extra_item)))
            )
        source_id = item.get("source_id")
        target = item.get("target")
        if not isinstance(source_id, str) or not source_id:
            errors.append("%s.source_id must be a non-empty string" % label)
            continue
        if not isinstance(target, str) or not target:
            errors.append("%s.target must be a non-empty string" % label)
            continue
        if source_id not in known:
            errors.append("%s.source_id is not in context: %s" % (label, source_id))
            continue
        if source_id in seen:
            errors.append(
                "%s.source_id duplicates items[%d]: %s"
                % (label, seen[source_id], source_id)
            )
            continue
        seen[source_id] = index
        clean.append({"source_id": source_id, "target": target})
    missing = known - set(seen)
    if missing:
        errors.append("sources missing from plan: %s" % ", ".join(sorted(missing)))
    return clean, errors


def _check_windows_segment(segment: str) -> List[str]:
    problems: List[str] = []
    if not segment:
        problems.append("empty path segment")
        return problems
    if segment in (".", ".."):
        problems.append("relative path segment: %s" % segment)
    if segment != segment.strip():
        problems.append("segment has leading/trailing whitespace: %r" % segment)
    if segment.endswith("."):
        problems.append("segment ends with a dot: %s" % segment)
    if re.search(r'[<>:"|?*\\]', segment):
        problems.append("segment has a Windows-reserved character: %s" % segment)
    if any(ord(char) < 32 for char in segment):
        problems.append("segment has a control character: %r" % segment)
    stem = segment.split(".", 1)[0].upper()
    if stem in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?:COM|LPT)[1-9]", stem):
        problems.append("segment is a Windows reserved device name: %s" % segment)
    if len(segment) > 255:
        problems.append("segment is longer than 255 characters")
    return problems


def check_target_syntax(target: str) -> List[str]:
    problems: List[str] = []
    if not isinstance(target, str) or not target:
        return ["target must be a non-empty string"]
    if "\\" in target:
        problems.append("target must use '/' separators: %s" % target)
    if target.startswith("/") or target.startswith("//"):
        problems.append("target must be a relative path: %s" % target)
    if re.match(r"^[A-Za-z]:", target):
        problems.append("target must not contain a drive letter: %s" % target)
    if "\x00" in target or "\r" in target or "\n" in target:
        problems.append("target contains a control character")
    segments = target.split("/")
    if len(segments) < 2:
        problems.append("target must include a category directory: %s" % target)
    for segment in segments:
        problems.extend(_check_windows_segment(segment))
    return problems


def _posix_join(*parts: str) -> str:
    return "/".join(part.strip("/") for part in parts if part)


def _unit_dir(context: Dict[str, Any], unit: Dict[str, Any]) -> str:
    series = context["series"]
    parts = [context["category"]]
    if context["media_type"] not in EPISODIC_MEDIA_TYPES:
        if series.get("collection_dir"):
            parts.append(series["collection_dir"])
    parts.append(series["folder_name"])
    if context["media_type"] in EPISODIC_MEDIA_TYPES:
        parts.append("Season %d" % int(unit["season"]))
    return _posix_join(*parts)


def _media_dir(context: Dict[str, Any]) -> str:
    series = context["series"]
    parts = [context["category"]]
    if context["media_type"] not in EPISODIC_MEDIA_TYPES and series.get("collection_dir"):
        parts.append(series["collection_dir"])
    parts.append(series["folder_name"])
    return _posix_join(*parts)


def _unit_core(context: Dict[str, Any], unit: Dict[str, Any]) -> str:
    title = normalize_title_for_filename(unit["filename_title"])
    if not title:
        raise RecipeError(
            "filename_title becomes empty after §12.2 normalization: %r"
            % unit["filename_title"]
        )
    if context["media_type"] in EPISODIC_MEDIA_TYPES:
        core = "%s.%d.S%02dE%02d.%s.%s_%s" % (
            title,
            unit["year"],
            unit["season"],
            unit["episode"],
            unit["resolution"],
            unit["video_codec"],
            unit["audio_codec"],
        )
    else:
        core = "%s.%d.%s.%s_%s" % (
            title,
            unit["year"],
            unit["resolution"],
            unit["video_codec"],
            unit["audio_codec"],
        )
    group = unit.get("filename_release_group") or ""
    if group:
        core += "-" + group
    return core


def _is_multi_version(context: Dict[str, Any], unit: Optional[Dict[str, Any]]) -> bool:
    return (
        context["media_type"] not in EPISODIC_MEDIA_TYPES
        and unit is not None
        and unit.get("version") is not None
    )


def _video_source_for(
    context: Dict[str, Any], source: Dict[str, Any]
) -> Tuple[Optional[Dict[str, Any]], str]:
    by_id = {item["id"]: item for item in context["sources"]}
    target_id = source.get("video_source_id")
    if target_id:
        video = by_id.get(target_id)
        if video is None or video.get("role") != "video":
            return None, "video_source_id does not reference a video: %s" % target_id
        return video, ""
    candidates = [
        item
        for item in context["sources"]
        if item.get("role") == "video"
        and (
            source.get("unit") is None
            or item.get("unit") == source.get("unit")
        )
    ]
    if len(candidates) == 1:
        return candidates[0], ""
    if not candidates:
        return None, "no video source for %s" % source["id"]
    return None, (
        "multiple video sources for %s; set video_source_id" % source["id"]
    )


def _expected_target(
    context: Dict[str, Any],
    source: Dict[str, Any],
    actual_by_source: Dict[str, str],
) -> Tuple[Optional[str], str]:
    units = context["units"]
    role = source["role"]
    unit = units[source["unit"]] if source.get("unit") is not None else None
    extension = source["extension"]
    if role == "video":
        if unit is None:
            return None, "video source has no unit: %s" % source["id"]
        directory = _unit_dir(context, unit)
        if _is_multi_version(context, unit):
            folder = context["series"]["folder_name"]
            version = str(unit["version"])
            if not folder.endswith(" - " + version):
                return None, (
                    "multi-version folder must end with ' - %s': %s"
                    % (version, folder)
                )
            basename = folder + extension
        else:
            basename = _unit_core(context, unit) + extension
        return _posix_join(directory, basename), ""
    if role in ("subtitle", "danmaku"):
        video, error = _video_source_for(context, source)
        if video is None:
            return None, error
        video_target = actual_by_source.get(video["id"])
        if not video_target:
            return None, "video %s has no target" % video["id"]
        video_dir = video_target.rsplit("/", 1)[0]
        video_name = video_target.rsplit("/", 1)[-1]
        video_stem = video_name[: -len(video["extension"])] if video_name.lower().endswith(video["extension"]) else os.path.splitext(video_name)[0]
        if role == "subtitle":
            language = source.get("language")
            if not language:
                return None, "subtitle %s has no language" % source["id"]
            return _posix_join(
                video_dir, "%s.%s%s" % (video_stem, language, extension)
            ), ""
        return _posix_join(video_dir, "%s.danmu%s" % (video_stem, extension)), ""
    if role == "artwork":
        kind = source.get("artwork_kind")
        if not kind:
            return None, "artwork %s has no artwork_kind" % source["id"]
        directory = _unit_dir(context, unit) if unit is not None else _media_dir(context)
        return _posix_join(directory, kind), ""
    return None, "unsupported source role: %s" % role


_FORBIDDEN_MEDIA = re.compile(
    r"(?i)(?:^|[._\-\[\]()\s])(?:BluRay|BDRip|WEB-?DL|WEBRip|HDTV)"
    r"(?:$|[._\-\[\]()\s])"
)
_FORBIDDEN_DYNAMIC = re.compile(
    r"(?i)(?:^|[._\-])(?:HDR10|HDR|SDR|DV)(?:$|[._\-])"
)
_FORBIDDEN_DEPTH = re.compile(r"(?i)(?:^|[._\-])(?:10bit|Ma10p|8bit)(?:$|[._\-])")
_FORBIDDEN_AUDIO = re.compile(r"(?i)(?:^|[._\-])(?:5\.1|7\.1|Atmos)(?:$|[._\-])")
_FORBIDDEN_LANGUAGE = re.compile(
    r"(?i)(?:内封字幕|双语|国语|(?:^|[._\-])(?:CHS|CHT)(?:$|[._\-]))"
)
_FORBIDDEN_CRC = re.compile(r"(?i)(?:^|[._\-])CRC(?:32)?(?:$|[._\-])")
_FORBIDDEN_SIZE = re.compile(r"\[\s*\d+(?:\.\d+)?\s*(?:MiB|GiB|MB|GB)\s*\]")


def _forbidden_tokens(basename: str) -> List[str]:
    found: List[str] = []
    for label, regex in (
        ("release medium", _FORBIDDEN_MEDIA),
        ("dynamic range", _FORBIDDEN_DYNAMIC),
        ("bit depth", _FORBIDDEN_DEPTH),
        ("audio layout", _FORBIDDEN_AUDIO),
        ("language/subtitle marker", _FORBIDDEN_LANGUAGE),
        ("CRC", _FORBIDDEN_CRC),
        ("file size", _FORBIDDEN_SIZE),
    ):
        for match in regex.finditer(basename):
            found.append("%s token %r" % (label, match.group(0)))
    return found


def _check_filename(
    context: Dict[str, Any],
    source: Dict[str, Any],
    target: str,
    unit: Optional[Dict[str, Any]],
) -> List[str]:
    problems: List[str] = []
    basename = target.rsplit("/", 1)[-1]
    extension = os.path.splitext(basename)[1].lower()
    if extension != source["extension"]:
        problems.append(
            "target extension %s does not match source %s"
            % (extension, source["extension"])
        )
    role = source["role"]
    if role == "video" and extension not in VIDEO_EXTENSIONS:
        problems.append("unsupported video extension: %s" % extension)
    if role == "subtitle" and extension not in SUB_EXTENSIONS:
        problems.append("unsupported subtitle extension: %s" % extension)
    if role == "danmaku" and extension not in DANMAKU_EXTENSIONS:
        problems.append("unsupported danmaku extension: %s" % extension)
    if role == "artwork" and extension not in ARTWORK_EXTENSIONS:
        problems.append("unsupported artwork extension: %s" % extension)
    multi_version = _is_multi_version(context, unit)
    if not multi_version:
        if re.search(r"\s", basename):
            problems.append("filename contains whitespace: %s" % basename)
        if ".." in basename:
            problems.append("filename contains consecutive dots: %s" % basename)
        if basename.startswith(".") or basename.endswith("."):
            problems.append("filename starts or ends with a dot: %s" % basename)
        problems.extend(_forbidden_tokens(basename))
    else:
        if ".." in basename:
            problems.append("filename contains consecutive dots: %s" % basename)
    return problems


def safe_target(base: str, target: str) -> Tuple[Optional[str], str]:
    base_real = os.path.realpath(os.path.abspath(base))
    joined = os.path.abspath(os.path.join(base, target.replace("/", os.sep)))
    parent = os.path.dirname(joined)
    try:
        parent_real = os.path.realpath(parent)
    except OSError as exc:
        return None, "cannot resolve target parent: %s" % exc
    proposed = os.path.join(parent_real, os.path.basename(joined))
    try:
        common = os.path.commonpath(
            [os.path.normcase(proposed), os.path.normcase(base_real)]
        )
    except ValueError:
        common = ""
    if common != os.path.normcase(base_real):
        return None, "target escapes %s: %s" % (base_real, target)
    return joined, ""


def _existing_source_samefile(source: str, target: str) -> bool:
    try:
        return os.path.exists(target) and os.path.samefile(source, target)
    except OSError:
        return False


def review_plan(
    context: Dict[str, Any],
    plan: Dict[str, Any],
    *,
    plan_id: str,
    plan_row: Dict[str, Any],
    recipe: Dict[str, Any],
    workspace: str,
) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []
    checks: List[Dict[str, Any]] = []
    expected_map: Dict[str, str] = {}

    def add_error(message: str) -> None:
        if len(errors) < MAX_REPORT_ERRORS:
            errors.append(message)

    def add_warning(message: str) -> None:
        if len(warnings) < MAX_REPORT_ERRORS:
            warnings.append(message)

    def add_check(name: str, check_errors: List[str], check_warnings: List[str]) -> None:
        if check_errors:
            status = "fail"
            message = "; ".join(check_errors[:10])
        elif check_warnings:
            status = "warn"
            message = "; ".join(check_warnings[:10])
        else:
            status = "pass"
            message = ""
        checks.append({"name": name, "status": status, "message": message})

    if plan_row.get("recipe_key") != recipe.get("recipe_key"):
        add_error("plan recipe_key does not match the registered recipe")
    if int(plan_row.get("recipe_version", -1)) != int(recipe.get("version", -2)):
        add_error("recipe was updated after this plan was created; create a new plan")
    try:
        script_path, current_hash = script_hash_for(workspace, recipe)
    except RecipeError as exc:
        add_error(str(exc))
        script_path = ""
        current_hash = ""
    if current_hash and current_hash != plan_row.get("script_sha256"):
        add_error("recipe script hash changed after this plan was created")
    script_errors: List[str] = []
    if script_path:
        try:
            validate_recipe_ast(script_path)
        except RecipeError as exc:
            script_errors.append(str(exc))
            add_error(str(exc))
    stored_hash = context_hash(context)
    if stored_hash != plan_row.get("context_sha256"):
        add_error("context changed since the plan was created")
    add_check("recipe_script", script_errors, [])

    series_errors: List[str] = []
    if context["media_type"] in EPISODIC_MEDIA_TYPES and context["series"].get("collection_dir"):
        series_errors.append("collection_dir is only valid for movie categories")
    add_check("series_layout", series_errors, [])
    for message in series_errors:
        add_error(message)

    structure_errors: List[str] = []
    items, structure_errors = validate_plan_structure(context, plan)
    for message in structure_errors:
        add_error(message)
    add_check("plan_structure", structure_errors, [])
    if structure_errors:
        return {
            "schema": REVIEW_SCHEMA,
            "plan_id": plan_id,
            "status": "failed",
            "checks": checks,
            "errors": errors,
            "warnings": warnings,
            "agent_review_required": True,
            "expected_targets": {},
            "source_count": len(context["sources"]),
            "item_count": 0,
            "recipe_fault": any(
                check["status"] == "fail" and check["name"] == "plan_structure"
                for check in checks
            ),
        }

    actual_by_source = {item["source_id"]: item["target"] for item in items}
    units = context["units"]
    sources = {source["id"]: source for source in context["sources"]}
    path_errors: List[str] = []
    name_errors: List[str] = []
    source_errors: List[str] = []
    existing_errors: List[str] = []
    existing_warnings: List[str] = []

    for source in sources.values():
        ok, message = snapshot_matches(source["path"], source)
        if not ok:
            source_errors.append(message)
            add_error(message)

    for item in items:
        source = sources[item["source_id"]]
        target = item["target"]
        unit = units[source["unit"]] if source.get("unit") is not None else None
        syntax = check_target_syntax(target)
        for problem in syntax:
            path_errors.append("%s: %s" % (source["id"], problem))
        if target.split("/", 1)[0] not in CATEGORIES:
            path_errors.append("%s: target root is not a media category" % source["id"])
        elif target.split("/", 1)[0] != context["category"]:
            path_errors.append(
                "%s: target category %s does not match context category %s"
                % (
                    source["id"],
                    target.split("/", 1)[0],
                    context["category"],
                )
            )
        expected, expected_error = _expected_target(
            context, source, actual_by_source
        )
        if expected is None:
            name_errors.append("%s: %s" % (source["id"], expected_error))
        else:
            expected_map[source["id"]] = expected
            if target != expected:
                name_errors.append(
                    "%s: target does not match the template; got %s, expected %s"
                    % (source["id"], target, expected)
                )
        name_errors.extend(
            "%s: %s" % (source["id"], problem)
            for problem in _check_filename(context, source, target, unit)
        )

    normalized: Dict[str, str] = {}
    duplicate_errors: List[str] = []
    for item in items:
        key = unicodedata.normalize("NFC", item["target"]).casefold()
        if key in normalized:
            duplicate_errors.append(
                "duplicate target (case-insensitive): %s and %s"
                % (normalized[key], item["target"])
            )
        else:
            normalized[key] = item["target"]

    final_base = (
        context["library_root"]
        if context["mode"] == "ingest"
        else context["workspace"]
    )
    staging_base = target_root_for(context) if context["mode"] == "ingest" else None
    for item in items:
        source = sources[item["source_id"]]
        target = item["target"]
        final_path, path_error = safe_target(final_base, target)
        if path_error:
            existing_errors.append(path_error)
            continue
        if os.path.lexists(final_path):
            if _existing_source_samefile(source["path"], final_path):
                existing_warnings.append(
                    "target already links to the source and will be skipped: %s"
                    % final_path
                )
            else:
                existing_errors.append(
                    "target already exists with different content: %s" % final_path
                )
        if staging_base is not None:
            staging_path, staging_error = safe_target(staging_base, target)
            if staging_error:
                existing_errors.append(staging_error)
            elif os.path.lexists(staging_path):
                if _existing_source_samefile(source["path"], staging_path):
                    existing_warnings.append(
                        "staging target already links to the source: %s" % staging_path
                    )
                else:
                    existing_errors.append(
                        "staging target already exists with different content: %s"
                        % staging_path
                    )

    fs_errors: List[str] = []
    try:
        workspace_dev = int(getattr(os.stat(context["workspace"]), "st_dev", 0) or 0)
    except OSError as exc:
        workspace_dev = 0
        fs_errors.append("cannot stat workspace: %s" % exc)
    if workspace_dev:
        for source in context["sources"]:
            try:
                source_dev = int(getattr(os.stat(source["path"]), "st_dev", 0) or 0)
            except OSError as exc:
                fs_errors.append("cannot stat source %s: %s" % (source["path"], exc))
                continue
            if source_dev and source_dev != workspace_dev:
                fs_errors.append(
                    "source and workspace are on different filesystems: %s"
                    % source["path"]
                )
    if context["mode"] == "ingest" and context.get("library_root"):
        try:
            library_dev = int(
                getattr(os.stat(context["library_root"]), "st_dev", 0) or 0
            )
        except OSError as exc:
            library_dev = 0
            fs_errors.append("cannot stat media library: %s" % exc)
        if workspace_dev and library_dev and workspace_dev != library_dev:
            fs_errors.append(
                "workspace and media library are on different filesystems; "
                "hard links are required"
            )

    for message in path_errors + name_errors + duplicate_errors + existing_errors + fs_errors:
        add_error(message)
    for message in existing_warnings:
        add_warning(message)

    add_check("source_snapshots", source_errors, [])
    add_check("target_paths", path_errors, [])
    add_check("target_names", name_errors, [])
    add_check("duplicate_targets", duplicate_errors, [])
    add_check("existing_targets", existing_errors, existing_warnings)
    add_check("filesystem", fs_errors, [])

    recipe_fault_checks = {
        "recipe_script",
        "series_layout",
        "plan_structure",
        "target_paths",
        "target_names",
        "duplicate_targets",
    }
    recipe_fault = any(
        check["status"] == "fail" and check["name"] in recipe_fault_checks
        for check in checks
    )
    return {
        "schema": REVIEW_SCHEMA,
        "plan_id": plan_id,
        "status": "passed" if not errors else "failed",
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
        "agent_review_required": True,
        "expected_targets": expected_map,
        "source_count": len(context["sources"]),
        "item_count": len(items),
        "recipe_fault": recipe_fault,
    }
