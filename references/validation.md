# 生成后验收

真实运行结束后，不要只看脚本是否退出成功，还要抽查输出质量。优先检查 `manifest.json`、`analysis.json` 和最终文章。

## 快速抽查命令

把 `<output-dir>` 替换成实际输出目录：

```powershell
$env:PYTHONUTF8='1'
@'
import json, re
from pathlib import Path
out = Path(r"<output-dir>")
manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
analysis = json.loads((out / "analysis.json").read_text(encoding="utf-8"))
article_path = Path(manifest["article_path"])
article = article_path.read_text(encoding="utf-8")
bare_opening_fences = 0
text_fences = 0
in_fence = False
for line in article.splitlines():
    stripped = line.strip()
    if not stripped.startswith("```"):
        continue
    if not in_fence:
        if stripped == "```":
            bare_opening_fences += 1
        if stripped == "```text":
            text_fences += 1
    in_fence = not in_fence
print("article_path=", article_path)
print("article_format_passed=", manifest.get("article_format_check", {}).get("passed"))
print("image_placement_passed=", manifest.get("image_placement_check", {}).get("passed"))
print("max_consecutive_images=", manifest.get("image_placement_check", {}).get("max_consecutive_image_count"))
print("visual_text_references=", len(analysis.get("visual_text_references", [])))
print("emoji_counts=", {mark: article.count(mark) for mark in ["👉", "❌", "✅", "💡"]})
print("bare_opening_fences=", bare_opening_fences)
print("text_fences=", text_fences)
print("timestamp_matches=", len(re.findall(r"\b\d{1,2}:\d{2}(?::\d{2})?\s*[-–—~至到]\s*\d{1,2}:\d{2}(?::\d{2})?\b", article)))
'@ | python -
```

## 验收标准

- `article_format_passed` 应为 `True`，表示段落空行和代码块语言标识合格。
- `image_placement_passed` 应为 `True`，`max_consecutive_images` 不应大于 `1`。
- `timestamp_matches` 应为 `0`，最终文章正文不应保留时间戳。
- 如果视频画面里有提示词、模板、参数或界面文字，`visual_text_references` 不应为 `0`，文章里也应出现对应的可复制文本。
- 对比型提示词优先检查是否有 `👉`、`❌`、`✅` 这类轻量分组；长提示词如果使用代码块，应以 ```` ```text ```` 开头。
- 打开最终文章人工看一遍：章节顺序应贴近原视频，图片应出现在相关段落附近，文章不要新增视频外观点、外部案例或额外框架。
- 抽查 `逐字稿.md`：只应是分时段原文内容，不要有讲者名前缀、摘要或人工复核栏目。
