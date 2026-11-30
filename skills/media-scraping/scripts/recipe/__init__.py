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
