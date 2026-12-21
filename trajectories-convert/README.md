# 轨迹提交格式

所有评测和外部提交统一使用 ms-swift Agent 格式。一条完整会话对应一个轨迹 JSON 对象，使用 UTF-8 编码。

## 字段

| 字段 | 类型 | 要求 |
| --- | --- | --- |
| `messages` | 数组 | 按对话顺序排列，每条消息有 `role` 和字符串类型的 `content`。 |
| `tools` | 字符串 | 内容是工具定义数组的 JSON 序列化结果。无工具时填写字符串 `"[]"`。 |
| `images` | 字符串数组 | 有图片时提供，按 `<image>` 出现顺序排列，数量与占位符一致。支持本地路径、URL 和 data URL。 |

工具定义采用 `{"type":"function","function":{"name":"工具名","description":"说明","parameters":{...}}}`。调用的 `arguments` 保存原生输入对象。

| `role` | `content` |
| --- | --- |
| `system` | 实际系统提示。 |
| `user` | 用户输入，图片位置使用 `<image>`。 |
| `assistant` | 模型的文本输出，思考内容放在 `<think>\n...\n</think>\n\n` 中。 |
| `tool_call` | JSON 字符串，包含 `name` 和 `arguments`。 |
| `tool_response` | 工具返回文本。结构化返回写为 JSON 字符串，图片位置使用 `<image>`。 |

并发调用先连续写出全部 `tool_call`，再按相同调用顺序写出全部 `tool_response`。原生错误文本和工具中断时已有的回显保存在 `tool_response`。

转换保留完整会话及已有思考内容，返回 `messages`、`tools` 和有图片时的 `images`。

## 示例

五条格式样本位于 [examples/demo.jsonl](examples/demo.jsonl)，行号与下面五种情况一致。下列 JSON 展开显示便于阅读，实际 JSONL 每条样本占一行。

### 纯文本

```json
{
  "messages": [
    {
      "role": "user",
      "content": "你好"
    },
    {
      "role": "assistant",
      "content": "你好，有什么可以帮你？"
    }
  ],
  "tools": "[]"
}
```

### 带思考内容

```json
{
  "messages": [
    {
      "role": "user",
      "content": "计算 1 + 1"
    },
    {
      "role": "assistant",
      "content": "<think>\n将两个整数相加。\n</think>\n\n2"
    }
  ],
  "tools": "[]"
}
```

### 单次工具调用

```json
{
  "messages": [
    {
      "role": "user",
      "content": "读取配置文件"
    },
    {
      "role": "tool_call",
      "content": "{\"name\": \"read_file\", \"arguments\": {\"path\": \"config.toml\"}}"
    },
    {
      "role": "tool_response",
      "content": "enabled = true\n"
    },
    {
      "role": "assistant",
      "content": "配置已启用。"
    }
  ],
  "tools": "[{\"type\": \"function\", \"function\": {\"name\": \"read_file\", \"description\": \"Read a UTF-8 text file.\", \"parameters\": {\"type\": \"object\", \"properties\": {\"path\": {\"type\": \"string\"}}, \"required\": [\"path\"]}}}]"
}
```

### 并发工具调用

```json
{
  "messages": [
    {
      "role": "user",
      "content": "比较两个配置文件"
    },
    {
      "role": "tool_call",
      "content": "{\"name\": \"read_file\", \"arguments\": {\"path\": \"a.toml\"}}"
    },
    {
      "role": "tool_call",
      "content": "{\"name\": \"read_file\", \"arguments\": {\"path\": \"b.toml\"}}"
    },
    {
      "role": "tool_response",
      "content": "enabled = true\n"
    },
    {
      "role": "tool_response",
      "content": "enabled = false\n"
    },
    {
      "role": "assistant",
      "content": "a 已启用，b 已关闭。"
    }
  ],
  "tools": "[{\"type\": \"function\", \"function\": {\"name\": \"read_file\", \"description\": \"Read a UTF-8 text file.\", \"parameters\": {\"type\": \"object\", \"properties\": {\"path\": {\"type\": \"string\"}}, \"required\": [\"path\"]}}}]"
}
```

### 带图轨迹

本例包含用户截图和工具返回截图，使用内嵌的 1×1 PNG 作为格式样例。两处 `<image>` 分别对应 `images` 的第一项和第二项。

```json
{
  "messages": [
    {
      "role": "system",
      "content": "你是一个助手，使用工具完成任务并用中文回答。"
    },
    {
      "role": "user",
      "content": "读取配置文件并查看当前界面，然后汇总。<image>"
    },
    {
      "role": "assistant",
      "content": "<think>\n可以同时读取配置并获取新的界面截图。\n</think>\n\n我先并行读取文件和获取截图。"
    },
    {
      "role": "tool_call",
      "content": "{\"name\": \"read_file\", \"arguments\": {\"path\": \"config.toml\"}}"
    },
    {
      "role": "tool_call",
      "content": "{\"name\": \"capture_screen\", \"arguments\": {}}"
    },
    {
      "role": "tool_response",
      "content": "enabled = true\n"
    },
    {
      "role": "tool_response",
      "content": "Screenshot saved.<image>"
    },
    {
      "role": "assistant",
      "content": "配置已启用，界面截图已获取。"
    }
  ],
  "tools": "[{\"type\": \"function\", \"function\": {\"name\": \"read_file\", \"description\": \"Read a UTF-8 text file.\", \"parameters\": {\"type\": \"object\", \"properties\": {\"path\": {\"type\": \"string\"}}, \"required\": [\"path\"]}}}, {\"type\": \"function\", \"function\": {\"name\": \"capture_screen\", \"description\": \"Capture the current screen.\", \"parameters\": {\"type\": \"object\", \"properties\": {}}}}]",
  "images": [
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
  ]
}
```

## OpenCode 原生会话转换

独立转换脚本为 [convert_opencode.py](convert_opencode.py)，移植自华为 agent project 的 `convert_opencode_traj_to_sft.py`。

| 输入 | 用途 |
| --- | --- |
| `session.json` | OpenCode 原生导出的 `info` 和 `messages[].info/parts`。单文件输入可使用其他文件名。 |
| `session.inputs.json` | 归档实际请求输入时提供，用首个 `requests[].snapshot` 查找 `snapshots` 中的 `system` 和 `tools`。 |
| `metadata.json` 中的 `model_inputs` | 华为项目实际采集目录中的请求快照，读取其中首轮 `system` 和 `tools`。 |

请求归档与会话 JSON 放在同一目录。命令行读取会话内容，并将请求快照中的 `system`、`tools` 加入 `input_data`，再调用 `OpenCodeTrajectoryConverter(input_data).convert()`。图片地址保留原始值。

### 信息保留范围

转换保留用户输入、助手正文、思考内容、工具名称与参数、工具返回及错误文本、首轮系统提示和工具定义，以及图片地址。

正文和思考片段分别拼接，并发工具按全部调用、全部返回排列。原生分片边界、逐项时间顺序、消息和调用 ID、时间戳、token 与费用、模型采样参数、结束原因、评分、工具内部元数据及截断标记保留在原始归档中。标记为 `ignored` 的文本会跳过，工具回显采用原生记录中的内容。

请求快照读取首轮 `system` 和 `tools`。后续快照变更和每次请求的 `extra_messages` 保留在原始请求归档中。

类直接接收字典，调用方式如下。

```python
result = OpenCodeTrajectoryConverter(input_data).convert()
```

`input_data["messages"]` 是原生消息列表，`input_data["system"]` 是系统提示列表，`input_data["tools"]` 是工具定义列表。

OpenCode 字段映射如下。

| 原生字段 | ms-swift 输出 |
| --- | --- |
| 请求快照中的 `system[].content` | `system` 消息。 |
| 请求快照中的 `tools` | JSON 字符串类型的 `tools`。 |
| `parts` 中的 `text` | 对应角色的文本，按原顺序拼接。 |
| `parts` 中的 `reasoning` | `assistant` 消息中的 `<think>` 内容。 |
| `tool` 部分的 `tool`、`state.input` | `tool_call.content` 中的 `name`、`arguments`。 |
| `state.output`、`state.error`、中断回显 | `tool_response.content`。 |
| 图片 `file` 部分、工具图片附件 | `<image>` 占位符和 `images`。 |

示例输入位于 [examples/opencode](examples/opencode)，转换结果与五条样本的最后一条一致。

```bash
# 转换一个 OpenCode 原生会话 JSON 文件。
python3 trajectories-convert/convert_opencode.py trajectories-convert/examples/opencode/session.json

# 将打印出的轨迹保存为 JSON 文件。
python3 trajectories-convert/convert_opencode.py trajectories-convert/examples/opencode/session.json > converted.json
```

在项目根目录执行以上命令。脚本只使用 Python 标准库，打印转换后的轨迹 JSON。

规范依据 [ms-swift Agent 文档](https://github.com/modelscope/ms-swift/blob/main/docs/source_en/Instruction/Agent-support.md)。
