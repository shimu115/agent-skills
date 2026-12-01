"""Local recipe registry and review support for media-scraping.

The package uses only the Python standard library.  Recipes live in the
workspace under ``recipes/`` and describe target names; the controlled
runtime performs hard links and the final staging-to-library move.
"""

from __future__ import annotations

import re
import unicodedata

API_VERSION = 1
SCHEMA_VERSION = 1

CONTEXT_SCHEMA = "media-scraping-recipe-context/v1"
PLAN_SCHEMA = "media-scraping-recipe-plan/v1"
REVIEW_SCHEMA = "media-scraping-recipe-review/v1"
REGISTRY_SCHEMA = "media-scraping-recipe-registry/v1"
FIND_SCHEMA = "media-scraping-recipe-find/v1"
APPLY_SCHEMA = "media-scraping-recipe-apply/v1"
VERIFY_SCHEMA = "media-scraping-recipe-verify/v1"
PROMOTE_SCHEMA = "media-scraping-recipe-promote/v1"
PLAN_LIST_SCHEMA = "media-scraping-recipe-plans/v1"
REJECT_SCHEMA = "media-scraping-recipe-reject/v1"

RECIPE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
RUN_ID_RE = re.compile(r"^\d{8}-\d{6}$")
SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]+)?$")
RESOLUTION_RE = re.compile(r"^\d{3,4}p$")
CODEC_RE = re.compile(r"^[A-Za-z0-9]+$")

MEDIA_TYPES = {
    "movie",
    "tv",
    "anime",
    "anime_movie",
    "special",
    "documentary",
    "music",
}
EPISODIC_MEDIA_TYPES = {"tv", "anime", "special"}
CATEGORIES = {
    "Movies",
    "Anime Movies",
    "TV Shows",
    "Anime",
    "Documentaries",
    "Music",
}
ROLES = {"video", "subtitle", "danmaku", "artwork"}
ARTWORK_NAMES = {
    "poster.jpg",
    "fanart.jpg",
    "banner.jpg",
    "folder.jpg",
    "clearlogo.png",
}
RECIPE_STATUSES = {"candidate", "active", "disabled"}
PLAN_STATUSES = {
    "planned",
    "review_failed",
    "review_passed",
    "rejected",
    "applied",
    "apply_failed",
    "verified",
    "verify_failed",
    "promote_partial",
    "promote_failed",
    "promoted",
}
VIDEO_EXTENSIONS = {
    ".mkv",
    ".mp4",
    ".m4v",
    ".avi",
    ".ts",
    ".m2ts",
    ".wmv",
    ".mov",
    ".flv",
    ".webm",
    ".rmvb",
    ".mpg",
    ".mpeg",
}
SUB_EXTENSIONS = {
    ".ass",
    ".ssa",
    ".srt",
    ".vtt",
    ".sub",
    ".idx",
    ".sup",
}
DANMAKU_EXTENSIONS = {".ass", ".ssa", ".xml", ".json"}
ARTWORK_EXTENSIONS = {".jpg", ".jpeg", ".png"}


class RecipeError(Exception):
    """A controlled failure that should be reported as ``ERROR: ...``."""


def normalize_group_key(value: str) -> str:
    """Return the lookup key for a release group.

    Display text stays in the registry; matching is case-insensitive and
    Unicode-normalized so a group does not silently miss because of width or
    case differences.
    """

    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", " ", text.strip()).casefold()


def release_group_for_filename(value: str) -> str:
    """Normalize a release group the way §12.2 expects in a filename."""

    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not text:
        return ""
    text = re.sub(r"[\s/\\:*?\"<>|]+", ".", text)
    text = re.sub(r"\.{2,}", ".", text)
    return text.strip(".")


def is_windows_reserved(name: str) -> bool:
    stem = name.split(".", 1)[0].upper()
    if stem in {"CON", "PRN", "AUX", "NUL"}:
        return True
    return bool(re.fullmatch(r"(?:COM|LPT)[1-9]", stem))


# §4 categories are fixed per media type.  ``special`` covers Season 0 of a
# series, so it stays in the category of its parent series.
CATEGORY_BY_MEDIA_TYPE = {
    "movie": {"Movies"},
    "anime_movie": {"Anime Movies"},
    "tv": {"TV Shows"},
    "anime": {"Anime"},
    "special": {"Anime", "TV Shows"},
    "documentary": {"Documentaries"},
    "music": {"Music"},
}

YEAR_SUFFIX_RE = re.compile(
    r"^(?P<title>.+?) \((?P<year>\d{4})\)(?: - (?P<version>.+))?$"
)


def check_windows_segment(segment: str) -> list:
    """Return naming problems for one target or directory segment.

    Shared by context validation and plan review so an invalid Agent-provided
    name fails before a recipe is disabled.
    """

    problems = []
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
    if is_windows_reserved(segment):
        problems.append("segment is a Windows reserved device name: %s" % segment)
    if len(segment) > 255:
        problems.append("segment is longer than 255 characters")
    return problems


def normalize_title_for_filename(value: str) -> str:
    """Apply the §12.2 title rules shared by recipes, context, and review."""

    text = str(value or "").strip()
    text = re.sub(r"\s+", ".", text)
    text = re.sub(r"[/:;,]+", ".", text)
    text = re.sub(r'[<>"\\|?*]+', "", text)
    text = re.sub(r"[\x00-\x1f\x7f]+", "", text)
    text = re.sub(r"\.{2,}", ".", text)
    return text.strip(".")
