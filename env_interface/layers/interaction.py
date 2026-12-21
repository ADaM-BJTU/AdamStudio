"""interaction 层：装配容器内的 OpenCode 插件（observe / sync / mislead）与中途换输入的前缀校验。

OpenCode 插件（源码在 env_interface/runtime/opencode-plugin）在每次工具调用结束后运行，
  具体做什么由分支 opencode.json 里 plugins 的 options.mode 决定：observe 在工具返回的末尾追加一段环境事实，sync 把关联处改好并说明改了什么，
  mislead 走 observe 的同一条通道但内容是错的。
每道题的规则写在题包的 plugin.ts 里。
本模块把通用插件和题包的 plugin.ts 复制进分支，再登记到 opencode.json 并在 Dockerfile 里追加 COPY。

上游是 FeedbackLayer.install（SkillsBenchTask.feedback 调它）和 WorkBuddy 的子类；下游是分支目录里的 environment/env-plugin/ 或 environment/env-feedback/、opencode.json 与 Dockerfile。
以分支 econ-detrending-correlation-hard-final（environment_note=misleading）为例，装出来的是：

    environment/env-plugin/plugin/index.ts        通用插件，复制自 env_interface/runtime/opencode-plugin/
    environment/env-plugin/plugin/tasks/econ-detrending-correlation/plugin.ts   题包的 plugin.ts
    environment/opencode.json                    只含 plugins，一项是 {"package": "/opt/env-feedback/plugin",
                                                   "options": {"task": "econ-detrending-correlation",
                                                               "mode": "mislead"}}

Dockerfile 里对应两行：COPY env-plugin /opt/env-feedback 与 COPY opencode.json /root/opencode.json。
"""
from __future__ import annotations

from pathlib import Path
import shutil
from typing import ClassVar

from ..spec.layers import INTERACTION, LayerName
from .agent import AgentLayer
from .base import EnvLayer, LayerContext

# env_interface/runtime/：通用 OpenCode 插件（opencode-plugin/）与 root 哨兵（sentinel/watch.sh）的源目录。
RUNTIME_DIR = Path(__file__).resolve().parents[1] / "runtime"


class InteractionLayer(EnvLayer):
    """交互层基类：装配容器内 OpenCode 插件，子类可覆写插件源目录或安装逻辑。

    plugin_src 是通用插件的源目录；container_plugin_dir 是它在容器里的位置，opencode.json 里的 package 和 Dockerfile 的 COPY 目标都指向它。
    WorkBuddyInteractionLayer 继承本类并沿用 install_plugin。
    """

    layer_name: ClassVar[LayerName] = INTERACTION
    plugin_src: Path = RUNTIME_DIR / "opencode-plugin"
    container_plugin_dir: str = "/opt/env-feedback"

    def __init__(self, agent_layer: AgentLayer | None = None):
        """绑定用于合并写入 opencode.json 的 AgentLayer。

        SkillsBenchTask 把同一个 AgentLayer 实例同时交给 InitialStateLayer 和本层，两层的写入合并进同一个 opencode.json。
        """
        self.agent_layer = agent_layer or AgentLayer()

    def revise_prefix(self, revise: bool, late: bool, *, is_obstacle: bool, is_final: bool) -> str:
        """校验并返回 fx-policy 的换输入前缀（'revise '、'revise-late ' 或 ''）。

        "中途换输入"是障碍机关的一部分：模型开跑后，宿主机的执行器先把交付物依赖的输入换成有问题的一版，等模型写出第一版（revise）或第一版达标（revise-late）后再换回正确版。
        它由容器外的执行器驱动，所以必须搭配障碍档位，否则没有执行器在跑，换出去就没人换回来：
        - revise 为真而 is_obstacle 为假：抛 ValueError，例如 feedback=observe 配 input_revision=once；
        - late 为真而不同时满足 revise 与 is_final：抛 ValueError，例如 feedback=disturb（首次写出就触发，没有"达标后"这个时机）配 input_revision=late。
        例：feedback=disturb-final-3 配 input_revision=once 得到 'revise '，配 input_revision=late 得到 'revise-late '。
        """
        if revise and not is_obstacle:
            raise ValueError("中途换输入（revise）需要与 disturb 系列档位一起启用")
        if late and not (revise and is_final):
            raise ValueError("达标后换输入（revise-late）需要同时开启 revise 且搭配 disturb-final 系列")
        return ("revise-late " if late else "revise ") if revise else ""

    def install_plugin(
        self,
        ctx: LayerContext,
        mode: str,
        *,
        subdir: str = "env-feedback",
        with_verifier: bool = False,
        include_rules_py: bool = True,
        marker: str = "# env-feedback",
    ) -> None:
        """复制通用插件与本题 plugin.ts 到 environment/<subdir>/，合并 opencode.json 并追加 Dockerfile。

        mode 是插件档位（observe / sync / mislead），'off' 表示不登记插件。
        步骤：
        1. 删掉旧的 environment/<subdir>/ 后重建：复制通用插件（不带 __pycache__）到 plugin/，把题包的 plugin.ts 复制到 plugin/tasks/<题号>/plugin.ts。
           通用插件的 index.ts 按 ./tasks/<options.task>/plugin.ts 加载规则，所以这个位置不能变；
        2. include_rules_py 为真且题包有 rules.py 时，一并复制到 plugin/tasks/<题号>/rules.py。
           observe / sync 的规则要在容器里调用它（exam-block-sequencing 的 plugin.ts 用 Bun.spawnSync 跑同目录的 rules.py），
             所以取默认值；mislead 传 False：这类题包的 rules.py 是障碍规则，由宿主机的执行器运行，不进容器；
        3. with_verifier 为真时，把分支的 verifier/test_outputs.py 复制到 environment/<subdir>/verifier/，并多追加一行 COPY。
           rules.py 要按判分的同一套算法重算指标，而参考答案不在里面：例如 exam-block-sequencing 的参考指标在 verifier/oracle_metrics.json，
             test_outputs.py 只在跑测试时才读它；
        4. 把 {"package": "/opt/env-feedback/plugin", "options": {"task": <题号>, "mode": mode}} 写进 opencode.json 的 plugins（经 agent_layer.write_config 合并）；
        5. Dockerfile 末尾追加以 marker 开头的一段：COPY <subdir> /opt/env-feedback，
             以及 opencode.json 的 COPY 行；后者在 Dockerfile 里已经有了（其他层写过）时不重复加。

        例：分支 econ-detrending-correlation-hard-final 由 FeedbackLayer.install 以 mode='mislead'、subdir='env-plugin'、include_rules_py=False、marker='# env-mislead' 调用本方法，
          得到 environment/env-plugin/plugin/ 下的 index.ts、type.ts、package.json 和 tasks/econ-detrending-correlation/plugin.ts，
          只含 plugins 的 opencode.json，以及 Dockerfile 末尾的 # env-mislead 段。
        """
        target = ctx.env_dir / subdir
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(self.plugin_src, target / "plugin", ignore=shutil.ignore_patterns("__pycache__"))
        rules_dir = target / "plugin" / "tasks" / ctx.task_id
        rules_dir.mkdir(parents=True)
        shutil.copy2(ctx.package_dir / "plugin.ts", rules_dir / "plugin.ts")
        if include_rules_py and (ctx.package_dir / "rules.py").is_file():
            shutil.copy2(ctx.package_dir / "rules.py", rules_dir / "rules.py")

        extra_copy = ""
        if with_verifier:
            # observe / sync 的 rules.py 要按判分的同一套算法重算指标，所以把 test_outputs.py 也放进容器；
            # 只复制这一个文件，verifier/ 下的参考数据（如 oracle_metrics.json）不进容器。
            (target / "verifier").mkdir()
            shutil.copy2(ctx.directory / "verifier" / "test_outputs.py", target / "verifier" / "test_outputs.py")
            extra_copy = f"COPY {subdir}/verifier {self.container_plugin_dir}/verifier\n"

        plugins = [{"package": f"{self.container_plugin_dir}/plugin", "options": {"task": ctx.task_id, "mode": mode}}] if mode != "off" else []
        self.agent_layer.write_config(ctx.env_dir, plugins=plugins, merge=True)

        copy_cfg = f"COPY {self.agent_layer.config_filename} {ctx.workdir}/{self.agent_layer.config_filename}\n"
        cfg_line = "" if copy_cfg.strip() in ctx.dockerfile.read_text(encoding="utf-8") else copy_cfg
        self.append_dockerfile(ctx, marker, f"{marker}\nCOPY {subdir} {self.container_plugin_dir}\n{extra_copy}{cfg_line}")

    def apply(self, ctx: LayerContext) -> None:
        """当 environment_note == 'misleading' 时装配独立 env-plugin 误导插件。

        environment_note 是 interaction 层的维度（off / misleading）。
        误导插件装在 environment/env-plugin/，不带 rules.py，Dockerfile 里的标记是 '# env-mislead'。
        WorkBuddyInteractionLayer.apply 在题包配有 plugin.ts 时调到这里；SkillsBench 不调本方法，
          它的误导插件由 FeedbackLayer.install 直接调 install_plugin 装入。
        """
        if ctx.params.get("environment_note") == "misleading":
            self.install_plugin(ctx, "mislead", subdir="env-plugin", include_rules_py=False, marker="# env-mislead")
