# agent-skills
个人自用的 skills，仅按本人需求编写。
以 Markdown 为主；脚本随 skill 放在 `scripts/`，除 `media-scraping/scripts/database/requirements.txt` 的数据库依赖外只用 Python 标准库，无构建、无 CI。每个 skill 一个目录，入口为 `SKILL.md`。
## Skills
| Skill | 用途 | 版本 |
|---|---|---|
| [`media-scraping`](skills/media-scraping/SKILL.md) | 媒体库目录与文件重命名规范，硬链接入库 / 备份，刮削日志支持 Markdown（固定模板，`scripts/scrape_log.py` 生成）或数据库（SQLite / MySQL / PostgreSQL，md→数据库迁移，`runs` / `items` JSON 查询），本地命名 recipe 注册表（同发布组、同发布布局复用脚本，入库前确定性 + Agent review），以 Jellyfin + TMDB 为准 | 1.12 |
## 安装
把 skill 目录复制到 agent 扫描的位置即可，不需要重启。
```sh
# clone 仓库
git clone https://github.com/shimu115/agent-skills.git
cd agent-skills
# DSH（用户级）
mkdir -p ~/.dsh/skills
cp -r skills/media-scraping ~/.dsh/skills/
# Claude Code 等其他 agent（按各自的约定目录）
mkdir -p ~/.claude/skills
cp -r skills/media-scraping ~/.claude/skills/
```
或者用软链，`git pull` 之后立即生效：
```sh
# 只用软连接一次，后续直接 git pull 即可更新
ln -sfn "$PWD/skills/media-scraping" ~/.dsh/skills/media-scraping

```
Windows（PowerShell）从远程仓库安装：
```powershell
# clone 或更新仓库
$repo = Join-Path $env:USERPROFILE "agent-skills"
if (Test-Path (Join-Path $repo ".git")) {
    git -C $repo pull
} else {
    git clone https://github.com/shimu115/agent-skills.git $repo
}

# DSH（用户级）
$dshSkills = Join-Path $env:USERPROFILE ".dsh\skills"
New-Item -ItemType Directory -Force $dshSkills | Out-Null
Copy-Item -Recurse -Force (Join-Path $repo "skills\media-scraping") $dshSkills

# Claude Code 等其他 agent（按各自的约定目录）
$claudeSkills = Join-Path $env:USERPROFILE ".claude\skills"
New-Item -ItemType Directory -Force $claudeSkills | Out-Null
Copy-Item -Recurse -Force (Join-Path $repo "skills\media-scraping") $claudeSkills
```
Windows 也可以用目录联接代替复制，`git pull` 后立即生效，且不需要管理员权限：
```powershell
$repo = Join-Path $env:USERPROFILE "agent-skills"
$dshSkills = Join-Path $env:USERPROFILE ".dsh\skills"
$link = Join-Path $dshSkills "media-scraping"
New-Item -ItemType Directory -Force $dshSkills | Out-Null
if (Test-Path $link) { throw "已存在：$link；请先确认并移除旧链接或目录" }
New-Item -ItemType Junction -Path $link -Target (Join-Path $repo "skills\media-scraping")
```
复制或软链整个 `media-scraping` 目录，`references/` 与 `scripts/` 才会一起安装；只复制 `SKILL.md` 会导致脚本缺失。

只想让某个项目用到时，放到 `<项目根>/.dsh/skills/` 或 `<项目根>/.agents/skills/`。
DSH 默认扫描的 skill 目录：
| 作用域 | 路径 |
|---|---|
| 用户级 | `~/.dsh/skills`、`~/.agents/skills` |
| 项目级 | `<项目根>/.dsh/skills`、`<项目根>/.agents/skills` |
## media-scraping
整理、重命名、入库媒体库文件时使用。统一 `Movies` / `TV Shows` / `Anime` / `Anime Movies` 的目录结构，元数据以 Jellyfin 已刮削内容为最高优先级、其次是 TMDB（动漫可用 Bangumi 补充），通过**硬链接**入库，原始文件一律不动。
命名格式：
```text
剧集：英文标题.年份.SxxExx.分辨率.视频编码_音频编码-发布组.扩展名
电影：英文标题.年份.分辨率.视频编码_音频编码-发布组.扩展名
弹幕：<视频完整主名>.danmu.ass / .danmu.xml
```
```text
Anime/
└── 乱马½ (2024)
    └── Season 1
        ├── Ranma½.2024.S01E01.1080p.x264_FLAC-SubsPlease.mkv
        ├── Ranma½.2024.S01E01.1080p.x264_FLAC-SubsPlease.zh-Hans.ass
        └── Ranma½.2024.S01E01.1080p.x264_FLAC-SubsPlease.danmu.ass
```
关键约束：
- 目录名用 TMDB 标题，中文（zh-CN）优先；文件名中的 `${title}` 用 TMDB 英文标题
- 同一 TMDB collection 的多部电影归入 `<系列名>（系列）/`
- 只处理增量，已入库内容冻结（不重命名、不重建链接、不重新刮削）
- 无法唯一确定时输出 `Needs Manual Review` 并停止，不猜测
- 禁止复制、移动、删除原始文件；硬链接失败（含跨文件系统）即报错停止，不自动降级为 copy/move
- Markdown 日志使用固定模板：[`references/scrape-log-template.md`](skills/media-scraping/references/scrape-log-template.md)，md→数据库迁移只认该结构
- 日志生成、md→数据库迁移与查询脚本：[`scripts/scrape_log.py`](skills/media-scraping/scripts/scrape_log.py)（Python 3.8+；`init` / `add` / `finish` / `validate` 仅标准库，`migrate` 与数据库查询需要 SQLAlchemy 与数据库驱动；用法见 [`references/scrape-log-tool.md`](skills/media-scraping/references/scrape-log-tool.md)）
- 数据库查询：`runs` / `items` 输出统一 JSON，支持按时间、状态、媒体类型过滤与分页；查询只读
- 数据库依赖（`migrate` / 查询）：`python -m pip install -r skills/media-scraping/scripts/database/requirements.txt`（SQLAlchemy、PyMySQL[rsa]、psycopg）
- 命名 recipe：同发布组、同发布布局的脚本放在工作区 `recipes/`，注册表为 `data/recipes.db`；下次先 `find` 命中复用，未命中再写脚本。recipe 只生成命名计划，硬链接与移动由 [`scripts/recipe_tool.py`](skills/media-scraping/scripts/recipe_tool.py) 受控执行，源文件不移动；仅限本机可信工作区，仅标准库。用法见 [`references/recipe-tool.md`](skills/media-scraping/references/recipe-tool.md)，模板见 [`references/recipe-template.md`](skills/media-scraping/references/recipe-template.md)
- 入库前 review：`plan` → 确定性 `review` → Agent 按规范做语义 review → `apply --agent-reviewed --note` → `verify`（入库再 `promote`）；不设人工审批步骤，无法确认即输出 `Needs Manual Review` 停止，不猜测
前置条件：`ffprobe` 可用；下载目录与媒体库位于同一文件系统（硬链接前提）；可访问 Jellyfin 与 TMDB；日志脚本需要 Python 3.8+，随 skill 一起安装（不可用时按模板手写）；数据库迁移与查询需要上述依赖与可访问的数据库。
## 开发约定
仓库自身的维护约定见 [AGENTS.md](AGENTS.md)。
