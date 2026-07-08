#!/usr/bin/env python3
"""Analyze a local MP4 tutorial with Volcengine Ark video understanding."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
import uuid
import socket
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET


DEFAULT_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
DEFAULT_MODEL = "doubao-seed-2-1-pro-260628"
SKILL_ROOT = Path(__file__).resolve().parents[1]


class ConfigError(RuntimeError):
    pass


class ArkError(RuntimeError):
    pass


@dataclass
class ArkConfig:
    api_key: str
    base_url: str
    model: str
    endpoint_id: str

    @property
    def selected_model(self) -> str:
        return self.endpoint_id or self.model

    @property
    def selected_model_source(self) -> str:
        return "ARK_ENDPOINT_ID" if self.endpoint_id else "ARK_MODEL"


def load_dotenv_file(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_config(require_key: bool = True) -> ArkConfig:
    load_dotenv_file(SKILL_ROOT / ".env")
    load_dotenv_file(Path.cwd() / ".env")

    api_key = os.getenv("ARK_API_KEY", "").strip()
    base_url = os.getenv("ARK_BASE_URL", DEFAULT_BASE_URL).strip().rstrip("/")
    model = os.getenv("ARK_MODEL", DEFAULT_MODEL).strip()
    endpoint_id = os.getenv("ARK_ENDPOINT_ID", "").strip()

    if require_key and not api_key:
        raise ConfigError("ARK_API_KEY is missing. Create .env from .env.example or set ARK_API_KEY in the shell.")
    if not base_url:
        raise ConfigError("ARK_BASE_URL is empty.")
    if not endpoint_id and not model:
        raise ConfigError("Set either ARK_ENDPOINT_ID or ARK_MODEL.")

    return ArkConfig(api_key=api_key, base_url=base_url, model=model, endpoint_id=endpoint_id)


def http_json(method: str, url: str, api_key: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(
        url,
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    return read_json_response(request, timeout)


def http_get_json(url: str, api_key: str, timeout: int) -> dict[str, Any]:
    request = Request(
        url,
        method="GET",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        },
    )
    return read_json_response(request, timeout)


def upload_file(config: ArkConfig, video_path: Path, timeout: int) -> dict[str, Any]:
    boundary = f"----codex-video-skill-{uuid.uuid4().hex}"
    mime_type = mimetypes.guess_type(video_path.name)[0] or "video/mp4"
    file_bytes = video_path.read_bytes()

    parts = [
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="purpose"\r\n\r\n'
            "user_data\r\n"
        ).encode("utf-8"),
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{video_path.name}"\r\n'
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode("utf-8"),
        file_bytes,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(parts)
    request = Request(
        f"{config.base_url}/files",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/json",
        },
    )
    return read_json_response(request, timeout)


def get_file(config: ArkConfig, file_id: str, timeout: int) -> dict[str, Any]:
    return http_get_json(f"{config.base_url}/files/{file_id}", config.api_key, timeout)


def extract_file_state(file_response: dict[str, Any]) -> str:
    candidates = [
        file_response.get("status"),
        file_response.get("state"),
        file_response.get("data", {}).get("status") if isinstance(file_response.get("data"), dict) else None,
        file_response.get("data", {}).get("state") if isinstance(file_response.get("data"), dict) else None,
    ]
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip().lower()
    return ""


def wait_for_file_ready(config: ArkConfig, file_id: str, timeout: int, max_wait_seconds: int = 300) -> dict[str, Any]:
    pending_states = {"processing", "pending", "queued", "in_progress", "uploading", "uploaded"}
    failed_states = {"failed", "error", "cancelled", "canceled", "expired", "deleted"}
    deadline = time.time() + max_wait_seconds
    last_response: dict[str, Any] = {}
    last_state = ""

    while True:
        last_response = get_file(config, file_id, timeout)
        state = extract_file_state(last_response)
        if state != last_state:
            print(f"Ark file state: {state or 'unknown'}")
            last_state = state

        if state in failed_states:
            raise ArkError(f"Uploaded file entered failed state '{state}': {json.dumps(last_response, ensure_ascii=False)[:1000]}")
        if state and state not in pending_states:
            return last_response
        if not state:
            return last_response
        if time.time() >= deadline:
            raise ArkError(f"Timed out waiting for uploaded file to be ready. Last state: {state}")
        time.sleep(5)


def read_json_response(request: Request, timeout: int, attempts: int = 4) -> dict[str, Any]:
    raw = ""
    last_error: Exception | None = None

    for attempt in range(1, attempts + 1):
        try:
            with urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
            break
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if exc.code not in {408, 409, 425, 429, 500, 502, 503, 504} or attempt >= attempts:
                raise ArkError(f"HTTP {exc.code} from Ark: {detail}") from exc
            last_error = exc
            wait_before_retry(attempt, f"HTTP {exc.code} from Ark")
        except (URLError, TimeoutError, socket.timeout, ssl.SSLError) as exc:
            if attempt >= attempts:
                raise ArkError(f"Could not reach Ark API after {attempts} attempts: {exc}") from exc
            last_error = exc
            wait_before_retry(attempt, f"Ark network error: {exc}")
    else:
        raise ArkError(f"Could not reach Ark API: {last_error}")

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ArkError(f"Ark returned non-JSON response: {raw[:1000]}") from exc
    if not isinstance(parsed, dict):
        raise ArkError(f"Ark returned unexpected JSON type: {type(parsed).__name__}")
    return parsed


def wait_before_retry(attempt: int, reason: str) -> None:
    delay = min(30, 2 ** attempt)
    print(f"warning: {reason}; retrying in {delay}s (attempt {attempt + 1})", file=sys.stderr)
    time.sleep(delay)


def find_file_id(upload_response: dict[str, Any]) -> str:
    candidates = [
        upload_response.get("id"),
        upload_response.get("file_id"),
        upload_response.get("data", {}).get("id") if isinstance(upload_response.get("data"), dict) else None,
        upload_response.get("data", {}).get("file_id") if isinstance(upload_response.get("data"), dict) else None,
    ]
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    raise ArkError(f"Could not find uploaded file id in response: {json.dumps(upload_response, ensure_ascii=False)[:1000]}")


def collect_sidecar_metadata(video_path: Path) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "video_file": str(video_path),
        "video_stem": video_path.stem,
        "sidecars": {},
    }

    nfo_path = video_path.with_suffix(".nfo")
    if nfo_path.exists():
        metadata["sidecars"]["nfo"] = str(nfo_path)
        try:
            root = ET.fromstring(nfo_path.read_text(encoding="utf-8-sig"))
            metadata["title"] = text_or_empty(root.find("title"))
            metadata["year"] = text_or_empty(root.find("year"))
            metadata["aired"] = text_or_empty(root.find("aired"))
            metadata["genres"] = [node.text.strip() for node in root.findall("genre") if node.text and node.text.strip()]
            actors = []
            for actor in root.findall("actor"):
                actors.append(
                    {
                        "name": text_or_empty(actor.find("name")),
                        "role": text_or_empty(actor.find("role")),
                    }
                )
            metadata["actors"] = actors
        except Exception as exc:  # noqa: BLE001 - metadata should not block analysis.
            metadata["nfo_parse_error"] = str(exc)

    for suffix in ("-poster.jpg", "-fanart.jpg", ".zh-CN.default.ass"):
        path = video_path.with_name(f"{video_path.stem}{suffix}")
        if path.exists():
            metadata["sidecars"][suffix.lstrip(".-")] = str(path)
    return metadata


def text_or_empty(node: ET.Element | None) -> str:
    return node.text.strip() if node is not None and node.text else ""


def build_prompt(video_path: Path, lang: str, metadata: dict[str, Any]) -> str:
    metadata_text = json.dumps(metadata, ensure_ascii=False, indent=2)
    return textwrap.dedent(
        f"""
        你是一个中文视频内容整理助手。你的任务是忠实整理原视频内容，而不是再创作一篇新的教程。

        请直接理解我上传的 MP4 视频，输出严格 JSON，不能使用 Markdown 代码块包裹。
        输出语言：{lang}

        视频文件名：{video_path.name}
        已发现的本地元数据：
        {metadata_text}

        任务：
        1. 从视频音频和画面中整理尽可能准确的时间轴逐字稿。如果无法做到逐字级，请给出忠实的分段转写，并在 quality_notes 中标记不确定处。
        2. 按原视频顺序整理 source_outline，只记录视频实际讲到的章节、观点、示例和画面信息。
        3. 写一篇忠于原视频的 Markdown 图文整理稿。它应该像一篇顺滑的讲稿整理，而不是重新策划的教程文章。
        4. article_markdown 采用“标题 + 简短导语 + 原视频章节顺序 + 原视频总结”的结构。章节标题优先使用视频标题页、讲者明确说出的“第一招/第二招/第三招”等原始结构。
        5. transcript 和 analysis 中保留时间戳，便于人工回看核对；article_markdown 是最终分享文章，正文和标题中不要出现时间戳。
        6. 允许轻整理：去掉口头禅和明显重复，合并碎句，补足必要主语，让文本更适合阅读。
        7. 禁止新增视频未明确表达的观点、外部案例、外部建议、读者画像、编辑自创框架或“常见误区/实操清单/核心结论”等额外栏目。
        8. 认真阅读视频画面中的文字信息，尤其是提示词、提示词模板、参数、界面文案、对比前后的改写文本、屏幕上展示但没有被读出来的示例。把这些内容整理进 visual_text_references。
        9. 如果画面中有可复制的提示词或模板，article_markdown 必须在对应原视频章节附近自然写入，方便读者复制。不要把它们只放在 analysis 里。
        10. 提示词展示样式：
            - 有“原提示词/修改后/对比/前后变化”的内容时，优先用轻量对照格式，例如“👉 给你现成的提示词修改思路：”“❌ 原提示词（客观镜头）：...”“✅ 修改后（过肩镜头）：...”。
            - 多个修改版本时，每个版本都用“✅ 修改后（版本名）：...”单独成段。
            - 短提示词或单句提示词优先用普通段落、引用块或 ❌/✅ 标签，不要一律放进代码块。
            - 很长的完整提示词、需要保留多行格式的模板、参数块，才使用 Markdown 代码块；代码块必须写成 ```text 开头。
            - 只使用少量固定 emoji：👉、❌、✅、必要时 💡；不要让 emoji 喧宾夺主。
        11. 对画面文字只做忠实抄录和必要排版；看不清的部分不要猜，放到 quality_notes.uncertain_parts 或用“画面文字不清晰”说明。
        12. 额外给出 image_plan，用于后续本地抽取关键帧。每个关键帧选择原视频中画面信息量高、适合插入相邻原章节的位置。
        13. image_plan 的 caption 只描述画面本身或视频当时正在讲的内容，不要写扩展性结论。
        14. article_markdown 不要自行插入任何图片路径，脚本会根据 image_plan 抽取关键帧并插入图片。
        15. article_markdown 必须符合 Markdown 段落规则：不同自然段之间用一个空行分隔，不要只用单换行冒充换段。
        16. 不要为了显得生动而加入视频中无法确认的细节。

        JSON 结构必须是：
        {{
          "video_title": "string",
          "summary": "string",
          "transcript": [
            {{
              "start": "HH:MM:SS",
              "end": "HH:MM:SS",
              "speaker": "string",
              "text": "string"
            }}
          ],
          "analysis": {{
            "source_outline": [
              {{
                "start": "HH:MM:SS",
                "end": "HH:MM:SS",
                "title": "string",
                "what_was_said": ["string"],
                "visual_notes": ["string"]
              }}
            ],
            "visual_text_references": [
              {{
                "timestamp": "HH:MM:SS",
                "section_title": "string",
                "kind": "prompt|prompt_template|parameter|ui_text|comparison_text|other",
                "visible_text": "画面中可见、可复制的原文；尽量保留换行",
                "context": "这段画面文字在原视频中的用途或对应讲解点",
                "confidence": "high|medium|low"
              }}
            ],
            "tools_or_models_mentioned": ["string"],
            "source_examples": ["string"],
            "source_constraints_or_caveats": ["string"]
          }},
          "image_plan": [
            {{
              "timestamp": "HH:MM:SS",
              "section_title": "article_markdown 中最适合插入图片的原视频章节标题",
              "caption": "忠于原视频画面或讲解内容的短句"
            }}
          ],
          "article_markdown": "# 标题\\n\\n正文...",
          "quality_notes": {{
            "uncertain_parts": ["string"],
            "needs_human_review": ["string"]
          }}
        }}
        """
    ).strip()


def create_response(config: ArkConfig, file_id: str, prompt: str, timeout: int) -> dict[str, Any]:
    payload = {
        "model": config.selected_model,
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": prompt},
                    {"type": "input_video", "file_id": file_id},
                ],
            }
        ],
    }
    return http_json("POST", f"{config.base_url}/responses", config.api_key, payload, timeout)


def extract_text_from_response(response: dict[str, Any]) -> str:
    direct = response.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct

    chunks: list[str] = []
    output = response.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict):
                        text = part.get("text") or part.get("output_text")
                        if isinstance(text, str):
                            chunks.append(text)
            text = item.get("text")
            if isinstance(text, str):
                chunks.append(text)

    choices = response.get("choices")
    if isinstance(choices, list):
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            message = choice.get("message")
            if isinstance(message, dict):
                content = message.get("content")
                if isinstance(content, str):
                    chunks.append(content)
                elif isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and isinstance(part.get("text"), str):
                            chunks.append(part["text"])

    text = "\n".join(chunk for chunk in chunks if chunk.strip()).strip()
    if not text:
        raise ArkError(f"Could not extract text from Ark response: {json.dumps(response, ensure_ascii=False)[:1000]}")
    return text


def parse_model_json(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()

    try:
        parsed = load_model_json_candidate(stripped)
    except json.JSONDecodeError:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise ArkError(f"Model did not return parseable JSON. First 1000 chars: {text[:1000]}")
        try:
            parsed = load_model_json_candidate(stripped[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ArkError(f"Model JSON parse failed: {exc}. First 1000 chars: {text[:1000]}") from exc

    if not isinstance(parsed, dict):
        raise ArkError("Model JSON root must be an object.")
    return parsed


def load_model_json_candidate(candidate: str) -> Any:
    try:
        return json.loads(candidate)
    except json.JSONDecodeError as first_exc:
        repaired = escape_control_chars_inside_json_strings(candidate)
        if repaired == candidate:
            raise
        try:
            return json.loads(repaired)
        except json.JSONDecodeError as repaired_exc:
            raise repaired_exc from first_exc


def escape_control_chars_inside_json_strings(text: str) -> str:
    result: list[str] = []
    in_string = False
    escaped = False

    for char in text:
        if escaped:
            result.append(char)
            escaped = False
            continue

        if in_string and char == "\\":
            result.append(char)
            escaped = True
            continue

        if char == '"':
            in_string = not in_string
            result.append(char)
            continue

        if in_string:
            if char == "\n":
                result.append("\\n")
                continue
            if char == "\r":
                result.append("\\r")
                continue
            if char == "\t":
                result.append("\\t")
                continue
            if ord(char) < 0x20:
                result.append(f"\\u{ord(char):04x}")
                continue

        result.append(char)

    return "".join(result)


def write_outputs(out_dir: Path, model_data: dict[str, Any], manifest: dict[str, Any], frame_entries: list[dict[str, Any]]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    cleanup_legacy_outputs(out_dir)

    transcript = model_data.get("transcript", [])
    write_json(out_dir / "transcript.json", transcript)
    analysis = model_data.get("analysis", {})
    if isinstance(analysis, dict):
        analysis = dict(analysis)
        analysis["image_plan"] = model_data.get("image_plan", [])
        analysis["extracted_frames"] = frame_entries
    write_json(out_dir / "analysis.json", analysis)

    transcript_md = render_transcript_markdown(model_data)
    transcript_path = out_dir / "逐字稿.md"
    transcript_path.write_text(transcript_md, encoding="utf-8")

    article = model_data.get("article_markdown")
    if not isinstance(article, str) or not article.strip():
        raise ArkError("Model JSON did not include non-empty article_markdown.")
    article = normalize_article_markdown(article)
    article = normalize_markdown_code_fences(article)
    article = ensure_markdown_paragraph_spacing(article)
    article, image_placement_check = finalize_article_images(article, frame_entries, out_dir)
    article = normalize_markdown_code_fences(article)
    article = ensure_markdown_paragraph_spacing(article)
    article_format_check = validate_article_markdown_format(article)
    article_title = extract_article_title(article) or str(model_data.get("video_title") or "article")
    article_path = unique_article_path(out_dir, article_title)
    article_path.write_text(article.strip() + "\n", encoding="utf-8")

    manifest["article_title"] = article_title
    manifest["article_path"] = str(article_path)
    manifest["transcript_path"] = str(transcript_path)
    manifest["image_placement_check"] = image_placement_check
    manifest["article_format_check"] = article_format_check
    write_json(out_dir / "manifest.json", manifest)
    return article_path


def cleanup_legacy_outputs(out_dir: Path) -> None:
    legacy_article = out_dir / "article.md"
    if legacy_article.exists():
        legacy_article.unlink()

    legacy_frames = out_dir / "frames"
    if legacy_frames.exists() and legacy_frames.is_dir():
        for old_frame in legacy_frames.glob("frame_*.jpg"):
            old_frame.unlink()
        try:
            legacy_frames.rmdir()
        except OSError:
            pass


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def extract_article_title(article: str) -> str:
    for line in article.splitlines():
        match = re.match(r"^\s{0,3}#\s+(.+?)\s*$", line)
        if match:
            return match.group(1).strip().strip("#").strip()
    return ""


def unique_article_path(out_dir: Path, title: str) -> Path:
    safe_name = sanitize_filename(title) or "article"
    if safe_name == "逐字稿":
        safe_name = "文章"
    return out_dir / f"{safe_name}.md"


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned[:120].strip(" .")


def normalize_article_markdown(article: str) -> str:
    lines: list[str] = []
    for raw_line in article.strip().splitlines():
        line = raw_line.rstrip()
        line = re.sub(r"^(#{1,6}\s+)[「\[]?\d{1,2}:\d{2}(?::\d{2})?\s*[-–—~至到]\s*\d{1,2}:\d{2}(?::\d{2})?[」\]]?\s*", r"\1", line)
        line = re.sub(r"[「\[]\s*\d{1,2}:\d{2}(?::\d{2})?\s*[-–—~至到]\s*\d{1,2}:\d{2}(?::\d{2})?\s*[」\]]", "", line)
        line = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\s*[-–—~至到]\s*\d{1,2}:\d{2}(?::\d{2})?\b", "", line)
        line = re.sub(r"[「\[]\s*\d{1,2}:\d{2}(?::\d{2})?\s*[」\]]", "", line)
        line = re.sub(r"\s{2,}", " ", line).rstrip()
        lines.append(line)
    return "\n".join(lines).strip() + "\n"


def normalize_markdown_code_fences(markdown: str) -> str:
    lines: list[str] = []
    in_fence = False

    for raw_line in markdown.strip().splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            if not in_fence:
                suffix = stripped[3:].strip()
                lines.append("```text" if not suffix else raw_line.rstrip())
                in_fence = True
            else:
                lines.append("```")
                in_fence = False
            continue
        lines.append(raw_line.rstrip())

    return "\n".join(lines).strip() + "\n"


def ensure_markdown_paragraph_spacing(markdown: str) -> str:
    result: list[str] = []
    in_fence = False

    for raw_line in markdown.strip().splitlines():
        line = raw_line.rstrip()
        if result and should_insert_blank_line(result[-1], line, in_fence):
            result.append("")

        result.append(line)
        if is_fence_line(line):
            in_fence = not in_fence

    return re.sub(r"\n{3,}", "\n\n", "\n".join(result)).strip() + "\n"


def should_insert_blank_line(previous: str, current: str, in_fence: bool) -> bool:
    if in_fence:
        return False
    if not previous.strip() or not current.strip():
        return False

    previous_kind = markdown_line_kind(previous)
    current_kind = markdown_line_kind(current)

    if previous_kind == "fence" or current_kind == "fence":
        return True
    if previous_kind == current_kind and previous_kind in {"list", "table", "quote", "indented"}:
        return False
    if previous_kind == "list" and current_kind == "indented":
        return False
    if previous_kind == "table" and current_kind == "table":
        return False
    if previous_kind == "quote" and current_kind == "quote":
        return False
    if previous_kind == "paragraph" and current_kind == "paragraph":
        return True
    if "paragraph" in {previous_kind, current_kind}:
        return True
    return previous_kind in {"heading", "image", "hr"} or current_kind in {"heading", "image", "hr"}


def markdown_line_kind(line: str) -> str:
    stripped = line.strip()
    if not stripped:
        return "blank"
    if is_fence_line(stripped):
        return "fence"
    if re.match(r"^\s{0,3}#{1,6}\s+", line):
        return "heading"
    if re.match(r"^\s*!\[[^\]]*\]\([^)]+\)\s*$", line):
        return "image"
    if re.match(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$", line):
        return "hr"
    if re.match(r"^\s{0,3}(?:[-*+]|\d+[.)])\s+", line):
        return "list"
    if re.match(r"^\s{0,3}>\s?", line):
        return "quote"
    if re.match(r"^\s{0,3}\|", line):
        return "table"
    if line.startswith(("    ", "\t")):
        return "indented"
    return "paragraph"


def is_fence_line(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("```") or stripped.startswith("~~~")


def validate_article_markdown_format(article: str) -> dict[str, Any]:
    lines = article.splitlines()
    in_fence = False
    compact_paragraph_pairs: list[dict[str, Any]] = []
    unlabeled_code_fence_lines: list[int] = []

    for index in range(1, len(lines)):
        previous = lines[index - 1]
        current = lines[index]
        if is_fence_line(previous):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if (
            previous.strip()
            and current.strip()
            and markdown_line_kind(previous) == "paragraph"
            and markdown_line_kind(current) == "paragraph"
        ):
            compact_paragraph_pairs.append(
                {
                    "previous_line": index,
                    "current_line": index + 1,
                    "preview": current.strip()[:80],
                }
            )

    fence_open = False
    for index, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped.startswith("```"):
            continue
        if not fence_open:
            if stripped == "```":
                unlabeled_code_fence_lines.append(index)
            fence_open = True
        else:
            fence_open = False

    return {
        "passed": not compact_paragraph_pairs and not unlabeled_code_fence_lines,
        "compact_paragraph_pair_count": len(compact_paragraph_pairs),
        "compact_paragraph_pairs": compact_paragraph_pairs[:10],
        "unlabeled_code_fence_count": len(unlabeled_code_fence_lines),
        "unlabeled_code_fence_lines": unlabeled_code_fence_lines[:10],
    }


def insert_frames_into_article(article: str, frame_entries: list[dict[str, Any]]) -> str:
    if not frame_entries:
        return article

    pending = [entry for entry in frame_entries if entry.get("relative_path")]
    if not pending:
        return article

    lines = article.strip().splitlines()
    insert_before: dict[int, list[dict[str, Any]]] = {}
    insert_after: dict[int, list[dict[str, Any]]] = {}
    inserted_indexes: set[int] = set()

    for line_index, line in enumerate(lines):
        heading = normalize_heading(line)
        matches = [
            (entry_index, entry)
            for entry_index, entry in enumerate(pending)
            if entry_index not in inserted_indexes
            and heading
            and heading_matches(heading, str(entry.get("section_title", "")))
        ]
        for entry_index, entry in matches:
            inserted_indexes.add(entry_index)
            insert_after.setdefault(line_index, []).append(entry)

    first_h2 = find_first_h2_index(lines)
    for entry_index, entry in enumerate(pending):
        if entry_index in inserted_indexes:
            continue
        if is_intro_target(str(entry.get("section_title", ""))) and first_h2 is not None:
            inserted_indexes.add(entry_index)
            insert_before.setdefault(first_h2, []).append(entry)

    step_indexes = find_step_heading_indexes(lines)
    step_cursor = 0
    for entry_index, entry in enumerate(pending):
        if entry_index in inserted_indexes:
            continue
        if step_indexes:
            target_index = step_indexes[min(step_cursor, len(step_indexes) - 1)]
            step_cursor += 1
            inserted_indexes.add(entry_index)
            insert_after.setdefault(target_index, []).append(entry)
        else:
            target_index = first_h2 if first_h2 is not None else len(lines) - 1
            inserted_indexes.add(entry_index)
            insert_after.setdefault(target_index, []).append(entry)

    insert_after = spread_insertions_within_sections(lines, insert_after)

    result: list[str] = []
    for line_index, line in enumerate(lines):
        if line_index in insert_before:
            for entry in insert_before[line_index]:
                result.extend(["", render_frame_markdown(entry), ""])
        result.append(line)
        if line_index in insert_after:
            for entry in insert_after[line_index]:
                result.extend(["", render_frame_markdown(entry), ""])

    return "\n".join(result).strip() + "\n"


def finalize_article_images(article: str, frame_entries: list[dict[str, Any]], out_dir: Path) -> tuple[str, dict[str, Any]]:
    if not frame_entries:
        return article, validate_article_image_placement(article, frame_entries, out_dir)

    article_with_images = insert_frames_into_article(article, frame_entries)
    check = validate_article_image_placement(article_with_images, frame_entries, out_dir)
    check["auto_adjusted"] = False

    if check["passed"]:
        return article_with_images, check

    redistributed = insert_frames_evenly(strip_markdown_images(article_with_images), frame_entries)
    redistributed_check = validate_article_image_placement(redistributed, frame_entries, out_dir)
    redistributed_check["auto_adjusted"] = True
    redistributed_check["previous_issues"] = check["issues"]
    if image_check_score(redistributed_check) <= image_check_score(check):
        return redistributed, redistributed_check
    check["auto_adjusted"] = False
    return article_with_images, check


def validate_article_image_placement(article: str, frame_entries: list[dict[str, Any]], out_dir: Path) -> dict[str, Any]:
    lines = article.splitlines()
    refs = extract_markdown_image_refs(article)
    issues: list[str] = []

    if "frames/" in article:
        issues.append("article_contains_legacy_frames_path")

    missing_assets = [
        ref
        for ref in refs
        if ref.startswith("assets/") and not (out_dir / ref.replace("/", os.sep)).exists()
    ]
    if missing_assets:
        issues.append("article_references_missing_assets")

    non_asset_refs = [ref for ref in refs if not ref.startswith("assets/")]
    if non_asset_refs:
        issues.append("article_contains_non_assets_image_paths")

    italic_caption_lines = [line for line in lines if re.match(r"^\s*\*[^*].+\*\s*$", line)]
    if italic_caption_lines:
        issues.append("article_contains_extra_italic_image_captions")

    max_consecutive_images = max_consecutive_markdown_images(lines)
    if max_consecutive_images > 1:
        issues.append("images_are_stacked_without_text_between")

    sections = sections_for_image_lines(lines)
    image_count = len(refs)
    distinct_sections = len({section for section in sections if section})
    section_counts: dict[str, int] = {}
    for section in sections:
        section_counts[section or "intro"] = section_counts.get(section or "intro", 0) + 1

    headings = [normalize_heading(line) for line in lines if re.match(r"^\s{0,3}#{2,6}\s+", line)]
    heading_count = len([heading for heading in headings if heading])
    expected_sections = min(image_count, max(1, min(heading_count + 1, 3)))
    if image_count >= 3 and distinct_sections < expected_sections:
        issues.append("images_are_too_concentrated")

    max_section_images = max(section_counts.values(), default=0)
    if image_count >= 4 and max_section_images > max(2, (image_count + 1) // 2):
        issues.append("one_section_has_too_many_images")

    return {
        "passed": not issues,
        "issues": issues,
        "image_count": image_count,
        "expected_frame_count": len(frame_entries),
        "distinct_sections_with_images": distinct_sections,
        "section_image_counts": section_counts,
        "missing_assets": missing_assets,
        "non_assets_image_paths": non_asset_refs,
        "italic_caption_line_count": len(italic_caption_lines),
        "max_consecutive_image_count": max_consecutive_images,
    }


def max_consecutive_markdown_images(lines: list[str]) -> int:
    current = 0
    maximum = 0
    for line in lines:
        if re.match(r"^\s*!\[[^\]]*\]\([^)]+\)\s*$", line):
            current += 1
            maximum = max(maximum, current)
            continue
        if line.strip():
            current = 0
    return maximum


def extract_markdown_image_refs(article: str) -> list[str]:
    return [match.group(1).strip() for match in re.finditer(r"!\[[^\]]*\]\(([^)]+)\)", article)]


def sections_for_image_lines(lines: list[str]) -> list[str]:
    current_section = "intro"
    sections: list[str] = []
    for line in lines:
        heading = normalize_heading(line)
        if heading and re.match(r"^\s{0,3}#{2,6}\s+", line):
            current_section = heading
        if re.match(r"^\s*!\[[^\]]*\]\([^)]+\)\s*$", line):
            sections.append(current_section)
    return sections


def strip_markdown_images(article: str) -> str:
    lines = [
        line
        for line in article.splitlines()
        if not re.match(r"^\s*!\[[^\]]*\]\([^)]+\)\s*$", line)
    ]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() + "\n"


def insert_frames_evenly(article: str, frame_entries: list[dict[str, Any]]) -> str:
    lines = article.strip().splitlines()
    if not lines:
        return article

    heading_indexes = find_content_heading_indexes(lines)
    first_h2 = find_first_h2_index(lines)
    insert_before: dict[int, list[dict[str, Any]]] = {}
    insert_after: dict[int, list[dict[str, Any]]] = {}

    content_frames = [entry for entry in frame_entries if entry.get("relative_path")]
    non_intro_frames: list[dict[str, Any]] = []
    for entry in content_frames:
        section_title = str(entry.get("section_title", ""))
        if is_intro_target(section_title) and first_h2 is not None:
            insert_before.setdefault(first_h2, []).append(entry)
        else:
            non_intro_frames.append(entry)

    targets = heading_indexes or ([first_h2] if first_h2 is not None else [len(lines) - 1])
    for index, entry in enumerate(non_intro_frames):
        target = targets[min(index, len(targets) - 1)]
        insert_after.setdefault(target, []).append(entry)

    insert_after = spread_insertions_within_sections(lines, insert_after)

    result: list[str] = []
    for line_index, line in enumerate(lines):
        if line_index in insert_before:
            for entry in insert_before[line_index]:
                result.extend(["", render_frame_markdown(entry), ""])
        result.append(line)
        if line_index in insert_after:
            for entry in insert_after[line_index]:
                result.extend(["", render_frame_markdown(entry), ""])
    return "\n".join(result).strip() + "\n"


def spread_insertions_within_sections(
    lines: list[str], insert_after: dict[int, list[dict[str, Any]]]
) -> dict[int, list[dict[str, Any]]]:
    spread: dict[int, list[dict[str, Any]]] = {}
    for base_index, entries in insert_after.items():
        if len(entries) <= 1:
            spread.setdefault(base_index, []).extend(entries)
            continue

        targets = image_targets_within_section(lines, base_index, len(entries))
        for entry, target in zip(entries, targets):
            spread.setdefault(target, []).append(entry)
    return spread


def image_targets_within_section(lines: list[str], base_index: int, count: int) -> list[int]:
    candidates = content_break_indexes_in_section(lines, base_index)
    if not candidates:
        return [base_index] * count

    targets = [base_index]
    remaining = count - 1
    if remaining <= 0:
        return targets

    if remaining == 1:
        targets.append(candidates[0])
        return targets[:count]

    if remaining >= len(candidates):
        targets.extend(candidates[:remaining])
    else:
        for offset in range(remaining):
            candidate_index = min(len(candidates) - 1, round(offset * (len(candidates) - 1) / (remaining - 1)))
            targets.append(candidates[candidate_index])
    return targets[:count]


def content_break_indexes_in_section(lines: list[str], base_index: int) -> list[int]:
    section_end = len(lines)
    for index in range(base_index + 1, len(lines)):
        if re.match(r"^\s{0,3}#{2,6}\s+", lines[index]):
            section_end = index
            break

    candidates: list[int] = []
    in_fence = False
    for index in range(base_index + 1, section_end):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            continue

        fence = is_fence_line(line)
        if fence:
            if in_fence:
                candidates.append(index)
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if markdown_line_kind(line) in {"heading", "image", "hr"}:
            continue

        next_line = lines[index + 1] if index + 1 < section_end else ""
        if not next_line.strip() or re.match(r"^\s{0,3}#{2,6}\s+", next_line):
            candidates.append(index)

    return candidates


def find_content_heading_indexes(lines: list[str]) -> list[int]:
    return [
        index
        for index, line in enumerate(lines)
        if re.match(r"^\s{0,3}#{2,6}\s+", line)
    ]


def image_check_score(check: dict[str, Any]) -> int:
    return len(check.get("issues", [])) * 10 + int(check.get("image_count", 0) == 0)


def normalize_heading(line: str) -> str:
    match = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*$", line)
    if not match:
        return ""
    return re.sub(r"\s+", "", match.group(1).strip().strip("#"))


def heading_matches(heading: str, target: str) -> bool:
    normalized_target = re.sub(r"\s+", "", target.strip().strip("#"))
    if not normalized_target:
        return False
    heading_step = extract_step_label(heading)
    target_step = extract_step_label(normalized_target)
    if target_step and not heading_step:
        return False
    if heading_step and target_step and heading_step == target_step:
        return True
    if heading == normalized_target or heading in normalized_target or normalized_target in heading:
        return True
    if normalized_target in {"总结", "最后总结"} and heading in {"总结", "最后总结"}:
        return True
    return False


def extract_step_label(text: str) -> str:
    match = re.search(r"第[一二三四五六七八九十百千万0-9]+[步招]", text)
    return match.group(0) if match else ""


def is_intro_target(target: str) -> bool:
    normalized = re.sub(r"\s+", "", target.strip())
    return normalized in {"导语", "开头", "引言", "开篇", "引入", "课程引入", "开场", "片头"} or normalized.startswith(("导语", "引入", "开篇", "课程引入", "开场", "片头"))


def find_first_h2_index(lines: list[str]) -> int | None:
    for index, line in enumerate(lines):
        if re.match(r"^\s{0,3}##\s+", line):
            return index
    return None


def find_step_heading_indexes(lines: list[str]) -> list[int]:
    return [
        index
        for index, line in enumerate(lines)
        if re.match(r"^\s{0,3}#{2,6}\s+", line) and extract_step_label(normalize_heading(line))
    ]


def find_first_heading_index(lines: list[str], text: str) -> int | None:
    for index, line in enumerate(lines):
        if normalize_heading(line) == text:
            return index
    return None


def render_frame_markdown(entry: dict[str, Any]) -> str:
    path = str(entry.get("relative_path", "")).replace("\\", "/")
    caption = str(entry.get("caption", "")).strip() or "关键画面"
    return f"![{caption}]({path})"


def render_transcript_markdown(model_data: dict[str, Any]) -> str:
    lines: list[str] = []

    transcript = model_data.get("transcript", [])
    if isinstance(transcript, list):
        for item in transcript:
            if not isinstance(item, dict):
                continue
            start = item.get("start", "")
            end = item.get("end", "")
            text = item.get("text", "")
            stamp = f"{start}-{end}".strip("-")
            prefix = f"**[{stamp}]**" if stamp else "**[时间未知]**"
            lines.append(f"{prefix} {text}".rstrip())
            lines.append("")

    return "\n".join(lines).strip() + "\n"


def extract_audio(video_path: Path, out_dir: Path) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ConfigError("--extract-audio requires ffmpeg on PATH.")
    audio_dir = out_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    audio_path = audio_dir / "audio.wav"
    command = [
        ffmpeg,
        "-y",
        "-i",
        str(video_path),
        "-vn",
        "-acodec",
        "pcm_s16le",
        "-ar",
        "16000",
        "-ac",
        "1",
        str(audio_path),
    ]
    subprocess.run(command, check=True)
    return audio_path


def parse_timestamp_to_seconds(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    match = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}(?:\.\d+)?))?", value.strip())
    if not match:
        return None
    first = int(match.group(1))
    second = int(match.group(2))
    third = match.group(3)
    if third is None:
        return float(first * 60 + second)
    return float(first * 3600 + second * 60 + float(third))


def format_seconds_for_ffmpeg(seconds: float) -> str:
    whole = int(max(0, seconds))
    millis = int(round((max(0, seconds) - whole) * 1000))
    hours = whole // 3600
    minutes = (whole % 3600) // 60
    secs = whole % 60
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def extract_keyframes(video_path: Path, out_dir: Path, model_data: dict[str, Any], max_frames: int) -> list[dict[str, Any]]:
    if max_frames <= 0:
        return []
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        print("warning: ffmpeg not found; article will be generated without keyframe images.", file=sys.stderr)
        return []

    candidates = build_frame_candidates(model_data, max_frames)
    if not candidates:
        return []

    assets_dir = out_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    for old_frame in assets_dir.glob("frame_*.jpg"):
        old_frame.unlink()
    entries: list[dict[str, Any]] = []
    for index, candidate in enumerate(candidates, start=1):
        seconds = candidate["seconds"]
        frame_path = assets_dir / f"frame_{index:03d}_{int(seconds):06d}s.jpg"
        command = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            format_seconds_for_ffmpeg(seconds),
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            "-vf",
            "scale=1280:-2",
            str(frame_path),
        ]
        try:
            subprocess.run(command, check=True)
        except subprocess.CalledProcessError as exc:
            print(f"warning: failed to extract frame at {candidate['timestamp']}: {exc}", file=sys.stderr)
            continue
        entries.append(
            {
                "timestamp": candidate["timestamp"],
                "seconds": seconds,
                "section_title": candidate.get("section_title", ""),
                "caption": candidate.get("caption", ""),
                "path": str(frame_path),
                "relative_path": str(frame_path.relative_to(out_dir)).replace("\\", "/"),
            }
        )
    return entries


def build_frame_candidates(model_data: dict[str, Any], max_frames: int) -> list[dict[str, Any]]:
    raw_plan = model_data.get("image_plan")
    candidates: list[dict[str, Any]] = []
    if isinstance(raw_plan, list):
        for item in raw_plan:
            if not isinstance(item, dict):
                continue
            seconds = parse_timestamp_to_seconds(item.get("timestamp"))
            if seconds is None:
                continue
            candidates.append(
                {
                    "timestamp": item.get("timestamp", ""),
                    "seconds": seconds,
                    "section_title": item.get("section_title", ""),
                    "caption": item.get("caption", "") or item.get("section_title", ""),
                }
            )

    if not candidates:
        analysis = model_data.get("analysis")
        outline = None
        if isinstance(analysis, dict):
            outline = analysis.get("source_outline") or analysis.get("chapter_outline")
        if isinstance(outline, list):
            for item in outline:
                if not isinstance(item, dict):
                    continue
                seconds = parse_timestamp_to_seconds(item.get("start"))
                if seconds is None:
                    continue
                candidates.append(
                    {
                        "timestamp": item.get("start", ""),
                        "seconds": seconds + 1,
                        "section_title": item.get("title", ""),
                        "caption": item.get("title", "") or "关键画面",
                    }
                )

    return select_balanced_frame_candidates(candidates, max_frames)


def select_balanced_frame_candidates(candidates: list[dict[str, Any]], max_frames: int) -> list[dict[str, Any]]:
    ordered = sorted(candidates, key=lambda item: item["seconds"])
    selected: list[dict[str, Any]] = []
    seen_sections: set[str] = set()

    for candidate in ordered:
        section = frame_section_key(str(candidate.get("section_title", "")))
        if section in seen_sections:
            continue
        if is_near_existing_frame(candidate, selected):
            continue
        selected.append(candidate)
        seen_sections.add(section)
        if len(selected) >= max_frames:
            return selected

    for candidate in ordered:
        if candidate in selected:
            continue
        if is_near_existing_frame(candidate, selected):
            continue
        selected.append(candidate)
        if len(selected) >= max_frames:
            break
    return sorted(selected, key=lambda item: item["seconds"])


def frame_section_key(section_title: str) -> str:
    normalized = re.sub(r"\s+", "", section_title.strip())
    if is_intro_target(normalized):
        return "intro"
    if "总结" in normalized or "结尾" in normalized:
        return "summary"
    step = extract_step_label(normalized)
    if step:
        return step
    return normalized or "unknown"


def is_near_existing_frame(candidate: dict[str, Any], selected: list[dict[str, Any]]) -> bool:
    return any(abs(candidate["seconds"] - existing["seconds"]) < 5 for existing in selected)


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze a local MP4 tutorial with Volcengine Ark video understanding.",
    )
    parser.add_argument("video", nargs="?", help="Path to a local MP4 video.")
    parser.add_argument("--out", default="", help="Output directory. Defaults to outputs/<video-stem>.")
    parser.add_argument("--lang", default="zh", help="Output language, default: zh.")
    parser.add_argument("--dry-run", action="store_true", help="Validate local file and Ark configuration without uploading.")
    parser.add_argument("--extract-audio", action="store_true", help="Also extract audio/audio.wav with ffmpeg.")
    parser.add_argument("--no-keyframes", action="store_true", help="Do not extract keyframes or insert images into the article file.")
    parser.add_argument("--max-keyframes", type=positive_int, default=6, help="Maximum keyframes to insert into the article file. Default upper limit: 6; adjust by article length and visual density.")
    parser.add_argument("--timeout", type=positive_int, default=600, help="HTTP timeout in seconds, default: 600.")
    parser.add_argument("--max-upload-mb", type=positive_int, default=2048, help="Maximum video size to upload, default: 2048.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.video:
        print("error: video path is required", file=sys.stderr)
        return 2

    video_path = Path(args.video).expanduser().resolve()
    if not video_path.exists():
        print(f"error: video not found: {video_path}", file=sys.stderr)
        return 2
    if not video_path.is_file():
        print(f"error: video path is not a file: {video_path}", file=sys.stderr)
        return 2
    if video_path.suffix.lower() != ".mp4":
        print(f"error: expected an .mp4 file, got: {video_path.suffix}", file=sys.stderr)
        return 2

    max_bytes = args.max_upload_mb * 1024 * 1024
    if video_path.stat().st_size > max_bytes:
        print(f"error: video is larger than --max-upload-mb={args.max_upload_mb}", file=sys.stderr)
        return 2

    try:
        config = load_config(require_key=True)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    out_dir = Path(args.out).expanduser().resolve() if args.out else (SKILL_ROOT / "outputs" / video_path.stem).resolve()
    metadata = collect_sidecar_metadata(video_path)

    if args.dry_run:
        print("Dry run OK")
        print(f"Video: {video_path}")
        print(f"Size: {video_path.stat().st_size / 1024 / 1024:.2f} MB")
        print(f"Output: {out_dir}")
        print(f"Ark base URL: {config.base_url}")
        print(f"Model source: {config.selected_model_source}")
        print(f"Model or endpoint: {config.selected_model}")
        print(f"Sidecars: {', '.join(metadata.get('sidecars', {}).keys()) or 'none'}")
        print(f"Keyframes: {'disabled' if args.no_keyframes else f'up to {args.max_keyframes}'}")
        return 0

    start_time = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)

    audio_path = None
    if args.extract_audio:
        audio_path = extract_audio(video_path, out_dir)

    try:
        print(f"Uploading video to Ark Files API: {video_path.name}")
        upload_response = upload_file(config, video_path, args.timeout)
        file_id = find_file_id(upload_response)

        wait_for_file_ready(config, file_id, args.timeout)

        print(f"Calling Ark Responses API with {config.selected_model_source}: {config.selected_model}")
        prompt = build_prompt(video_path, args.lang, metadata)
        response = create_response(config, file_id, prompt, args.timeout)
        text = extract_text_from_response(response)
        model_data = parse_model_json(text)
    except (ArkError, ConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    frame_entries: list[dict[str, Any]] = []
    if not args.no_keyframes:
        frame_entries = extract_keyframes(video_path, out_dir, model_data, args.max_keyframes)

    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "video": str(video_path),
        "output_dir": str(out_dir),
        "ark_base_url": config.base_url,
        "model_source": config.selected_model_source,
        "model_or_endpoint": config.selected_model,
        "uploaded_file_id": file_id,
        "sidecar_metadata": metadata,
        "keyframes": frame_entries,
        "audio_path": str(audio_path) if audio_path else None,
        "elapsed_seconds": round(time.time() - start_time, 2),
    }

    try:
        article_path = write_outputs(out_dir, model_data, manifest, frame_entries)
    except ArkError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Done: {out_dir}")
    print(f"Article: {article_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
