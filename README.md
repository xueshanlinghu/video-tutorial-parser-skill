# 视频教程解析 Skill

把本地 MP4 教学视频整理成可阅读、可沉淀的中文 Markdown 文稿。

这个 skill 会调用火山方舟视频理解模型，生成分时段逐字稿、结构化分析、关键帧截图，以及忠于原视频内容的图文整理稿。当前适合把视频里不方便复制的提示词、参数、界面文字整理成文章里的可复制文本。

## 主要能力

- 直接分析本地 MP4 视频。
- 生成 `逐字稿.md`、`analysis.json`、`transcript.json`、`manifest.json`。
- 输出以文章一级标题命名的 Markdown 文稿。
- 自动抽取关键帧到 `assets/`，并插入文章合适位置。
- 识别画面中的提示词、模板、参数和界面文字。
- 文章默认忠于原视频顺序，只做轻编辑，不重新策划内容结构。

## 环境准备

建议使用 Python 3.11，并优先用 `uv` 创建虚拟环境。

`uv` 安装文档：https://docs.astral.sh/uv/getting-started/installation/

```powershell
uv venv --python 3.11
.\.venv\Scripts\Activate.ps1
```

脚本主要依赖 Python 标准库。关键帧抽取需要本机可用 `ffmpeg`。

## 配置

复制 `.env.example` 为 `.env`，填入火山方舟配置：

```env
ARK_API_KEY=
ARK_BASE_URL=https://ark.cn-beijing.volces.com/api/v3
ARK_MODEL=doubao-seed-2-1-pro-260628
ARK_ENDPOINT_ID=
```

`ARK_ENDPOINT_ID` 存在时优先使用；否则使用 `ARK_MODEL`。

## 使用方法

查看参数：

```powershell
python scripts/analyze_video.py --help
```

检查本地文件和配置：

```powershell
python scripts/analyze_video.py 'path\to\your video.mp4' --dry-run
```

分析视频：

```powershell
python scripts/analyze_video.py 'path\to\your video.mp4' --out 'outputs\video-name' --lang zh
```

`--max-keyframes` 是关键帧数量上限，默认 6 只是参考值，可根据视频长度、章节数量和画面信息密度调整。

## 输出结构

```text
<output-dir>/
├── 逐字稿.md
├── transcript.json
├── analysis.json
├── <文章一级标题>.md
├── manifest.json
└── assets/
    └── frame_*.jpg
```

## 文档入口

- `SKILL.md`：给 Agent 使用的核心 skill 指引。
- `references/article-style.md`：文章风格、图文位置和验收标准。
- `references/validation.md`：生成后的快速抽查命令和验收清单。
- `references/volcengine-ark.md`：火山方舟配置与 API 调用约定。
- `scripts/analyze_video.py`：主执行脚本。

## License

MIT License，作者：雪山凌狐。
