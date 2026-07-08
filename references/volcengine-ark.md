# 火山方舟调用说明

维护 `scripts/analyze_video.py`、调整模型配置或排查方舟请求问题时，先阅读本文件。

## 配置项

- `ARK_API_KEY`：真实分析时必填。缺失时脚本应清晰报错，不能生成伪结果。
- `ARK_BASE_URL`：默认值为 `https://ark.cn-beijing.volces.com/api/v3`。
- `ARK_ENDPOINT_ID`：存在时优先使用，适合方舟控制台中按 endpoint 调用的部署。
- `ARK_MODEL`：当 `ARK_ENDPOINT_ID` 为空时使用，默认值为 `doubao-seed-2-1-pro-260628`。

优先级：`ARK_ENDPOINT_ID` > `ARK_MODEL`。

## 请求流程

本 skill 面向本地 MP4 文件。真实分析时，优先走方舟 Files API 上传文件，再调用 Responses API 做视频理解：

1. 使用 `POST /files` 上传本地视频，表单字段包含 `purpose=user_data`。
2. 从上传响应中读取 `file_id`。
3. 轮询 `GET /files/{file_id}`，直到文件状态不再是 `processing`、`pending` 等临时状态。
4. 使用选中的 endpoint id 或模型名调用 `POST /responses`。
5. 在同一个用户消息中放入文本指令和视频输入：
   - 文本指令：`{"type": "input_text", "text": "..."}`
   - 视频输入：`{"type": "input_video", "file_id": "..."}`
6. 从 Responses API 返回中提取模型文本，再解析为 JSON。

## 响应兼容

方舟兼容 OpenAI 风格接口，但不同版本或模式的响应结构可能略有差异。脚本应尽量兼容以下文本位置：

- `output_text`
- `output[].content[].text`
- `output[].content[].output_text`
- `choices[].message.content`

视频画面文字和提示词可能包含多行内容。模型有时会把真实换行放进 JSON 字符串里，脚本需要容错处理，避免因为多行提示词导致整次解析失败。

## 维护约定

- 修改 API 字段、上传参数或视频输入格式前，先查阅火山方舟当前官方文档，尤其是视频理解、Files API 和 Responses API。
- 保留 `--dry-run` 的清晰配置检查路径：dry run 只验证本地文件和方舟配置，不上传视频、不生成伪输出。
- 无 `ARK_API_KEY` 时必须明确报错。
- 不要默认抽帧做视频理解；v1 的语义理解由方舟视频模型直接处理 MP4。
- 关键帧只用于最终文章配图，由本地 `ffmpeg` 在模型返回 `image_plan` 后抽取。

## PowerShell 路径提示

Windows PowerShell 中，本地路径如果包含中文、空格或中文引号，优先用单引号包裹：

```powershell
python scripts/analyze_video.py 'path\to\your video.mp4' --dry-run
```

双引号容易和路径中的中文引号混在一起，排查路径问题时优先改用单引号。
