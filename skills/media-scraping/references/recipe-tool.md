# Recipe Tool

`scripts/recipe_tool.py` 是 media-scraping 的本地命名配方（recipe）注册表与受控执行工具。它解决同一发布组、同一发布布局反复手写命名脚本的问题，并在创建任何硬链接之前按 `SKILL.md` 的模板做确定性与 Agent 语义 review。

仅限本机使用：注册表和脚本都在本地工作区，不联网、不同步、不执行远程代码。

## 文件与依赖

| 路径 | 作用 |
| --- | --- |
| `<workspace>/recipes/` | recipe 脚本；只放 `.py`，由 Agent 编写和维护 |
| `<workspace>/data/recipes.db` | 本地 SQLite 注册表；与日志数据库相互独立 |
| `<workspace>/data/context/` | 每次运行的 context JSON（`<run_id>.json`） |
| `scripts/recipe_tool.py` | 命令行入口 |
| `scripts/recipe/` | 实现包；仅标准库 |
| `references/recipe-template.md` | recipe 模板、context 示例、布局匹配示例 |

要求 Python 3.8+。不需要安装依赖，不需要构建。`data/recipes.db` 可删除重建，不会影响日志数据库。

## 命令总览

所有命令输出 JSON；普通错误输出 `ERROR: ...` 到 stderr 并返回 1。通用参数：

- `--workspace <绝对路径>`：工作区。
- `--config <config.json>`：从配置读取 `workspace`；不能与 `--workspace` 同时使用。

`find` / `list` / `plans` 在注册表不存在时返回空，不创建文件；`register` / `plan` 等写操作才会创建 `data/recipes.db`。

### register

```sh
python -B skills/media-scraping/scripts/recipe_tool.py register \
  --workspace "/path/to/work" \
  --script "subsplease_tv.py" \
  --recipe-key "subsplease-tv-layout" \
  --release-group "SubsPlease" \
  --media-type anime \
  --layout-key "SubsPlease TV bracket layout v1" \
  --match-pattern '^\[SubsPlease\]' \
  --match-pattern '^poster\.jpg$' \
  --series-key "tmdb:12345" \
  --note "one video + optional zh-Hans subtitle/danmaku + poster"
```

- `--script` 相对于 `<workspace>/recipes/`，也可写绝对路径，但必须位于该目录内；不允许符号链接。
- `--media-type`：`movie` / `tv` / `anime` / `anime_movie` / `special` / `documentary` / `music`。
- `--match-pattern` 可重复。**每个**源文件 basename 必须至少匹配一个正则，否则该 recipe 不会命中。
- `--release-group` 可留空，但空组只与空组上下文匹配；不要用空组做“万能” recipe。
- `--series-key` 可选；一旦设置，只匹配相同 `series_key` 的上下文。
- 同一 `--recipe-key` 再次注册必须显式 `--update`：版本号 +1、状态回到 `candidate`、成功/失败计数清零，旧计划仍保留在 `recipe_plans`。
- 注册时校验 UTF-8、≤256 KiB、AST 白名单、`API_VERSION = 1`、`build_plan(context)` 恰好一次。

### list / show / set-status

```sh
python -B .../recipe_tool.py list --workspace "/path/to/work" [--status active] [--media-type anime] [--release-group SubsPlease]
python -B .../recipe_tool.py show --workspace "/path/to/work" --recipe subsplease-tv-layout
python -B .../recipe_tool.py set-status --workspace "/path/to/work" --recipe subsplease-tv-layout --status active
```

状态：

- `candidate`：刚注册或更新，尚未成功完成一次 `verify`。
- `active`：至少一次 `verify` 成功；可被 `find` 推荐。
- `disabled`：recipe 本身失败（结构/模板/超时等）被自动禁用，或由 `set-status` 显式禁用。

`disabled` 不参与 `find`，显式 `plan` 也会拒绝。修正脚本后必须 `register --update`，再显式 `set-status active`；环境类失败不会自动禁用。

### find

```sh
python -B .../recipe_tool.py find --workspace "/path/to/work" --context "./context.json"
```

匹配条件：`release_group_key` + `media_type` + 非 `disabled` + 可选 `series_key` + 所有源 basename 命中 `match_patterns`。输出 `status`：

| status | 含义 |
| --- | --- |
| `none` | 无匹配；Agent 编写新 recipe 并注册 |
| `recommended` | 恰好一个匹配且脚本 hash 正确；使用 `recommended_id` |
| `ambiguous` | 多个匹配；不要自动选择，收紧布局或让 Agent 显式核对 |
| `invalid` | 有匹配但脚本缺失/被改动/路径非法；重新注册或修正 |

`find` 不自动执行 recipe、不创建计划、不写文件。多个匹配时不会按分数自动取第一个。

### plan

```sh
python -B .../recipe_tool.py plan \
  --workspace "/path/to/work" \
  --context "./context.json" \
  --recipe-id 1 \
  --timeout 10
```

- 重新校验 release group、媒体类型、`series_key`、脚本路径、SHA-256、布局正则。
- 在独立子进程执行 `build_plan(context)`；超时默认 10 秒，范围 1–120 秒。
- 校验计划结构：恰好包含 `items`（可选 `schema`），每个 source 恰好一次，不能有额外 key。
- 保存 context 与 plan 到 `recipes.db`，输出 `plan_id` 和 `items`；**不创建任何文件或目录**（注册表除外）。
- recipe 运行失败、超时或计划结构错误时输出 `status: failed`（stdout）并返回 1，计划记录为 `review_failed`，recipe 被禁用。注意此时错误在 JSON 的 `errors` 里，不一定在 stderr。

### review

```sh
python -B .../recipe_tool.py review --workspace "/path/to/work" --plan-id <plan_id>
```

确定性检查包括：

- recipe 版本、脚本 hash、AST、context hash 未变化；源文件快照未变化。
- plan 结构、每个 source 恰好一次、目标不重复（Windows 大小写不敏感）。
- target 是相对 `/` 路径，根目录必须是当前 `category`，不含 `..`、盘符、UNC、控制字符、Windows 保留字符/设备名。
- 剧集/电影/多版本/字幕/弹幕/图片的目标名逐字符符合 §12 模板；`filename_title`、年份、SxxExx、分辨率、编码、`filename_release_group` 与 context 一致。
- 禁止内容（发布媒介、HDR、位深、音频布局、语言标记、CRC、体积）和扩展名角色。
- 目标已存在、staging 已存在、源/工作区/媒体库跨文件系统。

通过：`status: passed`，计划 `review_passed`。失败：`status: failed`，计划 `review_failed`，**不创建任何文件**；recipe 本身有错时自动 `disabled`，环境问题（目标已存在、源已变化、跨盘等）只计失败不禁用。

review 报告只是确定性检查；`agent_review_required` 始终为 `true`，Agent 还必须按 §15/§24 核对语义（真实集号、字幕归属、标题来源、OVA/剧场版歧义），见下文。

### apply

```sh
python -B .../recipe_tool.py apply \
  --workspace "/path/to/work" \
  --plan-id <plan_id> \
  --agent-reviewed \
  --note "TMDB S01E01; subtitle/danmaku mapped to s1; poster; release group checked"
```

- 必须同时提供 `--agent-reviewed` 与非空 `--note`；否则拒绝执行。
- 要求计划状态 `review_passed`；会再次执行确定性 review 和源快照校验。
- `ingest`：创建 `tmp/<run_id>/`（已存在且非空则停止），在 staging 内按 target 创建硬链接。
- `in_place`：直接在工作区分类目录创建硬链接；`backup/` 仍由 Agent 按 §23.4 先处理。
- 已存在且与源 `samefile`：跳过；已存在但 inode 不同：停止该项，不覆盖。
- 跨文件系统：停止，不降级为 copy/move。部分成功后保留已创建链接，状态 `apply_failed`。
- 源文件只作为 `os.link` 的 source；不执行 rename/move/unlink。

### verify

```sh
python -B .../recipe_tool.py verify --workspace "/path/to/work" --plan-id <plan_id>
```

要求 `applied`；逐个检查 target 存在、与 source `samefile`、源文件快照未变。通过后状态 `verified`，recipe `success_count` +1，`candidate` 自动转 `active`。`in_place` 到此完成。

### promote

```sh
python -B .../recipe_tool.py promote --workspace "/path/to/work" --plan-id <plan_id>
```

只适用于 `ingest`，要求 `verified`：

- 校验 staging 与媒体库同文件系统。
- 逐个 `os.link(staging, library)` 后 `os.unlink(staging)`；只移动 staging 中的硬链接，不碰源文件。
- 媒体库目标已存在且与 staging 同一 inode：跳过。
- 目标已存在但 inode 不同：不覆盖，保留 staging，计划记 `promote_partial`。
- 只清理空目录，不删除任何文件；仍有 staging 文件时保留并记录。

### sync

```sh
python -B .../recipe_tool.py sync --workspace "<ws>" --series tmdb:100049 [--dry-run]
python -B .../recipe_tool.py sync --workspace "<ws>" --airing-only
```

- 读取 `scrape_series`（默认全部，可 `--series` / `--airing-only`）；
- `source_root` 缺失或不可达时标 `no_source_root` / `source_unreachable`；
- 扫描源目录，统计 `files` / `video` / `subtitle` / `danmaku` / `artwork`；
- 校验 `active_recipe_id`：不存在 → `recipe_missing`，禁用 → `recipe_disabled`，脚本 hash 变化 → `recipe_changed`；
- 成功时更新 `last_checked_at` / `updated_at`；`--dry-run` 只报告。
- 不创建、不删除、不移动任何媒体文件；只更新日志数据库。

### replace

```sh
python -B .../recipe_tool.py replace --workspace "<ws>"   --context "<ws>/data/context/<run_id>.json" --recipe-id 2   --series tmdb:100049 --agent-reviewed --note "VCB 停更，换 ANi"
```

- 仅 `ingest` 模式；`--series` 必须等于 `context.series_key`。
- 依次执行 plan → review → apply → verify → promote，全部成功后才清理旧链接。
- 清理按 `(season, episode, role, language, variant)` 身份匹配旧 artifact：删除旧媒体库硬链接、记 `action=unlink`、`note=replace`；源文件不删。
- 新计划未覆盖的身份保留旧链接（允许部分换源）。
- 新目标与旧目标必须不同：若同名目标已存在且 inode 不同，review 会失败（先人工处理该文件）。
- 任一阶段失败即停止；`promote` 之后清理或写日志失败返回 1，`status=needs_review`。

### prune

```sh
python -B .../recipe_tool.py prune --workspace "<ws>" --series tmdb:100049 [--threshold 0.2] [--min-missing 3] [--dry-run] [--force]
python -B .../recipe_tool.py prune --workspace "<ws>" --all-airing
```

- 只处理 `scrape_series.source_root` 存在且可读的剧；`source_root` 缺失、或目标不是媒体库内路径时停止并报错。
- 对每个 `source_path` 已不存在的 artifact：`unlink(target_path)`、删除 artifact 行、写 `scrape_items`（`action=unlink`、`status=done`、`note="source missing"`）。
- 默认保护：缺失数 ≥ `--min-missing`（默认 3）且比例 > `--threshold`（默认 0.2）时整部剧跳过并报 `needs_review`；`--force` 越过。用于防止挂载点掉线时误删。
- `--dry-run` 只报告不修改；源文件永不删除。
- 必须显式执行，不自动运行；适合由定时任务在每次刮削前调用。

### 自动写日志

`verify`（`in_place`）或 `promote`（`ingest`）成功后，如果工作区存在 `config.json`，`recipe_tool.py` 会自动写日志库：

- `scrape_runs`：本次 run（mode、library、summary）；
- `scrape_series` / `scrape_artifacts`：当前剧集与每集产物状态、所用 recipe/版本/SHA-256；
- `scrape_items`：`hardlink` / `move` / `skip` 事件，subtitle 的 `media_type=subtitle`。

日志写失败时命令返回 1，文件操作结果保留在 `manifest` 中，不会回滚已完成的硬链接。

### reject / plans
### reject / plans

```sh
python -B .../recipe_tool.py reject --workspace "/path/to/work" --plan-id <plan_id> --reason "agent review failed: episode mismatch"
python -B .../recipe_tool.py plans --workspace "/path/to/work" [--plan-id <id>] [--run-id 20261130-120000] [--recipe-id 1] [--limit 100] [--full]
```

`reject` 只允许在 `apply` 之前；不移动文件。`plans --full` 输出完整的 context/plan/review/apply/verify/promote。

## 状态流转

```text
planned ──review pass──► review_passed ──apply──► applied ──verify──► verified ──promote──► promoted
   │                         │                       │                    │
   └─review fail─► review_failed                    └─fail─► apply_failed └─fail─► verify_failed
                             │
                             └─reject──► rejected              promote 冲突/部分失败 ──► promote_partial / promote_failed
```

`promoted` 之后不要再对同一 plan 执行 apply/promote；新运行使用新的 `run_id` 和新的 context。

## context

context 由 Agent 生成，来源为 Jellyfin/TMDB/ffprobe 与源文件列表，不是 recipe 自己读取文件得到。完整字段和示例见 [`recipe-template.md`](recipe-template.md)。

context 固定写到 `<workspace>/data/context/<run_id>.json`，不要写进 `tmp/<run_id>/`；`apply` 要求 staging 目录为空，context 文件放在里面会导致 apply 停止。同一 `run_id` 不得覆盖 context。

关键约束：

- 标题、年份、季集号必须来自 Jellyfin/TMDB；不能从源文件名猜测。
- `filename_title` 必须是 §12.2 规范化后的文件名标题；未规范化（含空格、`:`、`;` 等）会在 `find`/`plan` 阶段报 `ERROR`。`filename_release_group` 是空格转 `.` 后的发布组。
- `series.folder_name` 是最终目录名（中文优先），不是 TMDB 原始标题；必须是 `标题 (年份)`，多版本电影为 `标题 (年份) - 版本`，年份与 `series.year`、`units[].year` 一致。`collection_dir` 只允许电影分类。
- `category` 必须与 `media_type` 对应：`movie`→`Movies`、`anime_movie`→`Anime Movies`、`tv`→`TV Shows`、`anime`→`Anime`、`special`→`Anime`/`TV Shows`、`documentary`→`Documentaries`、`music`→`Music`。工作区 `config.json` 配置了 `categories` 映射时，context 可写逻辑分类或映射后的目录名；recipe 收到的是目录名。
- 每个 source 必须有稳定 `id`；`subtitle` / `danmaku` 用 `video_source_id` 指定所属视频，`subtitle` 还必须提供 `language`；`artwork` 用 `artwork_kind` 指定固定图片名，且 `unit` 必须为 `null`。
- `library_root` 在 `ingest` 模式必填；`in_place` 模式必须为 `null`。
- `run_id` 形如 `YYYYMMDD-HHmmss`，同时用于 `tmp/<run_id>/` 和日志。
- 以上 context 错误由 `find`/`plan` 直接返回 `ERROR`，不会创建计划，也不会禁用 recipe。

## 安全边界

- recipe 只返回命名计划，没有任何文件操作 API；分类/入库硬链接、staging、promote 全部由工具执行；`backup/` 备份硬链接仍按 §23.4 由 Agent 先创建。
- AST 白名单拒绝 `os`、`pathlib`、`shutil`、`subprocess`、`socket`、`urllib`、`ctypes`、`open`、`eval`、`exec`、`getattr`、dunder 属性等；子进程再加 audit hook 拦截写文件、建链接、起进程和网络。
- 这些是防误操作层，**不是安全沙箱**。只在本机、可信工作区使用；不要注册来源不明的脚本。
- 源文件永不 rename/move/unlink；`promote` 只移动 staging 硬链接。
- 任何跨文件系统、目标冲突、源变化都停止；没有 copy/move 降级。

## 日志

日志 schema 不变。Agent 用 `scripts/scrape_log.py` 记录：

- 源 → staging/工作区：`action=hardlink`、`status=done`
- staging → 媒体库：`action=move`、`status=done`
- review 失败/停止：`action=review`、`status=needs_review`，`note` 写 `recipe=<key>@<sha8> plan=<id>; <原因>`
- 跳过/冲突：按实际结果记 `skip` / `error` / `needs_review`

recipe 的命中、版本、review、apply/promote 结果和计数在 `recipes.db` 的 `recipes` / `recipe_plans` 中，可随时用 `plans` 查询。
