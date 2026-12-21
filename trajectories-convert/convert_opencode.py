"""将 OpenCode 原生会话转换为 ms-swift Agent 格式。

在项目根目录运行
    python3 trajectories-convert/convert_opencode.py trajectories-convert/examples/opencode/session.json

将转换结果保存为 JSON
    python3 trajectories-convert/convert_opencode.py trajectories-convert/examples/opencode/session.json > converted.json

在代码中调用
    result = OpenCodeTrajectoryConverter(input_data).convert()

"""
import argparse
import json
from pathlib import Path


class OpenCodeTrajectoryConverter:
    """将传入的 OpenCode 原生会话数据转换为 ms-swift 轨迹。"""

    def __init__(self, input_data):
        """保存原生会话字典，供 convert() 逐条读取消息。"""
        self.input_data = input_data

    def convert(self):
        """转换系统提示、消息和工具交互，返回轨迹字典。"""
        messages = [
            {"role": "system", "content": item["content"]}
            for item in self.input_data.get("system", [])
        ]
        images = []
        for message in self.input_data["messages"]:
            role = message["info"]["role"]
            parts = message["parts"]
            text = self._parts_content(parts, images)
            if role in ("user", "system"):
                messages.append({"role": role, "content": text})
                continue
            reasoning = "".join(part["text"] for part in parts if part["type"] == "reasoning")
            content = f"<think>\n{reasoning}\n</think>\n\n{text}" if reasoning else text
            if content:
                messages.append({"role": "assistant", "content": content})

            tools = [part for part in parts if part["type"] == "tool"]
            # 并发工具先写全部调用，再按相同顺序写入返回结果。
            for tool in tools:
                call = {"name": tool["tool"], "arguments": tool["state"]["input"]}
                messages.append({"role": "tool_call", "content": json.dumps(call, ensure_ascii=False)})
            for tool in tools:
                state = tool["state"]
                if state["status"] == "completed":
                    output = state["output"]
                else:
                    metadata = state.get("metadata", {})
                    # 工具中断时保留已有回显，其余错误保留原始错误文本。
                    if metadata.get("interrupted") and isinstance(metadata.get("output"), str):
                        output = metadata["output"]
                    else:
                        output = state["error"]
                output = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
                # 工具返回的图片附件与文本一起保留。
                output += self._parts_content(state.get("attachments", []), images)
                messages.append({"role": "tool_response", "content": output})

        result = {
            "messages": messages,
            "tools": json.dumps(self.input_data.get("tools", []), ensure_ascii=False),
        }
        if images:
            result["images"] = images
        return result

    @staticmethod
    def _parts_content(parts, images):
        """按原顺序拼接文本和图片占位符，同时收集原始图片地址。"""
        text = []
        for part in parts:
            if part["type"] == "text" and not part.get("ignored"):
                text.append(part["text"])
            elif part["type"] == "file":
                if not part["mime"].startswith("image/"):
                    raise ValueError(f"不支持的附件类型：{part['mime']}")
                images.append(part["url"])
                text.append("<image>")
        return "".join(text)


def main():
    """读取会话及请求快照，调用转换器并打印转换结果。"""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("session", type=Path, help="OpenCode 原生会话 JSON 文件")
    args = parser.parse_args()
    input_data = json.loads(args.session.read_text(encoding="utf-8"))
    # 华为项目将实际模型请求归档在 metadata.json 的 model_inputs 中。
    inputs = None
    metadata_path = args.session.parent / "metadata.json"
    if metadata_path.exists():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        inputs = metadata.get("model_inputs")
    inputs_path = args.session.parent / "session.inputs.json"
    if inputs_path.exists():
        inputs = json.loads(inputs_path.read_text(encoding="utf-8"))
    if inputs:
        snapshot = inputs["snapshots"][inputs["requests"][0]["snapshot"]]
        input_data["system"] = snapshot["system"]
        input_data["tools"] = snapshot["tools"]
    result = OpenCodeTrajectoryConverter(input_data).convert()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
