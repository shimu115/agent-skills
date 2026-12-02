# Recipe Template

recipe 是 `<workspace>/recipes/` 下的纯 Python 文件，只把 context 转成命名计划；它不读写媒体文件，也不创建硬链接。完整命令见 [`recipe-tool.md`](recipe-tool.md)。

## 契约

```python
API_VERSION = 1

def build_plan(context):
    return {
        "items": [
            {"source_id": "s1", "target": "Anime/Show (2024)/Season 1/Show.2024.S01E01.1080p.x264_FLAC-Group.mkv"},
        ]
    }
```

- `API_VERSION` 必须恰好赋值一次，值为整数 `1`。
- `build_plan(context)` 必须恰好定义一次，只接受一个位置参数。
- 返回 `items`，每个 context source 恰好出现一次；`target` 是相对路径，用 `/` 分隔。
- 只允许 `__future__`、`re`、`math`、`unicodedata`、`json`、`string`、`itertools`、`functools`、`collections`、`typing`、`datetime`、`decimal`、`fractions`、`textwrap`、`html` 这些标准库导入。
- 禁止 `open`、`eval`、`exec`、`getattr`、`os`、`pathlib`、`shutil`、`subprocess`、`socket`、`urllib`、`ctypes`、dunder 属性等；注册和执行阶段都会拦截。
- 不要试图“修正”源文件、创建目录、移动字幕；分类/入库文件操作由 `recipe_tool.py` 在 review 之后执行（`backup/` 按 §23.4 先由 Agent 处理）。

## 完整模板

```python
API_VERSION = 1

EPISODIC = ("tv", "anime", "special")


def _directory(context, unit):
    series = context["series"]
    parts = [context["category"]]
    if context["media_type"] not in EPISODIC and series["collection_dir"]:
        parts.append(series["collection_dir"])
    parts.append(series["folder_name"])
    if context["media_type"] in EPISODIC:
        parts.append("Season %d" % unit["season"])
    return "/".join(parts)


def _media_directory(context):
    series = context["series"]
    parts = [context["category"]]
    if context["media_type"] not in EPISODIC and series["collection_dir"]:
        parts.append(series["collection_dir"])
    parts.append(series["folder_name"])
    return "/".join(parts)


def _stem(context, unit):
    if context["media_type"] in EPISODIC:
        stem = "%s.%d.S%02dE%02d.%s.%s_%s" % (
            unit["filename_title"],
            unit["year"],
            unit["season"],
            unit["episode"],
            unit["resolution"],
            unit["video_codec"],
            unit["audio_codec"],
        )
    elif unit["version"] is not None:
        # 多版本电影：文件名前缀必须与父目录逐字符一致。
        return context["series"]["folder_name"]
    else:
        stem = "%s.%d.%s.%s_%s" % (
            unit["filename_title"],
            unit["year"],
            unit["resolution"],
            unit["video_codec"],
            unit["audio_codec"],
        )
    if unit["filename_release_group"]:
        stem += "-" + unit["filename_release_group"]
    return stem


def build_plan(context):
    units = context["units"]
    video_targets = {}

    for source in context["sources"]:
        if source["role"] != "video":
            continue
        unit = units[source["unit"]]
        target = _directory(context, unit) + "/" + _stem(context, unit) + source["extension"]
        video_targets[source["id"]] = target

    items = []
    for source in context["sources"]:
        role = source["role"]
        unit = units[source["unit"]] if source["unit"] is not None else None
        if role == "video":
            target = video_targets[source["id"]]
        elif role in ("subtitle", "danmaku"):
            video_id = source["video_source_id"]
            if video_id not in video_targets:
                raise ValueError("missing video target for %s" % source["id"])
            video_target = video_targets[video_id]
            directory, video_name = video_target.rsplit("/", 1)
            video_source = next(
                item for item in context["sources"] if item["id"] == video_id
            )
            video_stem = video_name[: -len(video_source["extension"])]
            if role == "subtitle":
                target = "%s/%s.%s%s" % (
                    directory, video_stem, source["language"], source["extension"]
                )
            else:
                target = "%s/%s.danmu%s" % (directory, video_stem, source["extension"])
        elif role == "artwork":
            directory = _directory(context, unit) if unit is not None else _media_directory(context)
            target = directory + "/" + source["artwork_kind"]
        else:
            raise ValueError("unsupported role: %s" % role)
        items.append({"source_id": source["id"], "target": target})
    return {"items": items}
```

说明：

- subtitle/弹幕的 `video_stem` 必须从所属视频的扩展名截断，而不是从字幕扩展名截断；上面的模板通过 `video_source["extension"]` 取视频扩展名。
- `filename_title` 必须是 Agent 按 §12.2 预先规范化后的标题（空格、斜杠、冒号、分号、逗号等已处理）。review 会按同一规则再规范化一次后逐字符比较。
- `filename_release_group` 是注册表/context 生成时把空格转成 `.` 的结果；直接用它，不要再用原始 `release_group` 拼文件名。
- `series.folder_name` 是最终目录名（中文优先），不是 TMDB 原始标题；`collection_dir` 只用于电影系列。
- 多版本电影：`series.folder_name` 必须以 ` - <version>` 结尾；review 会检查，且目标文件主名必须与目录名逐字符一致。

## context 示例

```json
{
  "schema": "media-scraping-recipe-context/v1",
  "run_id": "20261130-120000",
  "workspace": "F:\\MediaWork",
  "mode": "ingest",
  "media_type": "anime",
  "category": "Anime",
  "release_group": "SubsPlease",
  "series_key": "tmdb:12345",
  "library_root": "F:\\MediaLibrary",
  "series": {
    "folder_name": "乱马½ (2024)",
    "year": 2024,
    "collection_dir": null
  },
  "units": [
    {
      "season": 1,
      "episode": 1,
      "filename_title": "Ranma½",
      "year": 2024,
      "resolution": "1080p",
      "video_codec": "x264",
      "audio_codec": "FLAC",
      "release_group": "SubsPlease"
    }
  ],
  "sources": [
    {
      "id": "s1",
      "path": "F:\\Downloads\\[SubsPlease] Ranma - 01 [1080p][x264_FLAC].mkv",
      "role": "video",
      "unit": 0
    },
    {
      "id": "s2",
      "path": "F:\\Downloads\\[SubsPlease] Ranma - 01 [1080p][x264_FLAC].zh-Hans.ass",
      "role": "subtitle",
      "unit": 0,
      "language": "zh-Hans",
      "video_source_id": "s1"
    },
    {
      "id": "s3",
      "path": "F:\\Downloads\\[SubsPlease] Ranma - 01 [1080p][x264_FLAC].danmu.ass",
      "role": "danmaku",
      "unit": 0,
      "video_source_id": "s1"
    },
    {
      "id": "s4",
      "path": "F:\\Downloads\\poster.jpg",
      "role": "artwork",
      "unit": null,
      "artwork_kind": "poster.jpg"
    }
  ]
}
```

最小 context 可以省略 `name`、`extension`、`size`、`mtime_ns`、`ino`、`dev`；工具会从实际文件补齐并保存快照。`name` 如果提供必须等于 basename；`extension` 如果提供必须等于实际扩展名（小写）。

字段说明：

| 字段 | 说明 |
| --- | --- |
| `run_id` | `YYYYMMDD-HHmmss`；同时决定 `tmp/<run_id>/` |
| `workspace` | 必须等于命令的工作区 |
| `source_root` | 可选，源目录绝对路径；写入 `scrape_series.source_root`，供 `sync` 扫描 |
| `mode` | `ingest` 或 `in_place` |
| `library_root` | `ingest` 必填且目录存在；`in_place` 必须为 `null` |
| `media_type` | `movie` / `tv` / `anime` / `anime_movie` / `special` / `documentary` / `music` |
| `category` | `Movies` / `Anime Movies` / `TV Shows` / `Anime` / `Documentaries` / `Music`；必须与 `media_type` 对应（`special` 允许 `Anime` 或 `TV Shows`）。配置了 `config.json` 的 `categories` 时可写映射后的目录名 |
| `release_group` | 原始发布组文本，可为空 |
| `series_key` | 可选；建议用 `tmdb:<id>`，用于避免同名作品误匹配 |
| `series.folder_name` | 最终系列/电影目录名；中文优先；必须是 `标题 (年份)`，多版本电影为 `标题 (年份) - 版本`，年份与 `series.year` 一致 |
| `series.collection_dir` | 电影系列目录名，可为 `null`；剧集必须为 `null` |
| `units[].filename_title` | 文件名标题，必须已按 §12.2 规范化（否则 `find`/`plan` 直接报错） |
| `units[].version` | 仅电影多版本使用；目录名必须以 ` - <version>` 结尾 |
| `sources[].id` | `[A-Za-z0-9_-]{1,64}`，稳定且唯一 |
| `sources[].role` | `video` / `subtitle` / `danmaku` / `artwork` |
| `sources[].unit` | 关联 `units` 下标；`artwork` 必须为 `null` |
| `sources[].video_source_id` | 字幕/弹幕必填，指向 `role=video` 的 source |
| `sources[].language` | 字幕语言后缀，如 `zh-Hans`、`zh-Hant`、`en`；`subtitle` 必填 |
| `sources[].artwork_kind` | `poster.jpg` / `fanart.jpg` / `banner.jpg` / `folder.jpg` / `clearlogo.png` |

## 布局匹配

`register --match-pattern` 的正则会用每个源 basename 做 `search`；**所有**源都必须命中至少一个正则。示例：

```sh
--match-pattern '^\[SubsPlease\]' \
--match-pattern '^poster\.jpg$'
```

| 发布布局 | 建议 pattern |
| --- | --- |
| `[SubsPlease] Ranma - 01 [1080p][x264_FLAC].mkv` | `^\[SubsPlease\]` |
| `[VCB-Studio] Fate Zero [01][Ma10p_1080p][x265_flac].mkv` | `^\[VCB-Studio\]` |
| `[ANi] Show - 01 [1080P][Baha][WEB-DL][AAC AVC]` | `^\[ANi\]` |
| 固定图片名 | `^poster\.jpg$`、`^fanart\.jpg$` |

规则：

- 发布组、媒体类型、布局任一变化都应新建 recipe；不要把 pattern 放宽到能匹配两种布局。
- 同一 `series_key` 下多季/多集可复用同一 recipe；recipe 从 `units` 生成每集目标。
- 同一发布组有两套布局时，用不同 `recipe_key` 和更精确的 pattern；`find` 返回 `ambiguous` 时不要自动选。
- 空发布组只匹配空发布组；不要用 `^.*$` 覆盖所有文件，否则容易和多个 recipe 冲突。

## 多版本电影示例

```json
{
  "media_type": "movie",
  "category": "Movies",
  "series": {
    "folder_name": "Interstellar (2014) - IMAX",
    "year": 2014,
    "collection_dir": null
  },
  "units": [
    {
      "filename_title": "Interstellar",
      "year": 2014,
      "resolution": "2160p",
      "video_codec": "x265",
      "audio_codec": "TrueHD",
      "release_group": "Group",
      "version": "IMAX"
    }
  ],
  "sources": [
    {"id": "s1", "path": "F:\\Downloads\\Interstellar.IMAX.mkv", "role": "video", "unit": 0}
  ]
}
```

目标：`Movies/Interstellar (2014) - IMAX/Interstellar (2014) - IMAX.mkv`。目录名与文件主名逐字符一致；这是 §11 的唯一例外。

## Agent review 清单

确定性 review 通过后，Agent 还必须逐项核对：

- 每个 source 的 target 是否对应正确作品、季、集；`SxxExx` 是否与 TMDB/Jellyfin 一致。
- `title` / `year` 是否来自 Jellyfin/TMDB，而不是从文件名猜的。
- 字幕是否属于对应视频、语言后缀是否正确；弹幕是否唯一对应一个视频。
- 海报等图片是否放在正确目录、文件名是否为 §10 允许的固定名。
- 发布组是否来自源文件名且没有臆造；`filename_release_group` 是否与最终名字一致。
- 多作品同名、OVA、剧场版、SP、跨季连续编号是否存在歧义。

任何一项无法确认：不要 `apply`，用 `reject --reason` 标记并停止。Agent 不得用“看起来差不多”通过。
