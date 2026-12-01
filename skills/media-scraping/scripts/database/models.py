"""SQLAlchemy Core table definitions for the media-scraping log database.

``scrape_runs`` / ``scrape_items`` keep the v1 event log.  Schema v2 adds
``scrape_series`` (tracked works) and ``scrape_artifacts`` (current state of
each episode artifact), plus nullable columns on ``scrape_items`` so one
event can be linked to a series/episode/recipe without parsing paths.

Existing v1 databases are upgraded in place: new tables are created and the
new nullable columns are added with ``ALTER TABLE``.
"""

from __future__ import annotations

from sqlalchemy import (
    Column,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    inspect as sa_inspect,
    text,
)

SCHEMA_VERSION = 2

# SQLite databases created by scrape_log.py 1.9 used TEXT for every string
# column.  Keep that physical type on SQLite while using bounded VARCHAR
# columns on MySQL/PostgreSQL (MySQL cannot use TEXT as an unbounded key).
RUN_KEY_TYPE = String(64).with_variant(Text(), "sqlite")
TIMESTAMP_TYPE = String(19).with_variant(Text(), "sqlite")

metadata = MetaData()

scrape_runs = Table(
    "scrape_runs",
    metadata,
    Column("run_id", RUN_KEY_TYPE, primary_key=True),
    Column("started_at", TIMESTAMP_TYPE, nullable=False),
    Column("finished_at", TIMESTAMP_TYPE, nullable=True),
    Column("workspace", Text, nullable=False),
    Column("mode", RUN_KEY_TYPE, nullable=False),
    Column("library_path", Text, nullable=True),
    Column("summary_added", Integer, nullable=False, server_default=text("0")),
    Column("summary_skipped", Integer, nullable=False, server_default=text("0")),
    Column(
        "summary_needs_review", Integer, nullable=False, server_default=text("0")
    ),
    Column("summary_errors", Integer, nullable=False, server_default=text("0")),
    # v2: links removed because their source disappeared (prune).
    Column("summary_removed", Integer, nullable=False, server_default=text("0")),
    mysql_engine="InnoDB",
    mysql_charset="utf8mb4",
)

scrape_items = Table(
    "scrape_items",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", RUN_KEY_TYPE, ForeignKey("scrape_runs.run_id"), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("action", RUN_KEY_TYPE, nullable=False),
    Column("media_type", RUN_KEY_TYPE, nullable=True),
    # v2: series/episode identity and the recipe that produced the event.
    Column("series_key", RUN_KEY_TYPE, nullable=True),
    Column("season", Integer, nullable=True),
    Column("episode", Integer, nullable=True),
    Column("role", RUN_KEY_TYPE, nullable=True),
    Column("language", RUN_KEY_TYPE, nullable=True),
    Column("variant", RUN_KEY_TYPE, nullable=True),
    Column("plan_id", RUN_KEY_TYPE, nullable=True),
    Column("recipe_id", Integer, nullable=True),
    Column("recipe_key", RUN_KEY_TYPE, nullable=True),
    Column("recipe_version", Integer, nullable=True),
    Column("script_sha256", RUN_KEY_TYPE, nullable=True),
    Column("artifact_id", Integer, nullable=True),
    Column("source_path", Text, nullable=True),
    Column("target_path", Text, nullable=True),
    Column("status", RUN_KEY_TYPE, nullable=False),
    Column("note", Text, nullable=True),
    Column("created_at", TIMESTAMP_TYPE, nullable=False),
    UniqueConstraint("run_id", "seq", name="uq_scrape_items_run_seq"),
    sqlite_autoincrement=True,
    mysql_engine="InnoDB",
    mysql_charset="utf8mb4",
)

scrape_items_run_id_idx = Index("idx_scrape_items_run_id", scrape_items.c.run_id)

# --- schema v2 -----------------------------------------------------------------

scrape_series = Table(
    "scrape_series",
    metadata,
    Column("series_key", RUN_KEY_TYPE, primary_key=True),
    Column("title", Text, nullable=False),
    Column("original_title", Text, nullable=True),
    Column("year", Integer, nullable=True),
    Column("media_type", RUN_KEY_TYPE, nullable=False),
    Column("category", RUN_KEY_TYPE, nullable=False),
    Column("library_dir", Text, nullable=False),
    Column("source_root", Text, nullable=True),
    Column("release_group", Text, nullable=True),
    Column("active_recipe_id", Integer, nullable=True),
    Column("airing_status", RUN_KEY_TYPE, nullable=False, server_default="airing"),
    Column("last_checked_at", TIMESTAMP_TYPE, nullable=True),
    Column("created_at", TIMESTAMP_TYPE, nullable=False),
    Column("updated_at", TIMESTAMP_TYPE, nullable=False),
    mysql_engine="InnoDB",
    mysql_charset="utf8mb4",
)

scrape_series_status_idx = Index(
    "idx_scrape_series_status", scrape_series.c.airing_status
)

scrape_artifacts = Table(
    "scrape_artifacts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column(
        "series_key",
        RUN_KEY_TYPE,
        ForeignKey("scrape_series.series_key"),
        nullable=False,
    ),
    # 0/0 is the sentinel for movies and series-level assets.
    Column("season", Integer, nullable=False, server_default="0"),
    Column("episode", Integer, nullable=False, server_default="0"),
    Column("role", RUN_KEY_TYPE, nullable=False),
    # Empty string, not NULL: SQLite UNIQUE treats NULLs as distinct.
    Column("language", RUN_KEY_TYPE, nullable=False, server_default=""),
    Column("variant", RUN_KEY_TYPE, nullable=False, server_default=""),
    Column("status", RUN_KEY_TYPE, nullable=False),
    Column("source_path", Text, nullable=True),
    Column("target_path", Text, nullable=True),
    Column("source_label", Text, nullable=True),
    Column("size", Integer, nullable=True),
    Column("ino", Integer, nullable=True),
    Column("dev", Integer, nullable=True),
    Column("recipe_id", Integer, nullable=True),
    Column("recipe_key", RUN_KEY_TYPE, nullable=True),
    Column("recipe_version", Integer, nullable=True),
    Column("script_sha256", RUN_KEY_TYPE, nullable=True),
    Column("run_id", RUN_KEY_TYPE, nullable=True),
    Column("updated_at", TIMESTAMP_TYPE, nullable=False),
    UniqueConstraint(
        "series_key",
        "season",
        "episode",
        "role",
        "language",
        "variant",
        name="uq_scrape_artifacts_identity",
    ),
    sqlite_autoincrement=True,
    mysql_engine="InnoDB",
    mysql_charset="utf8mb4",
)

scrape_artifacts_series_ep_idx = Index(
    "idx_scrape_artifacts_series_ep",
    scrape_artifacts.c.series_key,
    scrape_artifacts.c.season,
    scrape_artifacts.c.episode,
)
scrape_artifacts_status_idx = Index(
    "idx_scrape_artifacts_status", scrape_artifacts.c.status
)

ITEM_V2_COLUMNS = (
    "series_key",
    "season",
    "episode",
    "role",
    "language",
    "variant",
    "plan_id",
    "recipe_id",
    "recipe_key",
    "recipe_version",
    "script_sha256",
    "artifact_id",
)

RUN_V2_COLUMNS = ("summary_removed",)


def _add_missing_columns(engine, table: Table, names) -> None:
    inspector = sa_inspect(engine)
    existing = {column["name"] for column in inspector.get_columns(table.name)}
    for name in names:
        if name in existing:
            continue
        column = table.c[name]
        type_sql = column.type.compile(dialect=engine.dialect)
        default_sql = ""
        if column.server_default is not None:
            argument = column.server_default.arg
            default_sql = " DEFAULT %s" % (
                argument.text if hasattr(argument, "text") else argument
            )
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE %s ADD COLUMN %s %s%s"
                % (table.name, name, type_sql, default_sql)
            )


def create_schema(engine) -> None:
    """Create missing tables/columns; existing v1 data stays readable."""
    metadata.create_all(engine)
    _add_missing_columns(engine, scrape_runs, RUN_V2_COLUMNS)
    _add_missing_columns(engine, scrape_items, ITEM_V2_COLUMNS)
    if engine.dialect.name == "sqlite":
        with engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA user_version = %d" % SCHEMA_VERSION)
