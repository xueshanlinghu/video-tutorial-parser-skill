---
name: video-tutorial-parser
description: 解析本地 MP4 教学视频；通过火山方舟豆包视频理解生成带时间轴的逐字稿、按原视频顺序整理的结构化信息，并用 ffmpeg 抽取关键帧到 assets，输出忠于原视频内容的图文 Markdown 整理稿。适用于需要把视频转成逐字稿、结构化笔记、关键帧和可阅读文章的场景。
metadata:
  version: 1.0.0
---

# 视频教程解析

## 工作流

使用这个 skill 将本地 MP4 教学视频整理成可沉淀的文字材料。优先使用内置脚本，保证流程可复现：

```bash
python scripts/analyze_video.py path/to/video.mp4 --out outputs/video-name --lang zh
```

在 PowerShell 中，如果路径包含中文引号、空格或特殊字符，请用单引号包裹：

```powershell
python scripts/analyze_video.py '测试素材\视频文件夹\video.mp4' --dry-run
```

脚本会上传视频到火山方舟，调用配置的视频理解模型，并写出：

- `逐字稿.md`
- `transcript.json`
- `analysis.json`
- `<article-title>.md`
- `manifest.json`
- `assets/*.jpg`

修改命令参数前，先运行：

```bash
python scripts/analyze_video.py --help
```

## Python 环境

优先使用 `uv` 创建和管理本地虚拟环境。建议使用 Python 3.11；如果本机只有 Python 3.10 或 3.12，通常也可以运行，但新增依赖或排查兼容问题时优先回到 3.11。

`uv` 安装方式参考官方文档：https://docs.astral.sh/uv/getting-started/installation/

常用初始化命令：

```powershell
uv venv --python 3.11
.\.venv\Scripts\Activate.ps1
uv pip install -r requirements.txt
```

如果当前 skill 没有 `requirements.txt`，可以直接在虚拟环境中运行脚本；脚本目前主要依赖 Python 标准库，关键帧抽取依赖本机可用的 `ffmpeg`。

## 配置

从 `.env.example` 创建本地 `.env`，或在 shell 中设置同名环境变量。不要提交真实 API key。

当方舟部署要求 endpoint id 时使用 `ARK_ENDPOINT_ID`；否则使用 `ARK_MODEL`，默认模型是 `doubao-seed-2-1-pro-260628`。

修改方舟请求格式、上传行为或模型配置前，先阅读 `references/volcengine-ark.md`。

## 文章标准

修改文章 prompt、评估文章质量或调整发布形态前，先阅读 `references/article-style.md`。

默认文章应是忠于原视频的图文整理稿，不是重新策划的教程文章。时间戳保留在 `逐字稿.md`、`transcript.json`、`analysis.json` 中，最终分享文章正文不要保留原始时间戳。

视频画面里的重要文字也属于原视频内容。遇到屏幕上展示的提示词、提示词模板、参数、界面文案、对比改写文本或示例时，要把能确认的文字转成文章中的可复制文本，放在对应章节附近；看不清的内容不要补写。

提示词展示不要一律使用代码块。对比型提示词优先使用 `👉`、`❌`、`✅` 做轻量分组；短提示词可用普通段落或引用块；长提示词、多行模板和参数块才使用代码块。凡是使用代码块，必须以 ```` ```text ```` 开头。

最终 Markdown 文章需要使用标准段落格式：自然段之间留空行，不要只靠单换行分段。

## 图文自检

生成后检查 `manifest.json` 中的 `image_placement_check`。如果 `passed` 为 `false`，需要优先处理图片位置问题，再交付文章。

重点检查：

- 图片路径必须来自 `assets/`，不能出现旧的 `frames/`。
- 文章中的图片必须真实存在于输出目录的 `assets/`。
- 图片不要集中堆在同一个章节；应尽量覆盖开场、关键章节和总结。
- 图片应插在相关段落或章节附近，不要为了插图改变原视频叙述顺序。
- 图片下方不要额外添加斜体说明行。
- 文章段落和代码块格式检查查看 `manifest.json` 的 `article_format_check`，应确保 `passed: true`。

截图数量不要理解为固定 6 张。`--max-keyframes` 是最多插入多少张关键帧的上限，默认值只是参考建议；应根据视频长度、文章章节数量和画面信息密度灵活调整。短视频可能 3-5 张就够，章节较多或画面信息很密的视频可以适当提高上限。

如果图片位置不合适，优先用脚本的自动重排结果；仍不理想时，基于 `analysis.json` 的 `image_plan` 重新选择时间点并重抽关键帧。

## 生成后验收

每次真实运行结束后，不要只看脚本是否退出成功，还要抽查 `manifest.json`、`analysis.json`、最终文章和 `逐字稿.md`。

需要完整抽查命令和验收标准时，阅读 `references/validation.md`。

## 边界

使用火山方舟原生视频理解做语义分析。模型分析后，再用本地 ffmpeg 抽取关键帧，让文章图文并茂。文章配图放在输出目录的 `assets/` 中。

只有用户明确需要单独音频文件时才使用 `--extract-audio`。音频抽取需要本机可用 `ffmpeg`。
