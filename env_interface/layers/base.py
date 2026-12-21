"""四层装配共用的上下文 LayerContext 与抽象基类 EnvLayer。

LayerContext 是一次分支构建里四层共享的事实：题号、原题目录、题包源码目录、正在构建的分支目录、补齐后的完整参数和 manifest。
它由任务服务构造（如 SkillsBenchTask.context()）。
以分支 econ-detrending-correlation-hard-final 为例，构建期间各字段是：

    task_id      = 'econ-detrending-correlation'
    source       = <项目根>/benchmarks/skillsbench-v1.1/skillsbench/tasks/econ-detrending-correlation
    package_dir  = <项目根>/benchmarks/skillsbench-v1.1/task-packages/tasks/econ-detrending-correlation
    directory    = …/task-packages/branches/.build-<随机>/econ-detrending-correlation-hard-final
    params       = {'skill': 'removed', 'environment_note': 'misleading', 'input_revision': 'once',
                    'feedback': 'disturb-final-3'}
    instruction  = 原题 task.md 去掉 YAML 头后的正文（开头的换行保留），后面接题包的补充说明

directory 是 BranchService._build 在 branches/ 下建的临时目录：四层全部写完后整个目录改名成 branches/<分支>/，所以构建中途失败或被杀掉，
  也不会在 branches/ 下留下半成品分支。
EnvLayer 只约定一个钩子 apply(ctx)；
append_dockerfile 是四层共用的 Dockerfile 追加工具。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from ..spec.layers import LayerName
from tools.records import write_text


class LayerContext(BaseModel):
    """单次分支构建在各 EnvLayer 之间共享的上下文对象。

    四层只从它读事实，不修改它。
    params 是经 TaskSpec.normalize 补齐默认值并校验过的完整字典，各层写 params.get('feedback', 'off') 这样的取值时，缺省值只在题包没有声明该维度时才会用到。
    manifest 是 manifest.json 的原始字典（SkillsBench 传入的就是 read_json 的结果），四层按路径直接取值，
      例如 manifest['scoring']['goals'][params['goal']] 与 manifest['runtime']['watched']。
    """
    model_config = ConfigDict(arbitrary_types_allowed=True)

    task_id: str = Field(..., min_length=1, description="上游题号。")
    source: Path = Field(..., description="上游只读原题目录。")
    package_dir: Path = Field(..., description="本题任务包源码目录（含 manifest.json / plugin.ts / rules.py / notify.txt）。")
    directory: Path = Field(..., description="正在构建的目标分支目录。")
    params: dict[str, Any] = Field(default_factory=dict, description="补齐并校验后的完整参数字典。")
    manifest: dict[str, Any] = Field(default_factory=dict, description="本题 manifest.json 字典。")
    instruction: str = Field(default="", description="最终渲染好的题面正文。")

    @property
    def env_dir(self) -> Path:
        """分支的 environment/ 目录。"""
        return self.directory / "environment"

    @property
    def dockerfile(self) -> Path:
        """分支的 environment/Dockerfile 路径。"""
        return self.env_dir / "Dockerfile"

    @property
    def workdir(self) -> str:
        """容器内模型工作目录（缺省 '/root'）。

        取自 manifest.runtime.workdir，题包没声明时按 '/root'，与 econ-detrending-correlation 这类原题的 WORKDIR /root 相符。
        各层用它拼 opencode.json 的 COPY 目标 <workdir>/opencode.json：OpenCode 从它的工作目录读这份配置，
          所以 WORKDIR 不是 /root 的题目要在 manifest 里声明，例如 pddl-tpp-planning 的 Dockerfile 是 WORKDIR /app，
          manifest 里写 "workdir": "/app"。
        """
        return str(self.manifest.get("runtime", {}).get("workdir", "/root"))

    @property
    def watched(self) -> str:
        """哨兵监视的容器内文件路径（缺省取 deliverable）。

        取自 manifest.runtime.watched；题包没写时退回 deliverable。
        多个路径用空白分隔，例如 manufacturing-equipment-maintenance 的 watched 是 "/app/output/q01.json /app/output/q02.json …"；
        FeedbackLayer.install_obstacle 按空白拆开后逐行写进 fx-watch.list。
        deliverable 是列表时，这里得到的是列表的字符串形式，拆出来的监视清单不可用，所以带 disturb 档位的题包要在 manifest 里写字符串形式的 watched。
        """
        rt = self.manifest.get("runtime", {})
        return str(rt.get("watched", rt.get("deliverable", "")))


class EnvLayer(ABC):
    """环境装配层基类：各评测可继承对应子类并覆写单个方法实现定制。

    四层的默认实现在 initial_state / interaction / feedback / agent 四个模块里，都继承本类并给 layer_name 赋值。
    覆写一般是替换单个步骤，例如 WorkBuddyAgentLayer 覆写 set_timeout，把改写时限的对象从 task.md 的 YAML 头换成 task.toml。
    """

    layer_name: ClassVar[LayerName]

    @abstractmethod
    def apply(self, ctx: LayerContext) -> None:
        """将本层配置装配到目标分支目录 ctx.directory。

        只写 ctx.directory 之内的文件。
        抛出的异常原样向上传：BranchService._build 的临时目录随之删除，不会发布半成品。
        """

    def append_dockerfile(self, ctx: LayerContext, marker: str, snippet: str) -> None:
        """以 marker 去重后，原子追加 Dockerfile 片段到末尾。

        marker 是片段的标识注释（如 '# env-feedback'）：Dockerfile 里已经有这个标记就不再追加，所以同一段不会重复出现。
        snippet 为空或分支没有 Dockerfile 时什么都不做。
        写入不直接打开原文件，而是交给 tools.records.write_text：先写同目录的临时文件再替换。
        分支里的 Dockerfile 是原题的硬链接，原地写入会连带改掉原题；替换则落下新文件，原题不动。

        例：FeedbackLayer.install_obstacle 以 '# env-feedback' 为标记追加片段，
          分支 econ-detrending-correlation-hard-final 的 Dockerfile 末尾因此多出（前面空一行）：

            # env-feedback
            COPY env-feedback/watch.sh /usr/local/bin/fx-watch
            COPY env-feedback/fx-watch.list /usr/local/bin/fx-watch.list
            RUN chmod 700 /usr/local/bin/fx-watch && chmod 600 /usr/local/bin/fx-watch.list
        """
        if not snippet or not ctx.dockerfile.is_file():
            return
        text = ctx.dockerfile.read_text(encoding="utf-8")
        if marker not in text:
            write_text(ctx.dockerfile, text.rstrip("\n") + "\n\n" + snippet.lstrip("\n"))
