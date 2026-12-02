"""Load and validate a recipe naming context.

The context is prepared by the agent from Jellyfin/TMDB data, ffprobe output,
and the source file list.  This module only validates and snapshots it; it
never reads media contents or changes the sources.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from typing import Any, Dict, List, Optional, Tuple

from . import (
    ARTWORK_NAMES,
    CATEGORIES,
    CATEGORY_BY_MEDIA_TYPE,
    CODEC_RE,
    CONTEXT_SCHEMA,
    EPISODIC_MEDIA_TYPES,
    LANGUAGE_RE,
    MEDIA_TYPES,
    RESOLUTION_RE,
    ROLES,
    RUN_ID_RE,
    SOURCE_ID_RE,
    YEAR_SUFFIX_RE,
    RecipeError,
    check_windows_segment,
    normalize_title_for_filename,
    release_group_for_filename,
)


def _path_is_within(path: str, root: str) -> bool:
    try:
        path_n = os.path.normcase(os.path.realpath(path))
        root_n = os.path.normcase(os.path.realpath(root))
        return os.path.commonpath([path_n, root_n]) == root_n
    except (OSError, ValueError):
        return False


def workspace_category_map(workspace: str) -> Dict[str, str]:
    """Read the optional logical-to-directory category map from config.json.

    ``config.json`` may map a §4 category such as ``Anime`` to an existing
    library directory such as ``动漫``; recipes then receive the directory name
    in ``context["category"]`` and keep building plain relative targets.
    """

    path = os.path.join(workspace, "config.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise RecipeError("cannot read workspace config %s: %s" % (path, exc))
    if not isinstance(data, dict):
        raise RecipeError("workspace config must be a JSON object: %s" % path)
    raw = data.get("categories")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RecipeError("config.categories must be a JSON object")
    mapping: Dict[str, str] = {}
    used: Dict[str, str] = {}
    for key, value in raw.items():
        if key not in CATEGORIES:
            raise RecipeError("config.categories has unknown category %s" % key)
        if not isinstance(value, str) or not value.strip():
            raise RecipeError("config.categories.%s must be a non-empty string" % key)
        problems = check_windows_segment(value)
        if problems:
            raise RecipeError(
                "config.categories.%s is not a valid directory name: %s"
                % (key, "; ".join(problems))
            )
        if value in used:
            raise RecipeError(
                "config.categories maps %s and %s to the same directory %s"
                % (used[value], key, value)
            )
        used[value] = key
        mapping[key] = value
    return mapping


def _require_str(value: Any, name: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise RecipeError("%s must be a string" % name)
    if not allow_empty and not value.strip():
        raise RecipeError("%s must not be empty" % name)
    if "\x00" in value or "\r" in value or "\n" in value:
        raise RecipeError("%s contains a forbidden character" % name)
    return value


def _require_int(value: Any, name: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RecipeError("%s must be an integer" % name)
    if value < minimum:
        raise RecipeError("%s must be >= %d" % (name, minimum))
    return value


def _optional_str(value: Any, name: str) -> Optional[str]:
    if value is None:
        return None
    return _require_str(value, name, allow_empty=True)


def _validate_folder_name(value: str, name: str) -> str:
    text = _require_str(value, name)
    problems = check_windows_segment(text)
    if problems:
        raise RecipeError(
            "%s is not a valid directory name: %s" % (name, "; ".join(problems))
        )
    return text


def _load_json(path: str) -> Dict[str, Any]:
    if path == "-":
        text = sys.stdin.read()
        source = "stdin"
    else:
        try:
            with open(path, "r", encoding="utf-8-sig") as handle:
                text = handle.read()
        except OSError as exc:
            raise RecipeError("cannot read context %s: %s" % (path, exc))
        source = path
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise RecipeError("invalid context JSON in %s: %s" % (source, exc))
    if not isinstance(value, dict):
        raise RecipeError("context must be a JSON object")
    return value


def load_context_document(path: str) -> Dict[str, Any]:
    return _load_json(path)


def _normalize_source_path(path: str) -> str:
    expanded = os.path.expanduser(path)
    if not os.path.isabs(expanded):
        raise RecipeError("source path must be absolute: %s" % path)
    return os.path.normpath(expanded)


def _stat_source(path: str) -> os.stat_result:
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise RecipeError("cannot stat source %s: %s" % (path, exc))
    if stat.S_ISLNK(info.st_mode):
        raise RecipeError("source must not be a symlink: %s" % path)
    if not stat.S_ISREG(info.st_mode):
        raise RecipeError("source must be a regular file: %s" % path)
    return info


def _validate_series(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise RecipeError("series must be an object")
    folder_name = _validate_folder_name(raw.get("folder_name"), "series.folder_name")
    year = raw.get("year")
    if year is not None:
        year = _require_int(year, "series.year", 1000)
        if year > 9999:
            raise RecipeError("series.year must be a 4-digit year")
    collection = raw.get("collection_dir")
    if collection is not None:
        collection = _validate_folder_name(collection, "series.collection_dir")
    return {
        "folder_name": folder_name,
        "year": year,
        "collection_dir": collection,
    }


def _validate_units(raw: Any, media_type: str, release_group: str) -> List[Dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise RecipeError("units must be a non-empty array")
    episodic = media_type in EPISODIC_MEDIA_TYPES
    units: List[Dict[str, Any]] = []
    seen_episodes = set()
    for index, item in enumerate(raw):
        label = "units[%d]" % index
        if not isinstance(item, dict):
            raise RecipeError("%s must be an object" % label)
        season = item.get("season")
        episode = item.get("episode")
        if episodic:
            season = _require_int(season, label + ".season", 0)
            episode = _require_int(episode, label + ".episode", 0)
            key = (season, episode)
            if key in seen_episodes:
                raise RecipeError("%s duplicates S%02dE%02d" % (label, season, episode))
            seen_episodes.add(key)
        else:
            if season is not None or episode is not None:
                raise RecipeError("%s must not set season/episode for %s" % (label, media_type))
            season = None
            episode = None
        title = _require_str(item.get("filename_title"), label + ".filename_title")
        if "/" in title or "\\" in title:
            raise RecipeError("%s.filename_title must not contain a path separator" % label)
        if title.endswith(".") or title.endswith(" "):
            raise RecipeError("%s.filename_title must not end with a dot or space" % label)
        normalized_title = normalize_title_for_filename(title)
        if normalized_title != title:
            raise RecipeError(
                "%s.filename_title is not normalized by §12.2; use %r"
                % (label, normalized_title)
            )
        year = _require_int(item.get("year"), label + ".year", 1000)
        if year > 9999:
            raise RecipeError("%s.year must be a 4-digit year" % label)
        resolution = _require_str(item.get("resolution"), label + ".resolution")
        if not RESOLUTION_RE.fullmatch(resolution):
            raise RecipeError("%s.resolution must look like 1080p" % label)
        video_codec = _require_str(item.get("video_codec"), label + ".video_codec")
        audio_codec = _require_str(item.get("audio_codec"), label + ".audio_codec")
        if not CODEC_RE.fullmatch(video_codec):
            raise RecipeError("%s.video_codec contains unsupported characters" % label)
        if not CODEC_RE.fullmatch(audio_codec):
            raise RecipeError("%s.audio_codec contains unsupported characters" % label)
        unit_group = item.get("release_group")
        if unit_group is None:
            unit_group = release_group
        unit_group = _require_str(unit_group, label + ".release_group", allow_empty=True)
        version = item.get("version")
        if version is not None:
            if episodic:
                raise RecipeError("%s.version is only valid for movies" % label)
            version = _require_str(version, label + ".version")
            if "/" in version or "\\" in version:
                raise RecipeError("%s.version must not contain a path separator" % label)
            if version.endswith(".") or version.endswith(" "):
                raise RecipeError("%s.version must not end with a dot or space" % label)
        units.append({
            "index": index,
            "season": season,
            "episode": episode,
            "filename_title": title,
            "year": year,
            "resolution": resolution,
            "video_codec": video_codec,
            "audio_codec": audio_codec,
            "release_group": unit_group,
            "filename_release_group": release_group_for_filename(unit_group),
            "version": version,
        })
    return units


def _validate_sources(
    raw: Any,
    workspace: str,
    library_root: Optional[str],
    units: List[Dict[str, Any]],
    verify_snapshot: bool,
) -> List[Dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise RecipeError("sources must be a non-empty array")
    sources: List[Dict[str, Any]] = []
    seen_ids = set()
    seen_paths = set()
    by_id: Dict[str, Dict[str, Any]] = {}
    for index, item in enumerate(raw):
        label = "sources[%d]" % index
        if not isinstance(item, dict):
            raise RecipeError("%s must be an object" % label)
        source_id = _require_str(item.get("id"), label + ".id")
        if not SOURCE_ID_RE.fullmatch(source_id):
            raise RecipeError("%s.id must match %s" % (label, SOURCE_ID_RE.pattern))
        if source_id in seen_ids:
            raise RecipeError("duplicate source id: %s" % source_id)
        seen_ids.add(source_id)
        path = _normalize_source_path(_require_str(item.get("path"), label + ".path"))
        path_key = os.path.normcase(os.path.realpath(path))
        if path_key in seen_paths:
            raise RecipeError("duplicate source path: %s" % path)
        seen_paths.add(path_key)
        info = _stat_source(path)
        name = os.path.basename(path)
        if not name:
            raise RecipeError("%s.path must name a file" % label)
        supplied_name = item.get("name")
        if supplied_name is not None and supplied_name != name:
            raise RecipeError("%s.name does not match basename %s" % (label, name))
        extension = os.path.splitext(name)[1].lower()
        if not extension:
            raise RecipeError("%s has no extension: %s" % (label, path))
        supplied_ext = item.get("extension")
        if supplied_ext is not None and str(supplied_ext).lower() != extension:
            raise RecipeError("%s.extension does not match %s" % (label, extension))
        role = _require_str(item.get("role"), label + ".role")
        if role not in ROLES:
            raise RecipeError("%s.role must be one of %s" % (label, ", ".join(sorted(ROLES))))
        unit_index = item.get("unit")
        if unit_index is not None:
            unit_index = _require_int(unit_index, label + ".unit", 0)
            if unit_index >= len(units):
                raise RecipeError("%s.unit is out of range" % label)
        language = item.get("language")
        if language is not None:
            language = _require_str(language, label + ".language")
            if not LANGUAGE_RE.fullmatch(language):
                raise RecipeError("%s.language is not a valid subtitle suffix" % label)
        artwork_kind = item.get("artwork_kind")
        if role == "artwork":
            if artwork_kind is None:
                raise RecipeError("%s.artwork_kind is required for artwork" % label)
            artwork_kind = _require_str(artwork_kind, label + ".artwork_kind")
            if artwork_kind not in ARTWORK_NAMES:
                raise RecipeError(
                    "%s.artwork_kind must be one of %s"
                    % (label, ", ".join(sorted(ARTWORK_NAMES)))
                )
            if os.path.splitext(artwork_kind)[1].lower() != extension:
                raise RecipeError("%s artwork extension does not match source" % label)
            if unit_index is not None:
                raise RecipeError(
                    "%s.unit must be null for artwork; images belong to the media folder"
                    % label
                )
        elif artwork_kind is not None:
            raise RecipeError("%s.artwork_kind is only valid for artwork" % label)
        if role == "subtitle" and language is None:
            raise RecipeError("%s.language is required for subtitle" % label)
        video_source_id = item.get("video_source_id")
        if video_source_id is not None:
            video_source_id = _require_str(video_source_id, label + ".video_source_id")
            if role not in ("subtitle", "danmaku"):
                raise RecipeError("%s.video_source_id is only valid for subtitle/danmaku" % label)
        if path_key:
            real = os.path.realpath(path)
            for forbidden in (
                os.path.join(workspace, "tmp"),
                os.path.join(workspace, "backup"),
                os.path.join(workspace, "recipes"),
                os.path.join(workspace, "data"),
            ):
                if _path_is_within(real, forbidden):
                    raise RecipeError("source must not be inside %s: %s" % (forbidden, path))
            if library_root and _path_is_within(real, library_root):
                raise RecipeError("source must not be inside the media library: %s" % path)
        actual = {
            "size": int(info.st_size),
            "mtime_ns": int(getattr(info, "st_mtime_ns", int(info.st_mtime * 1000000000))),
            "ino": int(getattr(info, "st_ino", 0) or 0),
            "dev": int(getattr(info, "st_dev", 0) or 0),
        }
        if verify_snapshot:
            for key in ("size", "mtime_ns"):
                stored = item.get(key)
                if isinstance(stored, bool) or not isinstance(stored, int):
                    raise RecipeError("%s.%s is required when replaying a plan" % (label, key))
                if stored != actual[key]:
                    raise RecipeError(
                        "source changed since the plan was created (%s): %s"
                        % (key, path)
                    )
            for key in ("ino", "dev"):
                stored = item.get(key, 0)
                if stored and actual[key] and int(stored) != actual[key]:
                    raise RecipeError(
                        "source changed since the plan was created (%s): %s"
                        % (key, path)
                    )
        source = {
            "id": source_id,
            "path": path,
            "name": name,
            "extension": extension,
            "role": role,
            "unit": unit_index,
            "language": language,
            "artwork_kind": artwork_kind,
            "video_source_id": video_source_id,
            "size": actual["size"],
            "mtime_ns": actual["mtime_ns"],
            "ino": actual["ino"],
            "dev": actual["dev"],
        }
        sources.append(source)
        by_id[source_id] = source
    for source in sources:
        video_id = source.get("video_source_id")
        if video_id:
            video = by_id.get(video_id)
            if video is None:
                raise RecipeError(
                    "source %s references unknown video_source_id %s"
                    % (source["id"], video_id)
                )
            if video["role"] != "video":
                raise RecipeError(
                    "source %s video_source_id must reference a video" % source["id"]
                )
    if not any(source["role"] == "video" for source in sources):
        raise RecipeError("at least one video source is required")
    return sources


def _validate_series_year(
    series: Dict[str, Any], units: List[Dict[str, Any]], media_type: str
) -> None:
    """Enforce the ``Title (Year)`` folder rule for the categories that define it."""

    if media_type not in ("movie", "anime_movie", "tv", "anime", "special"):
        return
    year = series.get("year")
    if year is None:
        raise RecipeError("series.year is required for %s" % media_type)
    folder = series["folder_name"]
    match = YEAR_SUFFIX_RE.match(folder)
    if match is None:
        raise RecipeError(
            "series.folder_name must be '<title> (<year>)'%s"
            % (
                " or '<title> (<year>) - <version>'"
                if media_type not in EPISODIC_MEDIA_TYPES
                else ""
            )
        )
    folder_year = int(match.group("year"))
    if folder_year != year:
        raise RecipeError(
            "series.folder_name year %d does not match series.year %d"
            % (folder_year, year)
        )
    version = match.group("version")
    if media_type in EPISODIC_MEDIA_TYPES:
        if version is not None:
            raise RecipeError(
                "series.folder_name must not carry a version suffix for %s" % media_type
            )
    else:
        versions = [unit["version"] for unit in units if unit["version"] is not None]
        if version is None and versions:
            raise RecipeError(
                "series.folder_name must end with ' - <version>' for a multi-version movie"
            )
        if version is not None:
            if len(units) != 1:
                raise RecipeError(
                    "a multi-version movie folder requires exactly one unit"
                )
            if units[0]["version"] != version:
                raise RecipeError(
                    "series.folder_name version does not match unit.version"
                )
    for unit in units:
        if unit["year"] != year:
            raise RecipeError(
                "units[%d].year %d does not match series.year %d"
                % (unit["index"], unit["year"], year)
            )


def validate_context(
    doc: Dict[str, Any],
    expected_workspace: Optional[str] = None,
    verify_snapshot: bool = False,
) -> Dict[str, Any]:
    if doc.get("schema") != CONTEXT_SCHEMA:
        raise RecipeError("context.schema must be %s" % CONTEXT_SCHEMA)
    run_id = _require_str(doc.get("run_id"), "run_id")
    if not RUN_ID_RE.fullmatch(run_id):
        raise RecipeError("run_id must look like 20261130-120000")
    workspace_raw = _require_str(doc.get("workspace"), "workspace")
    workspace = os.path.realpath(os.path.abspath(os.path.expanduser(workspace_raw)))
    if not os.path.isdir(workspace):
        raise RecipeError("workspace does not exist: %s" % workspace)
    if expected_workspace:
        expected = os.path.realpath(os.path.abspath(os.path.expanduser(expected_workspace)))
        if os.path.normcase(workspace) != os.path.normcase(expected):
            raise RecipeError(
                "context workspace does not match the selected workspace: %s" % workspace
            )
    mode = _require_str(doc.get("mode"), "mode")
    if mode not in ("ingest", "in_place"):
        raise RecipeError("mode must be ingest or in_place")
    media_type = _require_str(doc.get("media_type"), "media_type")
    if media_type not in MEDIA_TYPES:
        raise RecipeError("media_type must be one of %s" % ", ".join(sorted(MEDIA_TYPES)))
    raw_category = _require_str(doc.get("category"), "category")
    category_map = workspace_category_map(workspace)
    logical_category = raw_category if raw_category in CATEGORIES else None
    if logical_category is None:
        for key, value in category_map.items():
            if value == raw_category:
                logical_category = key
                break
    if logical_category is None:
        raise RecipeError(
            "category %s is neither a known category nor mapped in config.categories"
            % raw_category
        )
    allowed_categories = CATEGORY_BY_MEDIA_TYPE[media_type]
    if logical_category not in allowed_categories:
        raise RecipeError(
            "category %s does not match media_type %s; expected %s"
            % (logical_category, media_type, " or ".join(sorted(allowed_categories)))
        )
    category = category_map.get(logical_category, logical_category)
    release_group = _optional_str(doc.get("release_group"), "release_group") or ""
    series_key = doc.get("series_key")
    if series_key is not None:
        series_key = _require_str(series_key, "series_key")
    library_raw = doc.get("library_root")
    library_root: Optional[str] = None
    if mode == "ingest":
        library_root = os.path.realpath(
            os.path.abspath(os.path.expanduser(_require_str(library_raw, "library_root")))
        )
        if not os.path.isdir(library_root):
            raise RecipeError("library_root does not exist: %s" % library_root)
    elif library_raw is not None:
        raise RecipeError("library_root must be null in in_place mode")
    series = _validate_series(doc.get("series"))
    if media_type in EPISODIC_MEDIA_TYPES and series.get("collection_dir"):
        raise RecipeError("series.collection_dir is only valid for movie categories")
    units = _validate_units(doc.get("units"), media_type, release_group)
    _validate_series_year(series, units, media_type)
    sources = _validate_sources(
        doc.get("sources"), workspace, library_root, units, verify_snapshot
    )
    source_root = doc.get("source_root")
    if source_root is not None:
        source_root = _require_str(source_root, "source_root")
        source_root = os.path.expanduser(source_root)
        if not os.path.isabs(source_root):
            raise RecipeError("source_root must be an absolute path: %s" % source_root)
        source_root = os.path.normpath(source_root)
    return {
        "schema": CONTEXT_SCHEMA,
        "run_id": run_id,
        "workspace": workspace,
        "mode": mode,
        "media_type": media_type,
        "category": category,
        "release_group": release_group,
        "series_key": series_key,
        "library_root": library_root,
        "series": series,
        "units": units,
        "sources": sources,
        "source_root": source_root,
        "metadata_source": doc.get("metadata_source"),
    }


def load_context(
    path: str,
    expected_workspace: Optional[str] = None,
    verify_snapshot: bool = False,
) -> Dict[str, Any]:
    return validate_context(
        load_context_document(path), expected_workspace, verify_snapshot
    )


def context_hash(context: Dict[str, Any]) -> str:
    payload = json.dumps(
        context, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def source_names(context: Dict[str, Any]) -> List[str]:
    return [str(source["name"]) for source in context["sources"]]


def source_by_id(context: Dict[str, Any], source_id: str) -> Dict[str, Any]:
    for source in context["sources"]:
        if source["id"] == source_id:
            return source
    raise RecipeError("unknown source id: %s" % source_id)


def stat_snapshot(path: str) -> Dict[str, int]:
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise RecipeError("cannot stat %s: %s" % (path, exc))
    return {
        "size": int(info.st_size),
        "mtime_ns": int(getattr(info, "st_mtime_ns", int(info.st_mtime * 1000000000))),
        "ino": int(getattr(info, "st_ino", 0) or 0),
        "dev": int(getattr(info, "st_dev", 0) or 0),
    }


def snapshot_matches(path: str, expected: Dict[str, Any]) -> Tuple[bool, str]:
    try:
        actual = stat_snapshot(path)
    except RecipeError as exc:
        return False, str(exc)
    for key in ("size", "mtime_ns"):
        if key in expected and int(expected[key]) != actual[key]:
            return False, "source changed (%s): %s" % (key, path)
    for key in ("ino", "dev"):
        if int(expected.get(key, 0) or 0) and actual[key] and int(expected[key]) != actual[key]:
            return False, "source changed (%s): %s" % (key, path)
    return True, ""


def target_root_for(context: Dict[str, Any]) -> str:
    if context["mode"] == "ingest":
        return os.path.join(context["workspace"], "tmp", context["run_id"])
    return context["workspace"]


def ensure_same_device(paths: List[str], root: str, label: str) -> None:
    """Fail early when hard links or staging moves cross a filesystem."""

    try:
        root_dev = int(getattr(os.stat(root), "st_dev", 0) or 0)
    except OSError:
        return
    if not root_dev:
        return
    for path in paths:
        try:
            dev = int(getattr(os.stat(path), "st_dev", 0) or 0)
        except OSError:
            continue
        if dev and dev != root_dev:
            raise RecipeError(
                "%s and %s are on different filesystems; hard links are required"
                % (path, label)
            )
