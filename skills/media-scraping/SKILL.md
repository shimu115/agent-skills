---
name: media-scraping
description: 整理、重命名、入库媒体库文件时使用。统一 Movies / TV Shows / Anime / Anime Movies 目录结构，剧集文件采用「英文标题.年份.SxxExx.分辨率.视频编码_音频编码-发布组.扩展名」、电影文件采用「英文标题.年份.分辨率.视频编码_音频编码-发布组.扩展名」的发布组风格命名（电影不含 SxxExx；同一 TMDB collection 的多部电影归入「系列名（系列）」文件夹；弹幕文件按「视频完整主名.danmu.ass / .danmu.xml」命名），以 Jellyfin 已刮削元数据和 TMDB 为标准（目录名中文标题优先 zh-CN），通过硬链接 hard link 入库，禁止复制、移动、删除原始文件。适用于 Jellyfin 刮削、动漫季集编号整理、字幕与海报重命名、Bangumi 插件兼容等场景。
---

# Media Scraping Specification

Version: 1.16

> 变更记录：1.16（2026-12-02）新增 `recipe_tool.py replace`：用新源整组替换某部剧的媒体库硬链接；流程为 plan → review → apply → verify → promote → 按集身份 unlink 旧链接，源文件永不删除；旧链接路径与 `note=replace` 写入 `scrape_items`，artifacts 更新为新源。1.15（2026-12-02）新增可选 `context.source_root`（源目录）与 `recipe_tool.py sync`：扫描 source_root 统计源文件、校验当前 recipe 状态/脚本 hash、更新 `scrape_series.last_checked_at`；只读源与 recipe，不动媒体文件；`verify`/`promote` 会把 source_root 写入剧集行。1.14（2026-12-01）日志库升级到 schema v2：新增 `scrape_series` / `scrape_artifacts` 记录每集视频、字幕、弹幕、图片的当前状态与所用 recipe；`scrape_items` 增加剧集/角色/语言/plan/recipe 列；`recipe_tool.py` 在 `verify`/`promote` 成功后自动写日志；新增 `scrape_log.py coverage` 与 `recipe_tool.py prune`（源文件缺失时清理媒体库硬链接，带阈值保护）；`data/recipes.db` 不变，旧 v1 日志库原地升级。1.13（2026-12-01）收紧 recipe context 校验，避免 Agent 输入错误被误判为 recipe 错误而禁用配方：`category` 必须与 `media_type` 对应；`series.folder_name` 必须为 `标题 (年份)`（多版本电影为 `标题 (年份) - 版本`），且与 `series.year`、`units[].year` 一致；`filename_title` 必须已按 §12.2 规范化；`subtitle` 必须提供 `language`；`artwork` 的 `unit` 必须为 `null`；`collection_dir` 只允许电影分类；目录名按 Windows 段规则校验（保留字符、设备名、长度）。这些错误在 `find`/`plan` 阶段直接报 `ERROR`，不再禁用 recipe；新增 `config.json` 的 `categories` 映射，可把第 4 节分类映射到已有目录（如 `Anime`→`动漫`）。1.12（2026-11-30）新增本地命名配方（recipe）注册表与受控执行：`recipes/` 保存纯计划脚本，`data/recipes.db` 按发布组、媒体类型和源文件布局匹配并复用；`scripts/recipe_tool.py` 提供 `register` / `find` / `plan` / `review` / `apply` / `verify` / `promote` / `reject` / `plans`，依次完成硬链接和 staging→媒体库移动；确定性 review 与 Agent 语义 review 均通过才允许 apply，不增加人工审批步骤；recipe 不能操作文件，源文件永不被移动/复制/删除；日志 schema v1 不变。1.11（2026-11-26）新增数据库查询命令 `runs` / `items`：运行记录与操作记录分页查询，支持 `--run-id` / `--since` / `--until` / `--status` / `--media-type` 过滤，统一输出 `media-scraping-query/v1` JSON；`scripts/database/repository.py` 增加可复用查询接口；查询只读，不建表、不修改日志和 `config.json`。1.10（2026-11-26）数据库层改为 SQLAlchemy Core，`migrate` 支持 SQLite / MySQL / PostgreSQL；新增 `scripts/database/`（连接、表结构、仓储、迁移）与 `scripts/database/requirements.txt`，后者是本 skill 唯一的依赖例外，仅 `migrate` 需要；Markdown 日志格式与迁移兼容性不变。1.9（2026-11-26）日志脚本改为随 skill 安装的 `scripts/scrape_log.py`，直接执行，不再从 `references/scrape-log-tool.md` 提取；参考文档只保留用法。1.8（2026-11-26）新增 `references/scrape-log-tool.md`：`init` / `add` / `finish` / `validate` 按模板生成日志，`migrate` 将 v1 md 迁移到 SQLite（生成 SQL、事务导入、行数校验、归档、可选原子更新 `config.json`）；`finished_at` 运行中允许为 `null`，空 `note` 迁移为 `NULL`。1.7（2026-11-26）新增标准 Markdown 日志模板 `references/scrape-log-template.md`（YAML frontmatter + 固定 Records 表），md→SQL 只迁移符合模板的日志；旧格式日志不自动迁移，需先归一化。1.6（2026-11-26）新增固定工作区与首次运行设置（`config.json`）、刮削日志存储（Markdown / 数据库，默认 SQLite）、md 日志迁移为 SQL、入库与不入库两种流程（`tmp/` 中转、`backup/` 硬链接备份）。规范内容以本文为准，修改规范时同步更新此处。

---

# 1. Purpose

本文档用于规范 Agent（Claude Code、Codex、Gemini CLI 等）整理媒体库的行为。

目标：

- 统一整个媒体库目录结构
- 保证 Jellyfin 能够稳定刮削
- 保证与 TMDB 数据一致
- 兼容 Bangumi 插件
- 最大程度降低误识别风险

Agent 必须严格遵循本文档，不允许自行发挥。

---

# 2. Scope

本规范适用于：

- Movies
- TV Shows
- Anime
- Anime Movies
- Specials
- Subtitles
- Danmaku
- Artwork

---

# 3. General Principles

## 3.1 Naming Standard

所有目录及文件命名均以 TMDB 为标准。

目录名使用 TMDB 标题（中文标题优先，见第 21 节「中文标题规则」）。

剧集与电影文件名中的 `${title}` 字段例外：使用 TMDB 英文标题（en-US），字段规则见第 12 节。

不得以：

- 豆瓣
- IMDb
- Bangumi
- AniDB
- 文件名

作为命名依据。

---

## 3.2 Metadata Priority

媒体信息优先级：

1. Jellyfin 已刮削元数据（最高优先级）
2. TMDB
3. Bangumi（仅补充动漫元数据）
4. AniDB（可选）

发生冲突时：

始终使用优先级更高的数据。

---

## 3.3 No Guessing

Agent 不允许：

- 猜测番剧名称
- 猜测年份
- 猜测 Season
- 猜测 Episode

若无法唯一确定：

停止处理。

输出：

```

Needs Manual Review

```

---

# 4. Directory Layout

```
Media/
├── Movies/
├── Anime Movies/
├── TV Shows/
├── Anime/
├── Documentaries/
└── Music/
```

Agent 不允许创建新的媒体分类。

入库模式下，该结构位于 `config.json` 的 `jellyfin_library` 根目录；不入库模式下，该结构位于工作区根目录（第 23 节）。

已有媒体库使用其他目录名时，可在 `config.json` 的 `categories` 中把第 4 节的分类映射到实际目录（如 `"Anime": "动漫"`）；recipe context、review 与 target 均使用映射后的目录名，逻辑分类不变。

---

# 5. Movie Rules

目录：

```
Movie Title (Year)
```

视频：

```
${title}.${year}.${resolution}.${videoCodec}_${audioCodec}-${releaseGroup}.${extension}
```

其中 `${title}` 使用 TMDB 英文标题，空格等转 `.`。字段规则见第 12 节。

例如：

```
Movies/
└── Interstellar (2014)
    ├── Interstellar.2014.2160p.x265_FLAC-SubsPlease.mkv
    ├── poster.jpg
    └── fanart.jpg
```

## 5.1 Movie Series / Franchise Grouping

同一 TMDB collection（`belongs_to_collection.id` 相同）的电影（适用于 Movies / Anime Movies 等电影分类），若本次整理包含 ≥2 部，或目标分类目录下已存在对应系列文件夹，则归入同一个系列文件夹。系列文件夹直接放在分类目录下：

```
Movies/
└── 命运之夜——天之杯（系列）
    ├── 命运之夜——天之杯Ⅰ：恶兆之花 (2017)/
    │   └── Fate.stay.night.Heaven's.Feel.I.presage.flower.2017.1080p.x265_FLAC-VCB-Studio.mkv
    ├── 命运之夜——天之杯Ⅱ：迷失之蝶 (2019)/
    │   └── Fate.stay.night.Heaven's.Feel.II.lost.butterfly.2019.1080p.x265_FLAC-VCB-Studio.mkv
    └── 命运之夜——天之杯Ⅲ：春之歌 (2020)/
        └── Fate.stay.night.Heaven's.Feel.III.spring.song.2020.1080p.x265_FLAC-VCB-Studio.mkv
```

规则：

- 系列文件夹名 = TMDB collection 的 zh-CN 名称 + `（系列）`；无 zh-CN 名称时按第 21 节「中文标题规则」回退。名称已含 `（系列）` 时不重复追加；Windows 非法字符用全角符号替代（如 `:`→`：`、`/`→`／`）。
- 若分类目录下已存在同一 collection 的系列文件夹（可由其中的电影 NFO/TMDB ID 确认），沿用现有文件夹名，不新建重复文件夹；名称与 TMDB 当前名称不一致时输出提示，不擅自重命名。
- 系列文件夹只是容器：不得在其中放置视频、字幕、图片或 nfo；所有媒体文件仍在各自的电影文件夹内。
- 系列文件夹内的每部电影仍按第 5 节的 `Movie Title (Year)/` 与第 12.4 节的文件名格式。
- 本次整理只有 1 部同 collection 电影且没有既有系列文件夹时，保持散放，不创建系列文件夹；若系列文件夹已存在，则放入该系列文件夹。
- 已入库的散放影片不自动移入系列文件夹。需要把既有散放影片与新片一起归组时，输出建议，待用户显式要求后按第 22.4 节修正存量。
- 无法从 TMDB collection 唯一确定系列归属时，停止并输出 `Needs Manual Review`；用户显式指定系列名称的，以用户指定为准。
- 系列文件夹只负责文件组织；Jellyfin 的合集展示仍由 TMDB collection 元数据生成（媒体库的合集 / Group movies into collections 设置），系列文件夹本身不创建 Jellyfin Collection。

---

# 6. TV Rules

目录：

```
Series Title (Year)
```

Season：

```
Season 1
Season 2
```

Episode：

```
${title}.${year}.S${season}E${episode}.${resolution}.${videoCodec}_${audioCodec}-${releaseGroup}.${extension}
```

其中 `${title}` 使用 TMDB 英文标题，空格转 `.`。完整字段规则见第 12 节。

例如：

```
Breaking Bad (2008)
└── Season 1
    ├── Breaking.Bad.2008.S01E01.1080p.x265_FLAC-SubsPlease.mkv
```

---

# 7. Anime Rules

动漫按照 TMDB TV 数据整理。

例如：

```
Anime/
└── 乱马½ (2024)
    └── Season 1
        ├── Ranma½.2024.S01E01.1080p.x264_FLAC-SubsPlease.mkv
```

不得使用：

```
Ranma

乱马

Ranma 2024

【喵萌奶茶屋】
```

作为目录名。

---

# 8. Specials

Specials：

```
Season 0
```

剧集：

```
S00E01
```

例如：

```
Season 0
└── Ranma½.2024.S00E01.1080p.x264_FLAC-SubsPlease.mkv
```

---

# 9. Subtitle Rules

普通字幕必须与视频同名：字幕文件 = 视频文件完整主名 + 语言后缀。

弹幕文件使用 `.danmu` 标记，不按语言后缀处理，见第 9.1 节。

例如：

```
Fate.Zero.2011.S01E01.1080p.x265_FLAC-VCB-Studio.mkv

Fate.Zero.2011.S01E01.1080p.x265_FLAC-VCB-Studio.zh.ass

Fate.Zero.2011.S01E01.1080p.x265_FLAC-VCB-Studio.zh-Hans.ass

Fate.Zero.2011.S01E01.1080p.x265_FLAC-VCB-Studio.en.ass
```

Agent 不允许修改字幕内容。

## 9.1 Danmaku Rules

弹幕文件必须与对应视频使用相同的完整主名，并在扩展名前加 `.danmu`：

```
<视频完整主名>.danmu.<extension>
```

例如：

```
视频：Lucky.Star.2007.S01E01.1080p.x265_FLAC.mkv
字幕：Lucky.Star.2007.S01E01.1080p.x265_FLAC.zh-Hans.ass
弹幕：Lucky.Star.2007.S01E01.1080p.x265_FLAC.danmu.ass
      Lucky.Star.2007.S01E01.1080p.x265_FLAC.danmu.xml
```

电影同理（无 SxxExx）：

```
Interstellar.2014.2160p.x265_FLAC-SubsPlease.danmu.ass
Interstellar.2014.2160p.x265_FLAC-SubsPlease.danmu.xml
```

识别规则：

- 源文件名（不含扩展名）中带独立 `dm`、`danmu`、`danmaku`、`弹幕` 标记的 `.ass`/`.ssa`/`.xml` 文件，按弹幕处理。标记可与语言后缀相连，如 `dm-chs`、`dm-cht`、`danmu.chs`；识别时不区分大小写。
- `dm`/`danmu` 标记优先于普通字幕语言判断：`... .dm-chs.ass` 必须输出 `... .danmu.ass`，不得输出 `... .zh-Hans.ass`。
- 例如源文件 `Lucky Star. TV (2007) 01; BD_1080P_h265_flac.dm-chs.ass` / `.dm-chs.xml` 匹配到 `Lucky.Star.2007.S01E01.1080p.x265_FLAC.mkv` 后，输出 `Lucky.Star.2007.S01E01.1080p.x265_FLAC.danmu.ass` / `.danmu.xml`。
- `.xml` 仅当文件名带上述标记，或内容确为弹幕 XML（如 Bilibili `<i><d p="...">` 结构）时按弹幕处理；普通 NFO/元数据 XML 不得改名为 `.danmu.xml`。
- 输出扩展名保持原样并小写：`.ass`→`.danmu.ass`、`.xml`→`.danmu.xml`、`.ssa`→`.danmu.ssa`；不得在 XML/ASS 之间转换，不得合并、修改弹幕内容。
- 弹幕与视频放在同一目录，父目录结构与视频一致（含 Season、电影系列文件夹）。
- 同一视频的 `.danmu.ass` 与 `.danmu.xml` 可同时存在；这是两种格式，不是重复文件。
- 多个源文件映射到同一目标名（如同时有 `dm-chs` 和 `dm-cht`）时，不得覆盖：内容相同（或同一 inode）则保留一个，内容不同则停止并输出 `Needs Manual Review`，不得自行添加语言后缀。
- 其他格式（如 `.json`）如确认是弹幕，也按 `<视频完整主名>.danmu.<ext>` 命名并保留扩展名；无法确认时输出 `Needs Manual Review`。
- 无法唯一匹配视频的弹幕留在原处并记录（不入库模式同时保留在 `backup/<run_id>/`，入库模式保留在 `tmp/<run_id>/`），不得按集号猜测。
- 弹幕文件与视频一样通过硬链接入库（第 21.1 节），不得复制、移动或删除原始文件。

Jellyfin 说明：`.danmu.ass` 可能被 Jellyfin 的外挂字幕解析器当作字幕流（`danmu` 不是标准语言代码，通常会作为流标题），不影响视频匹配；`.danmu.xml` 不是 Jellyfin 原生字幕格式，需由支持弹幕的插件/客户端读取。两者都不要改名成普通字幕。

---

# 10. Artwork Rules

图片命名：

```
poster.jpg

fanart.jpg

banner.jpg

folder.jpg

clearlogo.png
```

若已有图片：

不得覆盖。

---

# 11. Multi-Version Rules

允许：

```
Movie (2024)

Movie (2024) - IMAX

Movie (2024) - Director's Cut
```

不得删除任何版本。

Jellyfin 通过「文件名前缀与父目录名逐字符一致」识别多版本电影。因此**多版本电影**仍使用 `Movie Title (Year) - Version.ext`（此为例外）；**单版本电影**按第 12.4 节的新格式命名。

---

# 12. Video Filename Format

## 12.1 Template

TV Shows / Anime / Specials 的每集视频文件名必须使用：

```
${title}.${year}.S${season}E${episode}.${resolution}.${videoCodec}_${audioCodec}-${releaseGroup}.${extension}
```

字段以 `.` 连接；`${videoCodec}` 与 `${audioCodec}` 之间用 `_`；`${releaseGroup}` 前用 `-`。

示例：

源文件：

```
[VCB-Studio] Fate Zero [01][Ma10p_1080p][x265_flac].mkv
```

重命名为：

```
Fate.Zero.2011.S01E01.1080p.x265_FLAC-VCB-Studio.mkv
```

`${title}` 使用 TMDB 英文标题（en-US）。若 TMDB 没有英文标题且原始标题不是拉丁文字，输出 `Needs Manual Review`，不得音译或猜测。

## 12.2 Field Rules

| 字段 | 来源 | 规则 |
| --- | --- | --- |
| `${title}` | TMDB 英文标题（TV 用 en-US `name`，电影用 en-US `title`） | 空格转 `.`；斜杠、冒号、分号、逗号转 `.`；移除 Windows/Jellyfin 保留字符（尖括号、引号、反斜杠、竖线、问号、星号）；合并连续 `.`；去掉首尾 `.`。保留拉丁字母、数字、连字符、撇号等合法字符 |
| `${year}` | TMDB 年份（TV 用 `first_air_date`，电影用 `release_date`） | 4 位数字；无法确定时输出 `Needs Manual Review` |
| `${season}` | TMDB Season 编号（仅剧集） | 至少补零到 2 位：`S01`、`S10` |
| `${episode}` | TMDB Episode 编号（仅剧集） | 至少补零到 2 位：`E01`、`E100`；季内/全程连续编号以 TMDB 实测为准 |
| `${resolution}` | 源文件名标签 + ffprobe 校验 | 优先采用源文件名中的 `2160p`/`1080p`/`720p`/`576p`/`480p` 标签，并用 ffprobe 宽高校验；无标签时按 ffprobe 判定（取宽、高维度中的较高档位）：宽≥3800 或高≥2000→`2160p`，高≥1300→`1440p`，宽≥1900 或高≥1000→`1080p`，宽≥1200 或高≥700→`720p`，高≥560→`576p`，高≥520→`540p`，高≥460→`480p`，其余→`${height}p`。宽银幕（如 1920×800）判为 `1080p`。源标签与实测明显冲突时输出 `Needs Manual Review` |
| `${videoCodec}` | ffprobe + 源文件名 | 以 ffprobe `codec_name` 判定编码族：`h264`→`x264`、`hevc`→`x265`、`av1`→`AV1`、`vp9`→`VP9`；源文件名显式给出 `x264`/`x265` 时沿用其写法。两者冲突时停止并输出 `Needs Manual Review` |
| `${audioCodec}` | ffprobe 默认音轨 | 规范为大写：`AAC`、`FLAC`、`DTS`、`AC3`、`EAC3`、`TrueHD`、`Opus`、`MP3` 等。多音轨时只取默认音轨（无默认标记则取第一条），不并列多个编码 |
| `${releaseGroup}` | 源文件名 | 优先取开头 `[发布组]`；否则取扩展名前最后一个 `-发布组` 标记。空格转 `.`。无法唯一确定时省略该字段及前面的 `-`，不得臆造 |
| `${extension}` | 源文件扩展名 | 小写，保持容器不变；不得转码或重封装 |

若 ffprobe 无法读取视频流或音频流信息，停止处理并输出 `ERROR`，不得用源文件名标签代替实测值。

## 12.3 Forbidden Content

除上述字段外，文件名不得包含：

- 发布媒介：`BluRay`、`BDRip`、`WEB-DL`、`WEBRip`、`HDTV`
- 动态范围：`HDR`、`SDR`、`HDR10`、`DV`
- 位深：`10bit`、`Ma10p`、`8bit`
- 音频布局：`5.1`、`7.1`、`Atmos`
- 语言/字幕标记：`内封字幕`、`双语`、`国语`、`CHS`、`CHT`
- 校验/体积：CRC、文件大小、`[xxxx MB]`
- 空格、保留字符（尖括号、冒号、引号、斜杠、反斜杠、竖线、问号、星号）、连续点、首尾点
- 除 `releaseGroup` 以外的来源/发布组标记

## 12.4 Movies

电影不使用 SxxExx 字段，文件名格式为：

```
${title}.${year}.${resolution}.${videoCodec}_${audioCodec}-${releaseGroup}.${extension}
```

示例：

源文件：

```
[SubsPlease] Interstellar (2014) [2160p][x265_flac].mkv
```

重命名为：

```
Interstellar.2014.2160p.x265_FLAC-SubsPlease.mkv
```

电影的 `${title}` 取 TMDB 英文标题（en-US `title`），`${year}` 取 `release_date` 年份；其余字段规则同 §12.2。

**多版本电影例外**：Jellyfin 要求多版本文件的文件名前缀与父目录名逐字符一致，因此同一电影存在 IMAX/导演剪辑版等多个版本时，仍使用第 11 节的 `Movie Title (Year) - Version.ext` 命名，否则 Jellyfin 会把它们识别为不同电影。单版本电影不受影响。

电影位于系列文件夹内时（第 5.1 节），父目录仍是各自的 `Movie Title (Year)/`，文件名格式不变。

## 12.5 Jellyfin Compatibility

Jellyfin 以 `SxxExx` 识别剧集；`SxxExx` 之后的 `${resolution}.${videoCodec}_${audioCodec}-${releaseGroup}` 会作为附加标签/版本信息处理，不影响剧集匹配。Jellyfin 以「标题 + 年份」识别电影，`${year}` 之后的字段同样不影响电影匹配。外部字幕必须复用完整的视频文件主名，语言后缀追加在最后。

弹幕文件 `.danmu.ass` / `.danmu.xml` 不影响视频匹配：`.danmu.ass` 可能作为外挂字幕流出现（`danmu` 不是标准语言代码，通常作为流标题）；`.danmu.xml` 不是 Jellyfin 原生字幕格式，需由弹幕插件/客户端读取。详见第 9.1 节。

多版本电影是唯一例外：Jellyfin 要求文件名前缀与父目录名逐字符一致，须按第 11 节处理。

本格式仅适用于新入库或显式要求修正存量的文件；已入库文件按第 22 节冻结。

---

# 13. Rename Workflow

每个媒体必须按以下步骤处理：

Step 0

读取工作区 `config.json`；首次运行按第 23.2 节完成设置。日志存储方式与入库模式以配置为准。

Step 1

识别媒体类型。

Step 2

查询 Jellyfin。

若 Jellyfin 已识别：

直接采用 Jellyfin 信息。

Step 3

若 Jellyfin 未识别：

查询 TMDB。

同时获取：

- TMDB 英文标题（en-US，用于文件名的 `${title}`）
- 年份
- Season / Episode 编号（电影不需要）

Step 4

若 TMDB 未识别：

对于动漫：

查询 Bangumi。

Step 5

使用 ffprobe 读取：

- 分辨率
- 视频编码
- 默认音轨编码

从源文件名识别发布组。

Step 6

若 Jellyfin/TMDB/Bangumi 仍无法唯一确定标题、年份、Season 或 Episode：

加入：

```
Needs Manual Review
```

停止处理，不得猜测，也不得用 recipe 绕过。

Step 7

按第 24 节与 `references/recipe-template.md` 生成 context，并先查本地 recipe 注册表：

```sh
python -B <skill>/scripts/recipe_tool.py find \
  --workspace "<workspace>" --context "<workspace>/data/context/<run_id>.json"
```

- `recommended`：复用该 recipe；先核对 recipe 版本和布局是否仍匹配。
- `none`：在 `<workspace>/recipes/` 编写新 recipe，按 §24 注册后再 `find`。
- `ambiguous`：收紧 match pattern 或由 Agent 显式核对；不得自动选第一个。
- `invalid`：脚本被改动或缺失；重新注册，hash 不一致的脚本不得执行。

recipe 只能返回命名计划，不能创建、移动、复制、删除任何文件。

Step 8

执行并复核计划：

```sh
python -B <skill>/scripts/recipe_tool.py plan \
  --workspace "<workspace>" --context "<workspace>/data/context/<run_id>.json" --recipe-id <id>
python -B <skill>/scripts/recipe_tool.py review \
  --workspace "<workspace>" --plan-id <plan_id>
```

`plan` 不创建任何媒体文件。`review` 失败时停止，不写最终位置；若 recipe 本身有错，修正脚本后用 `register --update` 重新注册。

确定性 review 通过后，Agent 还必须按 §15/§24 逐项核对源文件与目标名的语义映射。通过后：

```sh
python -B <skill>/scripts/recipe_tool.py apply \
  --workspace "<workspace>" --plan-id <plan_id> \
  --agent-reviewed --note "<核对说明>"
python -B <skill>/scripts/recipe_tool.py verify \
  --workspace "<workspace>" --plan-id <plan_id>
```

入库模式再执行 `promote`（§23.3）；不入库模式 `verify` 后结束（§23.4）。不得用 `mv`、`cp` 或手写 `os.link` 绕过 recipe 流程。

---

# 14. Rename Rules

允许：

- 创建目录
- 创建 Season
- 重命名工作区或媒体库中的硬链接
- 移动硬链接（仅工作区或媒体库中的链接）
- 移动字幕硬链接
- 移动弹幕硬链接
- 移动图片硬链接

禁止：

- 删除视频
- 删除字幕
- 删除弹幕
- 删除图片
- 转码
- 修改编码
- 修改字幕
- 修改弹幕 / 转换弹幕格式
- 删除 NFO

---

# 15. Validation Rules

在创建分类或 staging 硬链接之前，必须通过第 24 节的 recipe review gate：

✓ `find` 命中唯一 recipe，或已注册新 recipe；无 `ambiguous` / `invalid`

✓ recipe 状态不是 `disabled`，脚本 SHA-256 与注册表一致

✓ `plan` 的每个 source 恰好出现一次，target 数量与 context 一致

✓ 确定性 `review` 通过；无路径穿越、重复目标、模板偏差、禁止内容、目标冲突、跨文件系统

✓ Agent 已按第 12 节与第 24 节核对标题、年份、SxxExx、字幕/弹幕归属、发布组；核对说明已写入 `apply --note`

✓ 不确定项已停止并标记 `Needs Manual Review`，没有通过 `apply` 绕过

整理完成后检查：

✓ 目录符合规范

✓ Season 正确

✓ Episode 正确

✓ 剧集文件名符合第 12.1 节模板（英文标题、年份、SxxExx、分辨率、编码、发布组顺序正确）

✓ 电影文件名符合第 12.4 节模板（英文标题、年份、分辨率、编码、发布组顺序正确，无 SxxExx）

✓ 电影系列文件夹层级正确（`<系列名>（系列）/` 下为各电影文件夹，系列文件夹内无媒体文件）

✓ Jellyfin 能从剧集文件名解析出 SxxExx

✓ 字幕同名

✓ 弹幕文件按第 9.1 节命名（视频完整主名 + `.danmu.ass` / `.danmu.xml`）

✓ 图片命名正确

✓ `verify` 通过：所有 target 与源文件 `samefile`，源文件仍存在且快照未变

✓ 文件未丢失

✓ 文件数量一致

✓ 本次运行日志已按模板写入 `doc/<run_id>.md` 或数据库

✓ 不入库模式下 `backup/<run_id>/` 的备份硬链接已创建

✓ 入库模式下 `promote` 完成；冲突项保留在 staging 并记录，未覆盖

若失败：

停止处理。

---

# 16. Logging

Agent 必须输出：

```
Rename:

Old:

[VCB-Studio] Fate Zero [01][Ma10p_1080p][x265_flac].mkv

↓

New:

Anime/Fate Zero (2011)/Season 1/Fate.Zero.2011.S01E01.1080p.x265_FLAC-VCB-Studio.mkv
```

所有修改均需记录，并写入持久化日志：Markdown 文档或数据库。

日志存储方式由 `config.json` 的 `log_storage` 决定，首次运行时询问（16.1），之后不再重复询问。

## 16.1 Log Storage Selection

首次运行（`config.json` 不存在或缺少 `log_storage`）时，Agent 必须询问日志存储方式：

```
首次运行请选择日志存储方式：

1. Markdown 文档：日志写入 doc/ 目录，每次运行一个 .md 文件
2. 数据库：默认 SQLite，也可以使用其他数据库

请选择 1 或 2。
```

- 选择 Markdown：`log_storage` 写为 `markdown`。
- 选择数据库：继续询问数据库类型。
  - 用户明确指出数据库类型时，使用该类型。
  - 用户未指定（回答“数据库”“随便”等）：默认 SQLite。
  - SQLite 为独立数据库文件，固定存放在 `data/scraping-logs.db`（`data/` 不存在时创建），配置写为 `{"type": "sqlite", "path": "data/scraping-logs.db"}`。
  - MySQL / PostgreSQL：询问 host、port、database、user；数据库本身必须已存在，脚本只建表、不建数据库。密码不得写入 `config.json`，只从 `password_env` 指定的环境变量读取（省略时使用 `MEDIA_SCRAPING_DB_PASSWORD`）；未设置时提示用户先设置该环境变量，不得把密码写入日志或 SQL。
  - 数据库驱动由 `scripts/database/requirements.txt` 提供，仅 `migrate` 与查询命令（`runs` / `items`）需要安装；Markdown 日志与 `init` / `add` / `finish` / `validate` 不依赖它。
- 询问完成后写入 `config.json`（第 23.2 节），本次及后续运行均按此配置记录日志。用户未回答时停止，不得开始刮削。
- 用户显式要求修改存储方式时，按 16.4 迁移；未明确要求时不得切换。

兼容旧工作区：`config.json` 不存在或缺少 `log_storage`，但 `doc/` 下存在 `archive/` 之外的 `.md` 文件时，视为 Markdown 日志模式，补写 `config.json`（`log_storage: "markdown"`），不再询问日志存储方式；仅补问工作区与入库设置。若 `data/scraping-logs.db` 已存在，则视为 SQLite 日志模式，按同样方式补写配置。两者同时存在时停止，要求用户确认使用哪一种，不得自行选择。

日志写入失败（磁盘满、权限不足、数据库连接失败等）时停止处理并输出：

```
ERROR:
Failed to write scraping log.
```

不得在无日志的情况下继续刮削。

## 16.2 Markdown Log Format

Markdown 日志每次运行一个文件，必须严格使用 `references/scrape-log-template.md` 的结构：

```
doc/<run_id>.md
```

`doc/` 不存在时创建。`<run_id>` 为本次运行开始时间，格式 `YYYYMMDD-HHmmss`，例如 `20261126-153000`。

日志优先由本 skill 的 `scripts/scrape_log.py` 生成（用法见 `references/scrape-log-tool.md`）：

- 脚本随 skill 安装；按 skill 加载时给出的 base directory 或安装位置直接执行，不要复制到工作区。
- 运行开始执行 `init`，每个文件操作执行 `add`，结束执行 `finish`；迁移前用 `validate` 校验。
- 脚本需要 Python 3.8+；`init` / `add` / `finish` / `validate` 仅用标准库，`migrate` 与查询命令需要 SQLAlchemy 与目标数据库驱动（安装方式见 `references/scrape-log-tool.md`）。脚本缺失或 Python 不可用时按模板手写，并在结束前用 `validate` 校验（可在其他机器执行）。
- `init` 不覆盖已有日志；`add` / `finish` 原子写入；`finish` 同步 frontmatter 与 `## Summary`。

机器迁移只读取两部分：YAML frontmatter 与 `## Records` 表格。其余章节可自由书写，迁移时忽略。frontmatter 键名、Records 表头、列顺序和取值集合不得修改：

```markdown
---
log_schema: 'media-scraping-log/v1'
run_id: '20261126-153000'
started_at: '2026-11-26 15:30:00'
finished_at: '2026-11-26 15:32:10'
workspace: 'F:\MediaWork'
mode: 'in_place'
library: null
summary_added: 1
summary_skipped: 0
summary_needs_review: 1
summary_errors: 0
---

# Scrape Log: 20261126-153000

## Records

| seq | action | media_type | status | source_path | target_path | note |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | hardlink | tv | done | `D:\Downloads\Fate Zero\[VCB-Studio] Fate Zero [01][Ma10p_1080p][x265_flac].mkv` | `Anime/Fate Zero (2011)/Season 1/Fate.Zero.2011.S01E01.1080p.x265_FLAC-VCB-Studio.mkv` | |
| 2 | backup | tv | done | `D:\Downloads\Fate Zero\[VCB-Studio] Fate Zero [01][Ma10p_1080p][x265_flac].mkv` | `backup/20261126-153000/Fate Zero/[VCB-Studio] Fate Zero [01][Ma10p_1080p][x265_flac].mkv` | |
| 3 | review | tv | needs_review | `D:\Downloads\Fate Zero\[VCB-Studio] Fate Zero [SP].mkv` | `-` | 无对应 TMDB 剧集 |
```

规则：

- frontmatter 为纯 `key: value`，不嵌套。字符串值统一用单引号包裹，值内的 `'` 写成 `''`；`library` 为 `null` 时不加引号，`summary_*` 为非负整数。
- 必填键：`log_schema`、`run_id`、`started_at`、`finished_at`、`workspace`、`mode`、`library`、`summary_added`、`summary_skipped`、`summary_needs_review`、`summary_errors`。
- `finished_at` 在运行中写 `null`，`finish` 后写 `YYYY-MM-DD HH:MM:SS`；md→数据库迁移只接受非 `null`。
- 文件名 `<run_id>.md` 必须与 frontmatter 的 `run_id` 一致，且符合 `YYYYMMDD-HHmmss`；不一致时停止并输出 `Needs Manual Review`。
- 模板结构发生不兼容变化时，必须把 `log_schema` 升为 `media-scraping-log/v2`，不得在 v1 下改字段或列。
- `mode` 取值：`in_place`、`ingest`。`library` 在入库模式填媒体库绝对路径，否则为 `null`。
- `workspace`、`mode`、`library` 必须与本次运行使用的 `config.json` 一致。
- `summary_*` 与 `## Summary` 均按文件条目计数，不按操作条数计数；迁移以 frontmatter 为准，两者必须一致。
- `seq` 为正整数，从 1 开始连续递增，不得重复。
- `action` 取值：`rename`（原地重命名）、`hardlink`（创建硬链接）、`move`（tmp 中的硬链接移入媒体库）、`backup`（创建备份硬链接）、`skip`（未修改）、`review`（recipe/命名计划复核）、`error`。
- `media_type` 取值：`movie`、`tv`、`anime`、`anime_movie`、`special`、`subtitle`、`danmaku`、`artwork`、`metadata`、`music`、`other`；无法确定时用 `other`。
- `status` 取值：`done`、`skipped`、`needs_review`、`error`。
- `source_path` / `target_path` 必须用反引号包裹；没有对应路径时写 `-`。路径优先记录相对工作区根目录或媒体库根目录的路径；不在两者之内时记录绝对路径。
- `note` 为单行纯文本，空值留空；单元格内的 `|` 写成 `\|`，换行写成空格。
- 文件中只能出现一个 `## Records` 标题；解析时只认行首的 `## Records`（前后可有空行），忽略正文或引用块中的同名文本。`## Records` 标题之后必须紧跟表头，不得插入其他内容；表格之后可以追加 `## Summary`、`## Notes` 等人类可读章节，迁移在下一个行首 `## ` 标题处停止解析。
- 需要复核或出错的条目同样写入 Records，不得只输出到终端。
- 终端输出仍可使用本文开头的 `Rename: Old → New` 块；持久化日志必须使用上述固定结构。
- 路径或备注无法满足表格语法（含反引号、换行等）时，停止并输出 `Needs Manual Review`，不得写出格式错误的日志。

## 16.3 Database Log Format

数据库模式下，每次运行写入一条 `scrape_runs`，每个文件操作写入一条 `scrape_items`。表结构由 `scripts/database/models.py` 用 SQLAlchemy Core 定义，SQLite / MySQL / PostgreSQL 共用同一份列、约束与索引。

SQLite 表结构：

```sql
CREATE TABLE IF NOT EXISTS scrape_runs (
    run_id                 TEXT PRIMARY KEY,
    started_at             TEXT NOT NULL,
    finished_at            TEXT,
    workspace              TEXT NOT NULL,
    mode                   TEXT NOT NULL,   -- in_place | ingest
    library_path           TEXT,
    summary_added          INTEGER NOT NULL DEFAULT 0,
    summary_skipped        INTEGER NOT NULL DEFAULT 0,
    summary_needs_review   INTEGER NOT NULL DEFAULT 0,
    summary_errors         INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS scrape_items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       TEXT NOT NULL,
    seq          INTEGER NOT NULL,
    action       TEXT NOT NULL,
    media_type   TEXT,
    source_path  TEXT,
    target_path  TEXT,
    status       TEXT NOT NULL,
    note         TEXT,
    created_at   TEXT NOT NULL,
    UNIQUE (run_id, seq),
    FOREIGN KEY (run_id) REFERENCES scrape_runs(run_id)
);

CREATE INDEX IF NOT EXISTS idx_scrape_items_run_id ON scrape_items(run_id);
```

- 非 SQLite 数据库按目标方言生成等价 DDL；字段含义不变。类型映射：SQLite 沿用上表的 `TEXT`；MySQL / PostgreSQL 的 `run_id`、`started_at`、`finished_at`、`mode`、`action`、`media_type`、`status` 使用 `VARCHAR`（短键 64、时间 19），路径、备注与工作区使用 `TEXT`。
- MySQL 使用 InnoDB / `utf8mb4`；MySQL 不支持 `CREATE INDEX IF NOT EXISTS`，迁移 SQL 中的索引按普通 `CREATE INDEX` 生成。
- 建表使用 `CREATE TABLE IF NOT EXISTS` 语义，只创建缺失的表及其索引，不重建或修改已有表。
- `seq` 为本次运行内的记录序号，从 1 开始递增。
- 写入使用事务；失败时回滚记录并输出 `ERROR`，不得只写入部分记录。建表在导入事务之前执行，失败时表可能保留（MySQL DDL 自动提交，SQLite / PostgreSQL 也不保证回滚 DDL），但不会留下部分记录。
- 正常运行时不得删除或重建已有表。
- 迁移或手工执行用的 SQL 文件存放在 `data/migrations/`。

### 16.3.1 Schema v2：剧集状态

v2 在 v1 之上追加两张状态表和若干可空列；`PRAGMA user_version = 2`。

```sql
CREATE TABLE IF NOT EXISTS scrape_series (
    series_key       TEXT PRIMARY KEY,          -- tmdb:100049
    title            TEXT NOT NULL,
    original_title   TEXT,
    year             INTEGER,
    media_type       TEXT NOT NULL,
    category         TEXT NOT NULL,             -- 逻辑分类 Anime
    library_dir      TEXT NOT NULL,             -- 相对媒体库
    source_root      TEXT,
    release_group    TEXT,
    active_recipe_id INTEGER,
    airing_status    TEXT NOT NULL DEFAULT 'airing',
    last_checked_at  TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scrape_artifacts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    series_key      TEXT NOT NULL,
    season          INTEGER NOT NULL DEFAULT 0,  -- 0 = 电影/系列级
    episode         INTEGER NOT NULL DEFAULT 0,  -- 0 = 电影/系列级
    role            TEXT NOT NULL,               -- video/subtitle/danmaku/artwork
    language        TEXT NOT NULL DEFAULT '',    -- 空串，避免 UNIQUE 对 NULL 失效
    variant         TEXT NOT NULL DEFAULT '',    -- IMAX / poster.jpg
    status          TEXT NOT NULL,               -- linked/verified/failed
    source_path     TEXT,
    target_path     TEXT,                        -- 相对媒体库
    source_label    TEXT,                        -- 源集号：'23'、'11.5'
    size            INTEGER,
    ino             INTEGER,
    dev             INTEGER,
    recipe_id       INTEGER,
    recipe_key      TEXT,
    recipe_version  INTEGER,
    script_sha256   TEXT,
    run_id          TEXT,
    updated_at      TEXT NOT NULL,
    UNIQUE (series_key, season, episode, role, language, variant),
    FOREIGN KEY (series_key) REFERENCES scrape_series(series_key)
);

CREATE INDEX IF NOT EXISTS idx_scrape_artifacts_series_ep
    ON scrape_artifacts(series_key, season, episode);
CREATE INDEX IF NOT EXISTS idx_scrape_artifacts_status
    ON scrape_artifacts(status);
```

`scrape_runs` 追加 `summary_removed`；`scrape_items` 追加可空列 `series_key`、`season`、`episode`、`role`、`language`、`variant`、`plan_id`、`recipe_id`、`recipe_key`、`recipe_version`、`script_sha256`、`artifact_id`。旧行保持 NULL。

规则：

- `scrape_artifacts` 只保存**当前状态**，不保存历史；换源时删除旧行并插入新行，旧路径留在 `scrape_items`。
- 不创建 `missing` 行；只记录已经 link/verify 的产物。判断「下一集」靠 artifacts 与源目录扫描对比。
- `season=0, episode=0` 为电影和系列级产物的哨兵；`variant` 区分多版本电影与图片名。
- `verify`（in_place）或 `promote`（ingest）成功后，由 `recipe_tool.py` 自动写入 run/artifacts/items，包括所用 recipe 的 key、版本与脚本 SHA-256；`scrape_items` 中 subtitle 的 `media_type` 为 `subtitle`。
- 查询覆盖：`scripts/scrape_log.py coverage [--series ...] [--airing-only]`。
- 剧集同步：`scripts/recipe_tool.py sync [--series ...] [--airing-only] [--dry-run]`，扫描 `source_root`、校验 recipe、更新 `last_checked_at`，不修改媒体文件。
- 换源：`scripts/recipe_tool.py replace --context <新 context> --recipe-id <id> --series <series_key> --agent-reviewed --note "<说明>"`；按 `(season, episode, role, language, variant)` 删除旧库链接并链接新源，源文件不动；只替换新计划覆盖的身份，未覆盖的旧集保留。
- 源文件消失后的清理：`scripts/recipe_tool.py prune --series ...`（显式执行，不自动运行）；默认缺失 ≥3 个且比例 >20% 时停止，需 `--force` 越过；只删除媒体库硬链接与 artifact 行，源文件不动。

## 16.4 Switching Log Storage

仅当用户显式要求修改日志存储方式时执行，例如“日志改成数据库”“日志改回 md”。

切换前输出迁移计划，等待用户确认。迁移失败时保持原存储方式不变，不得删除原始日志。

### Markdown → 数据库

优先使用本 skill 的 `scripts/scrape_log.py migrate` 子命令（用法见 `references/scrape-log-tool.md`）；它按本节规则支持 SQLite / MySQL / PostgreSQL：

- 默认读取 `doc/*.md`；未配置数据库时写入 SQLite `data/scraping-logs.db`，SQL 保存到 `data/migrations/`，成功后归档到 `doc/archive/`。MySQL / PostgreSQL 必须通过 `--config` 提供连接信息，数据库需已存在。
- SQL 按目标方言生成（SQLite 保持 `TEXT`；MySQL / PostgreSQL 使用 `VARCHAR` / `TEXT`）；实际导入使用参数化插入。
- 生成 SQL 前查询已有 `run_id` 并跳过重复项；提交前校验 `scrape_runs` / `scrape_items` 行数。
- `--config` 提供时，在提交事务前原子更新 `config.json`；归档、config 写入或提交失败时回滚数据库记录、移回 md，并恢复原 config。
- `--db` 只用于覆盖 SQLite 路径；MySQL / PostgreSQL 必须使用 `--config`。
- `migrate`（以及 16.5 的查询命令）需要 `scripts/database/requirements.txt` 中的 SQLAlchemy 与驱动，未安装时脚本报错并给出安装命令。`--dry-run` 对 SQLite 不创建数据库文件，对 MySQL / PostgreSQL 会只读连接查询已有 `run_id`。

仅迁移符合 `references/scrape-log-template.md` 的日志：解析后的 `log_schema` 必须为 `media-scraping-log/v1`，且 Records 表头与模板完全一致。旧格式日志不自动迁移，避免按标题猜测产生错误数据。

1. 读取 `doc/` 下所有 `.md`（不含 `doc/archive/`），逐个校验：
   - 缺少 frontmatter、`log_schema` 不为 `media-scraping-log/v1`、或 Records 表头不一致：判定为旧格式，跳过并在迁移报告中列出，不得删除。
   - frontmatter 缺必填键、取值非法、`finished_at` 为 `null`（运行未完成）、文件名与 `run_id` 不一致、`seq` 不连续、列数不为 7、路径未用反引号包裹：该文件迁移失败，整次迁移停止并输出 `ERROR`，不得部分导入。
   - 迁移前检查 `doc/archive/` 归档目标，已存在时停止，不覆盖。
2. 解析结果：frontmatter → `scrape_runs`（`library` 写入 `library_path`）；Records 每行 → `scrape_items`。`seq`、`action`、`media_type`、`status`、`source_path`、`target_path`、`note` 原样写入，`created_at` 取该文件的 `started_at`；表格中的 `-` 转为 `NULL`，空 `note` 转为 `NULL`。
3. 若目标数据库为 SQLite，创建 `data/scraping-logs.db` 并建表；MySQL / PostgreSQL 连接已存在的数据库后建表，不创建数据库。
4. 生成完整 SQL（DDL + 全部 md 记录的 `INSERT`，字符串按目标方言转义；已存在的 `run_id` 跳过，可用目标方言的跳过语法或在生成前排除）保存到 `data/migrations/<timestamp>-from-markdown.sql`，其中 `<timestamp>` 为迁移执行时间，格式 `YYYYMMDD-HHmmss`。
5. 在事务中执行 SQL，或使用等价的参数化插入；`run_id` 已存在时跳过该次运行并报告，不得重复插入。
6. 校验 `scrape_runs` / `scrape_items` 行数与解析结果一致。
7. 成功后把已迁移的 md 文件移动到 `doc/archive/`，更新 `config.json` 的 `log_storage` 与 `database`。
8. 任一步失败：回滚数据库记录，保留全部 md 文件，不修改 `config.json`，输出 `ERROR`。建表在导入事务之前执行，失败时表可能保留，但不会留下部分记录。

旧格式日志（无 frontmatter 或 `log_schema` 不为 `media-scraping-log/v1`）不参与自动迁移。历史日志若位于 `data/docs/` 等非 `doc/` 目录，同样不在读取范围内；如需入库，先人工或单独脚本归一化为模板结构并放入 `doc/`，再执行上述流程。归一化结果需经用户确认，不得按标题、表头或文件名猜测迁移内容。

### 数据库 → Markdown

1. 读取数据库全部运行与记录，按 `run_id` 生成 `doc/<run_id>.md`（16.2 节模板，含 frontmatter 与 Records）。目标文件已存在时停止，不覆盖。
2. 校验记录数量一致。
3. 成功后更新 `config.json` 的 `log_storage` 为 `markdown`；SQLite 数据库文件移动到 `data/archive/`，`config.json` 的 `database` 置为 `null`。非 SQLite 数据库保留原数据，仅断开配置。
4. 失败时保留数据库与 `config.json` 不变，输出 `ERROR`。

## 16.5 Database Queries

数据库模式下，用 `scripts/scrape_log.py runs` / `items` 查询日志。查询命令只读：不建表、不写日志、不修改 `config.json`；数据库或表不存在时输出 `ERROR`（SQLite 不会因查询自动创建数据库文件）。

- `runs`：运行记录，支持 `--run-id`、`--since`、`--until`、`--limit`、`--offset`；时间按 `started_at` 过滤。
- `items`：操作记录，支持 `--run-id`、`--since`、`--until`、可重复的 `--status`、`--media-type`、`--limit`、`--offset`；时间按 `created_at` 过滤，同一过滤内多个值按 OR 处理。
- 时间接受 `YYYY-MM-DD` 或 `YYYY-MM-DD HH:MM:SS`，上下界均包含；日期形式的 `--since` 从 `00:00:00` 开始，`--until` 到 `23:59:59` 结束。时间按数据库中的固定格式字符串比较，不做本地时区转换。
- 默认 `--limit 50`，最大 500；`--offset` 从 0 开始。结果按时间倒序：`runs` 按 `started_at`、`run_id` 排序，`items` 按 `created_at`、`id` 排序。
- SQLite 默认 `data/scraping-logs.db`，可用 `--db` 覆盖；MySQL / PostgreSQL 必须用 `--config`。连接与密码规则同 16.4，密码仍只从环境变量读取。
- 输出统一为 JSON 对象，`schema` 为 `media-scraping-query/v1`，包含 `resource`、`total`、`limit`、`offset`、`count`、`filters`、`items`；`total` 是过滤后的总行数，`count` 是本页行数。
- 查询命令与 `migrate` 一样需要 `scripts/database/requirements.txt` 中的 SQLAlchemy 与驱动；`init` / `add` / `finish` / `validate` 仍只用标准库。
- 可复用数据访问层：`scripts/database/repository.py` 的 `Repository.list_runs()` / `list_items()` / `get_run()` 可被后续刮削工具直接调用；CLI 的过滤参数最终传入这些方法，`since` / `until` 为完整时间字符串。

示例：

```sh
python "$TOOL" runs --config config.json --limit 20
python "$TOOL" items --config config.json --status error --since 2026-11-01 --until 2026-11-30 --limit 50
```

---

# 17. Safety Rules

Agent 不允许：

- 删除任何媒体
- 删除任何字幕
- 删除任何图片
- 删除日志文件或日志数据库
- 覆盖已有元数据
- 覆盖已有 `config.json`
- 未经用户要求切换日志存储方式
- 修改视频内容
- 转码视频

若出现冲突：

停止处理。

---

# 18. Stop and Report

以下情况必须停止处理并报告，记录为 `Needs Manual Review`；这是异常停止状态，不是人工审批步骤。Agent 不得自行决定，也不得用 recipe 绕过：

- 多部作品同名
- TMDB 无记录
- Season 不一致
- Episode 不一致
- OVA 无法匹配
- 剧场版无法匹配
- 弹幕无法匹配唯一视频
- 多个弹幕映射到同一目标名且内容不同
- `find` 返回 `ambiguous` / `invalid`，或没有可接受的 recipe
- recipe 被禁用、脚本 hash 不符，或确定性 `review` 未通过
- Agent 语义 review 无法确认源文件真实集号、字幕/弹幕归属或标题来源
- `apply` / `verify` / `promote` 出现目标 inode 不同、源文件变化、跨文件系统或 staging 冲突
- 备份或入库目标已存在且 inode 不同
- 日志迁移的归档目标已存在

停止时不执行 `apply` 或 `promote`，不覆盖、不删除任何文件；用 `scripts/scrape_log.py` 记录 `action=review`、`status=needs_review`，`note` 写 `recipe=<key>@<sha8> plan=<id>; <原因>`。已创建的 staging 硬链接保留供审计，不得擅自清理。

---

# 19. Compatibility

本规范兼容：

- Jellyfin
- TMDB
- Bangumi Plugin
- Sonarr
- Radarr
- TinyMediaManager
- Plex
- Emby

---

# 20. Summary

最终媒体库应符合：

Movies/

```
Interstellar (2014)/
    Interstellar.2014.2160p.x265_FLAC-SubsPlease.mkv
```

Anime/

```
乱马½ (2024)/
    Season 1/
        Ranma½.2024.S01E01.1080p.x264_FLAC-SubsPlease.mkv
        Ranma½.2024.S01E01.1080p.x264_FLAC-SubsPlease.zh-Hans.ass
        Ranma½.2024.S01E01.1080p.x264_FLAC-SubsPlease.danmu.ass
        Ranma½.2024.S01E01.1080p.x264_FLAC-SubsPlease.danmu.xml
```

TV Shows/

```
Breaking Bad (2008)/
    Season 1/
        Breaking.Bad.2008.S01E01.1080p.x265_FLAC-SubsPlease.mkv
```

所有媒体均应：

- 目录使用 TMDB 官方标题（中文标题优先）
- 同一 TMDB collection 的多部电影归入 `<系列名>（系列）/` 系列文件夹
- 弹幕文件使用 `<视频完整主名>.danmu.<ext>`（如 `.danmu.ass` / `.danmu.xml`），不与普通字幕语言后缀混用
- 剧集与电影文件名中的 title 使用 TMDB 英文标题
- 使用 TMDB 年份
- 使用 TMDB Season 编号
- 使用 TMDB Episode 编号
- 与 Jellyfin 完全兼容
- 与 Bangumi 插件兼容

# 21. File Organization Rules

## 21.1 Hard Link Requirement

当媒体文件需要整理到新的媒体库目录时，**必须优先使用硬链接（Hard Link）**。

允许：

- 创建目录
- 创建硬链接
- 重命名硬链接
- 移动硬链接（仅媒体库中的链接）
- 创建字幕硬链接
- 创建弹幕硬链接
- 创建图片硬链接
- 创建备份硬链接（第 23.4 节）
- 将 `tmp/` 中的硬链接移动到媒体库（同一文件系统，第 23.3 节）

禁止：

- 剪切（Cut）
- 粘贴（Paste）
- 移动原始文件（Move）
- 复制文件（Copy）
- 删除原始文件

---

### 正确示例

原始下载目录：

```text
Downloads/
└── [SubsPlease] Ranma ½ - 01 (1080p).mkv
```

整理后的媒体库：

```text
Anime/
└── 乱马½ (2024)
    └── Season 1
        └── Ranma½.2024.S01E01.1080p.x264_FLAC-SubsPlease.mkv
```

Agent 应执行：

```text
Downloads/
└── [SubsPlease] Ranma ½ - 01 (1080p).mkv
        │
        └──────────────► Hard Link
                           │
                           ▼
Anime/
└── 乱马½ (2024)
    └── Season 1
        └── Ranma½.2024.S01E01.1080p.x264_FLAC-SubsPlease.mkv
```

原始下载目录保持不变。

媒体库中的文件为硬链接。

---

### 禁止示例

禁止：

```text
Downloads/

↓

Move

↓

Anime/
```

原因：

- 下载器可能丢失文件
- PT 做种失败
- 无法继续校验

禁止：

```text
Downloads/

↓

Copy

↓

Anime/
```

原因：

- 占用双倍磁盘空间
- 后续维护困难

---

## 21.2 Hard Link Validation

整理完成后，Agent 应验证：

- 原始文件仍然存在。
- 新文件已创建。
- 两个文件 inode 相同（若操作系统支持）。
- 文件大小一致。
- 文件校验值一致（可选）。

若无法创建硬链接：

停止处理，并输出：

```text
ERROR:
Hard Link creation failed.
```

不得自动改用复制（Copy）或移动（Move）。

---

## 21.3 Cross Filesystem

若原始目录与目标目录位于不同文件系统（Filesystem）或不同挂载点（Mount Point），导致无法创建硬链接：

Agent 不得自动复制或移动文件。

应停止处理，并输出：

```text
ERROR:
Source and destination are on different filesystems.
Hard links are not supported.
```

停止处理并报告；由用户调整目录结构后重新运行，Agent 不得自行降级。

入库模式下，`tmp/` 与媒体库必须位于同一文件系统；否则同样停止并输出上述 `ERROR`，不得把移动硬链接降级为复制。

### 中文标题规则

Agent 获取 TMDB 信息后，应按以下优先级确定目录名称：

1. TMDB 简体中文标题（zh-CN）
2. TMDB 原始标题（Original Title）
3. TMDB 英文标题（English Title）

不得直接使用当前网页显示语言作为最终目录名称。

网页显示语言受访问地区、浏览器语言或账户语言影响，不具有统一性。

---

# 22. Incremental Processing

Agent 默认只处理增量。

本次任务指定的新文件或下载目录是唯一输入。

不得自行将处理范围扩大到媒体库中已入库的内容。

已入库内容视为冻结：

- 不重命名
- 不重建硬链接
- 不移动
- 不重新刮削
- 不触碰已有 NFO、字幕、弹幕、图片

例如：

刀剑神域 (2012) 中 Season 1、Season 2 已入库。

新到 Season 3：

```text
Anime/
└── 刀剑神域 (2012)
    ├── Season 1/          ← 保持不变
    ├── Season 2/          ← 保持不变
    └── Season 3/          ← 仅新增
        └── Sword.Art.Online.2012.S03E01.1080p.x265_FLAC.mkv
```

Agent 只创建 Season 3 并入库其剧集。

Season 1、Season 2 及其全部文件保持不变。

---

## 22.1 判断方式

按序执行：

1. 目标文件已存在，且与来源为同一 inode（即已是硬链接）→ 跳过。

2. 目标 Season 目录已存在 → 仅补充缺失集数，不触碰已有集。

3. 新文件与已有集同名但非同一 inode（不同版本 / 不同来源）→ 不得覆盖，停止并输出：

```
Needs Manual Review
```

---

## 22.2 验证补充

整理完成后，除第 15 节外，还应确认：

- 已有文件的 inode 未变化

- 已有文件的修改时间未变化

---

## 22.3 日志补充

除第 16 节外，Agent 还应输出：

- 新增条目及数量

- 跳过条目及数量（注明"未修改"）

---

## 22.4 例外

仅当显式要求"修正存量"时，才可对已入库内容重做。

该操作不属于默认行为。

修正存量时，可按第 5.1 节将既有散放影片移入/移出系列文件夹：只移动媒体库中的硬链接，原始文件与 `backup/` 不动，并记录日志。

---

# 23. Workspace & Ingestion

## 23.1 Fixed Workspace

本 skill 使用一个固定的刮削工作区。以下内容全部位于工作区根目录：

```
<workspace>/
├── config.json
├── doc/                  # Markdown 日志（固定模板，见 references/）
├── data/                 # 数据库、迁移 SQL、运行 context 与 recipes.db
├── recipes/              # 本地命名配方（只放 .py）
├── tmp/                  # 入库模式临时目录
├── backup/               # 不入库模式的源文件备份硬链接
├── Movies/
├── Anime Movies/
├── TV Shows/
├── Anime/
├── Documentaries/
└── Music/
```

- 工作区路径记录在 `config.json` 的 `workspace` 字段，使用绝对路径。
- 首次运行时由用户确认工作区路径，默认为 Agent 当前工作目录；确认后不得随意更换。
- 当前目录没有 `config.json` 时，先询问工作区路径：用户指定已有工作区则读取其配置；用户确认以当前目录新建工作区时，才创建 `config.json` 并进入首次设置。不得在未确认的情况下新建工作区。
- `doc/`、`data/`、`tmp/`、`backup/` 只存放日志、数据库、运行 context 与硬链接，不得混入其他文件。
- `recipes/` 只放 recipe 脚本；`data/recipes.db` 是独立于日志数据库的本地命名配方注册表，可删除重建，不影响 `doc/`、日志数据库或已入库文件。
- 每次运行的 recipe context 写到 `data/context/<run_id>.json`，不得写进 `tmp/<run_id>/`；同一 `run_id` 的 context 不得覆盖。
- 上述目录按需创建；目录不存在不代表配置错误。`find` / `list` 在注册表不存在时返回空，不创建 `data/`。
- 分类目录（`Movies/` 等）只在“不入库”模式或已有工作区中使用；入库模式的工作区可以没有分类目录。

## 23.2 First-Run Setup

首次运行指 `config.json` 不存在，或缺少 `log_storage` / `ingest` 等必要字段。

首次运行以 `config.json` 是否存在为准；`doc/`、`data/` 只用于旧工作区的模式推断（16.1），数据库模式下 `doc/` 可以不存在。

按以下顺序询问，只补问缺失项；全部确认后写入 `config.json`，之后不再重复询问：

1. 工作区路径（默认当前目录）。若指定路径已存在 `config.json`，直接读取，不重复首次设置；目录不存在时先询问是否创建，不得擅自创建。
2. 日志存储方式（16.1 节）。
3. 是否需要入库：

```
本次刮削是否需要入库到 Jellyfin 媒体库？

1. 需要：请提供媒体库根目录（例如 ~/media）
2. 不需要：在工作区分类，并把源文件硬链接备份到 backup/
```

- 选择入库：必须提供 `jellyfin_library`；路径不存在时先询问是否创建，不得擅自创建。
- 选择不入库：`jellyfin_library` 记为 `null`。

`config.json` 示例（不入库 + Markdown 日志）：

```json
{
  "schema_version": 1,
  "workspace": "F:\\MediaWork",
  "log_storage": "markdown",
  "database": null,
  "ingest": false,
  "jellyfin_library": null
}
```

入库 + SQLite 日志：

```json
{
  "schema_version": 1,
  "workspace": "F:\\MediaWork",
  "log_storage": "database",
  "database": {
    "type": "sqlite",
    "path": "data/scraping-logs.db"
  },
  "ingest": true,
  "jellyfin_library": "~/media"
}
```

非 SQLite 数据库：

```json
{
  "schema_version": 1,
  "workspace": "F:\\MediaWork",
  "log_storage": "database",
  "database": {
    "type": "mysql",
    "host": "127.0.0.1",
    "port": 3306,
    "database": "media_scraping",
    "user": "scraper",
    "password_env": "MEDIA_SCRAPING_DB_PASSWORD"
  },
  "ingest": true,
  "jellyfin_library": "~/media"
}
```

PostgreSQL 把 `type` 改为 `postgresql`，端口默认 5432，其余字段相同：

```json
{
  "schema_version": 1,
  "workspace": "F:\\MediaWork",
  "log_storage": "database",
  "database": {
    "type": "postgresql",
    "host": "127.0.0.1",
    "port": 5432,
    "database": "media_scraping",
    "user": "scraper",
    "password_env": "MEDIA_SCRAPING_DB_PASSWORD"
  },
  "ingest": true,
  "jellyfin_library": "~/media"
}
```

规则：

- `database` 的 `type` 支持 `sqlite` / `mysql` / `postgresql`；数据库名可写作 `database` 或 `name`（同时存在时以 `database` 为准）。
- 密码只从 `password_env` 指定的环境变量读取，默认 `MEDIA_SCRAPING_DB_PASSWORD`；不得把密码写入 `config.json`、日志或 SQL。MySQL / PostgreSQL 数据库本身必须已存在。
- `jellyfin_library` 是媒体库根目录，其下直接使用第 4 节的分类结构。
- `categories` 可选：把第 4 节分类映射到实际目录名，如 `{"Anime": "动漫", "Anime Movies": "动画电影", "Movies": "movie", "TV Shows": "电视剧"}`。键必须是第 4 节分类，值必须是单个合法目录名且不重复；context 可用逻辑分类或映射后的目录名，recipe 收到的是目录名。
- `~` 在读取时展开为当前用户主目录。
- `config.json` 已存在时不得覆盖；修改时保留未涉及字段。
- `config.json` 无法解析时停止，要求用户修复或确认重建，不得静默覆盖。
- `config.json` 写入失败时停止，不得在无配置的情况下开始刮削。
- 用户只要求“本次入库”或“本次不入库”时，只对本次生效，不修改 `config.json`。
- 用户明确要求修改默认设置时，更新对应字段并记录日志。

## 23.3 Ingest Mode

触发条件：`config.json` 中 `ingest: true`，或用户本次显式要求入库。

前置条件：

- `jellyfin_library` 已记录且可写。未记录时先询问媒体库路径；用户确认长期使用时写入 `config.json`，否则仅本次使用。
- 源目录、`tmp/`、媒体库位于同一文件系统。

流程：

1. 按 §13 Step 1–7 生成 context（`mode: "ingest"`，`library_root` 为媒体库根目录），执行 `recipe_tool.py find`；未命中则编写并注册 recipe，`ambiguous` / `invalid` 停止。
2. 执行 `plan` 生成计划；此时不得创建 `tmp/<run_id>/` 或任何媒体文件。
3. 执行 `review` 确定性检查；失败停止，不写最终位置。通过后由 Agent 按 §15/§24 做语义 review，再执行 `apply --agent-reviewed --note`。
4. `apply` 创建 `tmp/<run_id>/`（目录已存在且非空时停止，不得复用或清空），在 staging 内按 target 创建硬链接；源文件只作为链接源，不得移动。
5. 执行 `verify`：所有 staging target 必须与源文件 `samefile`，源文件快照未变。
6. 执行 `promote` 合并到媒体库：
   - 媒体库根目录缺少的分类目录，按第 4 节创建。
   - 逐个把 `tmp/<run_id>/` 中的硬链接移动到媒体库对应路径；同一文件系统内移动不改变 inode。
   - 目标已存在且与来源为同一 inode：跳过。
   - 目标已存在但 inode 不同：不得覆盖，保留在 tmp，记为 `Needs Manual Review`（计划状态 `promote_partial`）。
   - 跨文件系统：停止，不得复制；已移动项保留，计划状态 `promote_partial` / `promote_failed`。
7. 清理：`promote` 只清理 `tmp/<run_id>/` 下的空目录；仍有文件时保留并记录，不得删除。
8. 日志记录源路径 → staging 路径（`hardlink`）与 staging 路径 → 媒体库路径（`move`）；review 失败、冲突和跳过按 §18、§24 记录。
9. 成功后，工作区中旧的分类目录不得删除或移动。

禁止：

- 复制
- 跨文件系统移动
- 覆盖已有文件
- 删除 tmp 中未入库的文件

`tmp/` 与媒体库不在同一文件系统时停止并输出：

```
ERROR:
tmp and media library are on different filesystems.
Hard links are required.
```

不得改为复制。

## 23.4 Non-Ingest Mode

触发条件：`config.json` 中 `ingest: false`，或用户本次显式要求不入库。

流程：

1. 备份源文件：把本次任务输入范围内的源文件（视频、字幕、弹幕、图片、NFO）按相对输入目录的路径，硬链接到 `backup/<run_id>/`。
   - 目标已存在且为同一 inode：跳过。
   - 目标已存在但 inode 不同：不得覆盖，记为 `Needs Manual Review`。
   - 多个输入目录时，各自以其目录名在 `backup/<run_id>/` 下建子目录；子目录重名时停止并输出 `Needs Manual Review`。
2. 按 §13 Step 1–7 生成 context（`mode: "in_place"`，`library_root: null`），执行 `find` / `plan` / `review`；未命中则编写并注册 recipe，`ambiguous` / `invalid` 或 review 失败停止。
3. Agent 语义 review 通过后执行 `apply --agent-reviewed --note`：直接在工作区分类目录按 target 创建硬链接，不使用 `tmp/` staging。目标已存在且 inode 不同时停止，不覆盖。
4. 执行 `verify`：所有 target 必须与源文件 `samefile`，源文件快照未变。`in_place` 模式没有 `promote`。
5. 校验备份硬链接（第 21.2 节）。
6. 日志记录备份硬链接（`backup`）与分类硬链接（`hardlink`）；review 失败/冲突按 §18 记录。
7. 源文件保持原样，不得移动、复制或删除。

源文件、工作区分类目录、`backup/` 不在同一文件系统时停止并输出第 21.3 节的 `ERROR`，不得降级为复制。

## 23.5 Mode Change

- 入库 / 不入库是默认设置，保存在 `config.json` 的 `ingest`。
- 修改默认设置只影响后续运行；已经整理或入库的文件按第 22 节冻结，不自动搬运。
- 需要修正存量时，按第 22.4 节处理。用户明确要求时，才可把工作区中已整理的硬链接移入媒体库，或反向移出；原始文件与 `backup/` 不动。

---

# 24. Recipe Registry & Review

## 24.1 本地注册表

recipe 是同一发布组、同一发布布局可复用的命名脚本。注册表只在本机使用，不同步、不联网、不执行远程代码：

| 路径 | 用途 |
| --- | --- |
| `<workspace>/recipes/` | recipe 脚本，只放 `.py`，由 Agent 编写和维护 |
| `<workspace>/data/recipes.db` | 本地 SQLite 注册表，`PRAGMA user_version = 1` |
| `scripts/recipe_tool.py` | 命令行入口 |
| `scripts/recipe/` | 实现包，仅标准库，兼容 Python 3.8+ |

- 注册表与日志数据库相互独立；删除 `data/recipes.db` 只丢失 recipe 缓存，不影响日志。
- `find` / `list` 在注册表不存在时返回空，不创建 `data/`；`register` / `plan` 等写操作才创建。
- 数据库只保存工作区相对路径与 SHA-256；脚本必须位于 `recipes/` 内，不允许符号链接。
- 修改脚本后必须 `register --update`；Hash 不一致的脚本不得执行。
- 仅限本机、可信工作区；不要注册来源不明或会操作文件的脚本。

命令、参数与完整示例见 [`references/recipe-tool.md`](references/recipe-tool.md)。

## 24.2 纯计划契约

recipe 只能把 context 转成命名计划，不得创建、移动、复制、删除任何文件：

```python
API_VERSION = 1

def build_plan(context):
    return {
        "items": [
            {"source_id": "s1", "target": "Anime/Show (2024)/Season 1/Show.2024.S01E01.1080p.x264_FLAC-Group.mkv"},
        ]
    }
```

- `API_VERSION` 必须为整数 `1`；`build_plan(context)` 恰好定义一次。
- `items` 中每个 context source 恰好出现一次；`target` 是相对路径，用 `/` 分隔。
- 只允许 `__future__`、`re`、`math`、`unicodedata`、`json`、`string`、`itertools`、`functools`、`collections`、`typing`、`datetime`、`decimal`、`fractions`、`textwrap`、`html`。
- 禁止 `open`、`eval`、`exec`、`getattr`、`os`、`pathlib`、`shutil`、`subprocess`、`socket`、`urllib`、`ctypes`、dunder 属性等；注册与执行阶段都会拦截。
- context 由 Agent 从 Jellyfin/TMDB/ffprobe 与源文件列表生成；recipe 不得从文件名猜测标题、年份或季集号。
- context 写到 `<workspace>/data/context/<run_id>.json`；不得写进 `tmp/<run_id>/`（apply 要求 staging 为空），同一 `run_id` 不得覆盖。
- `source_root` 可选，记录本次源目录（绝对路径）；`verify`/`promote` 成功后会写入 `scrape_series.source_root`，供 `sync` 扫描。
- `category` 必须与 `media_type` 对应：`movie`→`Movies`、`anime_movie`→`Anime Movies`、`tv`→`TV Shows`、`anime`→`Anime`、`special`→`Anime` 或 `TV Shows`、`documentary`→`Documentaries`、`music`→`Music`；已配置 `config.json` 的 `categories` 时，可写逻辑分类或映射后的目录名，recipe 收到目录名。
- `series.folder_name` 必须是 `标题 (年份)`（电影多版本为 `标题 (年份) - 版本`），年份与 `series.year`、`units[].year` 一致；`collection_dir` 只用于电影分类。
- `filename_title` 必须是已按 §12.2 规范化的标题（空格、`/`、`:`、`;`、`,` 等已处理）；未规范化会在 `find`/`plan` 阶段直接报错，不会进入 review。
- `subtitle` source 必须提供 `language`；`artwork` 的 `unit` 必须为 `null`（图片放在作品目录，不放在 Season）。
- 上述字段错误属于 context 错误：`find`/`plan` 直接返回 `ERROR`，不会禁用 recipe；只有 recipe 生成的计划本身不合规才会禁用 recipe。
- NFO 没有固定命名规范，本版 recipe 不处理，按现有流程单独处理。

recipe 模板、context 字段与布局匹配示例见 [`references/recipe-template.md`](references/recipe-template.md)。

## 24.3 命令与状态

```sh
python -B <skill>/scripts/recipe_tool.py find    --workspace "<ws>" --context "<ctx>"
python -B <skill>/scripts/recipe_tool.py plan    --workspace "<ws>" --context "<ctx>" --recipe-id <id>
python -B <skill>/scripts/recipe_tool.py review  --workspace "<ws>" --plan-id <plan_id>
python -B <skill>/scripts/recipe_tool.py apply   --workspace "<ws>" --plan-id <plan_id> --agent-reviewed --note "<核对说明>"
python -B <skill>/scripts/recipe_tool.py verify  --workspace "<ws>" --plan-id <plan_id>
python -B <skill>/scripts/recipe_tool.py promote --workspace "<ws>" --plan-id <plan_id>
python -B <skill>/scripts/recipe_tool.py reject  --workspace "<ws>" --plan-id <plan_id> --reason "<原因>"
```

管理命令：`register`、`list`、`show`、`set-status`、`plans`。所有命令输出 JSON；失败返回 1。

`find` 状态：`none`（编写新 recipe）、`recommended`（唯一匹配）、`ambiguous`（多个匹配，不得自动选择）、`invalid`（脚本缺失/被改动/路径非法）。

计划状态流转：

```text
planned → review_passed → applied → verified → promoted
review_failed / rejected / apply_failed / verify_failed / promote_partial / promote_failed
```

`apply` 必须同时带 `--agent-reviewed` 与非空 `--note`；未带标志的调用一律拒绝。`in_place` 模式到 `verify` 结束，没有 `promote`。

## 24.4 Review 责任

确定性 review（`review` 命令）负责：

- recipe 版本、脚本 Hash、AST、context Hash 与源文件快照未变。
- 每个 source 恰好一次；target 不重复（Windows 大小写不敏感）。
- target 是相对 `/` 路径，根目录与 `category` 一致；无 `..`、盘符、UNC、控制字符、Windows 保留字符/设备名。
- 剧集/电影/多版本/字幕/弹幕/图片逐字符符合第 12 节模板；标题、年份、SxxExx、分辨率、编码、发布组与 context 一致。
- 无禁止内容/扩展名错配；目标、staging 不冲突；源、工作区、媒体库同文件系统。

确定性检查不能证明源文件的真实集号或元数据正确性，因此 **Agent 必须再做语义 review**：

- 每个 source 的 target 对应正确作品、季、集；SxxExx 与 Jellyfin/TMDB 一致。
- 标题、年份来自 Jellyfin/TMDB，而不是从文件名猜测。
- 字幕/弹幕属于对应视频，语言后缀正确；弹幕唯一对应一个视频。
- 图片目录与固定名正确；发布组来自源文件名且未臆造。
- 同名作品、OVA、剧场版、SP、跨季连续编号无歧义。

这是 Agent review，不是人工 review；不设人工审批步骤。任何一项无法确认：不 `apply`，执行 `reject --reason` 并停止。Agent 不得用“看起来差不多”通过，也不得绕过 recipe 流程手写硬链接。

## 24.5 失败处理

- `plan` 失败、超时或计划结构错误：不创建文件，计划记 `review_failed`；recipe 本身有错时自动 `disabled`。
- `review` 失败：不创建文件；recipe 结构/模板错误自动 `disabled`；目标已存在、源变化、跨盘等环境问题只计失败，不禁用。
- `apply` 部分失败：已创建的硬链接保留，状态 `apply_failed`；不自动删除，不覆盖。
- 本机环境导致的失败（目标已存在、跨文件系统、staging 非空）不自动禁用 recipe；修正环境后重新 `plan`。
- `promote` 目标冲突：不覆盖，保留 staging，计划状态 `promote_partial`；仍有文件时保留 staging 目录。
- 需要停止时按第 18 节记录：`action=review`、`status=needs_review`、`note` 写 `recipe=<key>@<sha8> plan=<id>; <原因>`。
- recipe 的命中、版本、review、apply/verify/promote 结果与计数保存在 `recipes.db`，用 `plans` 查询；日志 schema v1 不变。

## 24.6 安全边界

- recipe 没有任何文件操作 API；分类/入库硬链接、目录创建、staging 与 promote 全部由 `recipe_tool.py` 执行；`backup/` 备份硬链接仍按 §23.4 由 Agent 创建。
- AST 白名单与子进程 audit hook 用于防误操作，**不是安全沙箱**；只能在本机可信工作区使用。
- 源文件只作为 `os.link` 的 source；任何情况下都不对源路径执行 rename/move/unlink。
- 跨文件系统、目标冲突、源文件变化一律停止；没有 copy/move 降级。
- 不覆盖已有目标，不删除媒体、字幕、图片、日志或 staging 中未入库的文件。
