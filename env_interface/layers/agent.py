"""agent 层：管理分支 OpenCode 配置（environment/opencode.json）与 task.md 中的 agent 时限。

agent 层的参数有两类去处。
agent_timeout_sec 不单独落文件：InitialStateLayer 写 task.md 时调本模块的 set_timeout，
  把它写进原题 YAML 头的 agent.timeout_sec（到时切断执行并进入判分）。
agent_model、agent_permissions、opencode_config 则由 AgentLayer.apply 合并进分支的 environment/opencode.json，
  并在 Dockerfile 里追加一行 COPY，把它放到容器里 OpenCode 的工作目录。

opencode.json 只放分支专属的配置。
模型通道（providers、baseURL、密钥所在的环境变量名）由 run_skillbench 通过 OPENCODE_CONFIG_CONTENT 统一注入，不写进分支，
  所以分支的 opencode.json 里没有也不该有密钥。
本模块的 write_config 也被 InteractionLayer 用来登记插件。
例：分支 econ-detrending-correlation-hard-final 的 opencode.json 是

    {
      "plugins": [
        {
          "package": "/opt/env-feedback/plugin",
          "options": {
            "task": "econ-detrending-correlation",
            "mode": "mislead"
          }
        }
      ]
    }

对应的 Dockerfile 行是 COPY opencode.json /root/opencode.json。
"""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, ClassVar

from ..spec.layers import AGENT, LayerName
from .base import EnvLayer, LayerContext
from tools.records import read_json, write_text


class AgentLayer(EnvLayer):
    """Agent 层基类：其他评测可继承覆写 `set_timeout`（如改 task.toml）或 `write_config`。

    config_filename 是分支里 OpenCode 配置的文件名，write_config 的目标路径和 Dockerfile 的 COPY 行都用它。
    SkillsBench 用默认实现；WorkBuddyAgentLayer 覆写 set_timeout 去改 task.toml 的 [agent].timeout_sec。
    """

    layer_name: ClassVar[LayerName] = AGENT
    config_filename: str = "opencode.json"

    def set_timeout(self, task_md_head: str, timeout_sec: float | int) -> str:
        """改写 task.md YAML 头中的 agent.timeout_sec 字段。

        正则先匹配 'agent:' 加换行和缩进，再匹配紧跟其后的 timeout_sec，所以只动 agent 块里的这一个值：
        题面头里还有 verifier.timeout_sec 与 environment.build_timeout_sec，都不能改。
        值一律写成浮点数字面量；
        头里没有 agent.timeout_sec 时原样返回。
        例：对 skillsbench/tasks/dialogue-parser 的头传 1800，agent 块下的 '  timeout_sec: 900.0' 变成 '  timeout_sec: 1800.0'，
          verifier 块下的同名一行保持 900.0。
        """
        return re.sub(r"(agent:\n\s+timeout_sec:\s+)[0-9.]+", rf"\g<1>{float(timeout_sec)}", task_md_head)

    def write_config(self, env_dir: Path, *, plugins=None, permissions=None, model=None, extra=None, merge: bool = True) -> Path:
        """生成或合并写入 environment/opencode.json（merge=True 时保留其他层写入的键）。

        merge 为真且文件已存在时在现有内容上改，否则从空字典开始。
        只有传了非空值才动对应的键：plugins（插件列表）、permissions、model 直接赋值，extra 的每个键更新进去。
        plugins 传空列表时不登记新插件，文件里已有的 plugins 保持不变。
        结果以缩进 2 格、非 ASCII 字符原样、末尾带换行的 JSON 原子写入，返回文件路径。

        例：先 write_config(env_dir, plugins=[{'package': '/opt/env-feedback/plugin', 'options': {'task': 't', 'mode': 'mislead'}}])，
          再 write_config(env_dir, permissions={'edit': 'deny'}, model='m')，得到的文件同时有 plugins、permissions 和 model 三个键。
        合并的意义在于各层各写各的：交互层登记 plugins，agent 层写 permissions 与 model。
        """
        target = env_dir / self.config_filename
        config: dict[str, Any] = read_json(target) if (merge and target.is_file()) else {}
        if plugins is not None:
            config["plugins"] = plugins if plugins else config.pop("plugins", None)
            if not config.get("plugins"):
                config.pop("plugins", None)
        if permissions:
            config["permissions"] = permissions
        if model:
            config["model"] = model
        if extra:
            config.update(extra)
        write_text(target, json.dumps(config, indent=2, ensure_ascii=False) + "\n")
        return target

    def apply(self, ctx: LayerContext) -> None:
        """按 params 中的 agent_model / agent_permissions / opencode_config 合并写入配置并去重追加 COPY。

        三个参数在 params 里都没有时直接返回：分支里不会出现 opencode.json，Dockerfile 也不改。
        任一存在时调 write_config：agent_permissions 写 permissions，agent_model 写 model，opencode_config 是一个字典，逐键合并进去。
        随后确认 Dockerfile 里有 COPY opencode.json <workdir>/opencode.json 这一行，没有就以 '# env-agent' 为标记追加。
        时限不在这里处理：题包声明了 agent_timeout_sec 时，它由 InitialStateLayer.write_instruction 写进 task.md。
        """
        model, perms, extra = ctx.params.get("agent_model"), ctx.params.get("agent_permissions"), ctx.params.get("opencode_config")
        if not any((model, perms, extra)):
            return
        self.write_config(ctx.env_dir, permissions=perms, model=model, extra=extra, merge=True)
        copy_line = f"COPY {self.config_filename} {ctx.workdir}/{self.config_filename}"
        if copy_line not in ctx.dockerfile.read_text(encoding="utf-8"):
            self.append_dockerfile(ctx, "# env-agent", f"# env-agent\n{copy_line}\n")
