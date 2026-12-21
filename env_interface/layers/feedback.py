"""feedback 层：装配容器外障碍档位（disturb*）、fx-policy、root 哨兵，并与交互层插件协同。

"障碍机关"指模型写出交付物之后，由宿主机的执行器（env_interface/runtime/distorber.py）在容器外做的改动。
run_skillbench 发现分支里有 environment/env-feedback/rule.py 就启动执行器；执行器把 rule.py 临时送进容器以 root 执行、跑完即删，模型读不到规则源码。
本模块把题包的规则脚本、字条模板和触发时机（fx-policy）摆进分支目录，只在镜像里烤入 root 哨兵 watch.sh 与监视清单。
observe / sync 这类帮模型的档位不是障碍，由本层委托 InteractionLayer.install_plugin 装进容器；mislead 档同样由本层转给交互层。

上游是 SkillsBenchTask.feedback 和 WorkBuddy 的子类；下游是分支的 environment/env-feedback/ 与 Dockerfile。
以分支 econ-detrending-correlation-hard-final（feedback=disturb-final-3、input_revision=once）为例：

    environment/env-feedback/rule.py        题包 rules.py 的副本：执行器送进容器跑的规则脚本
    environment/env-feedback/note.txt       题包 notify.txt 的副本：改坏后写给模型的字条模板
    environment/env-feedback/watch.sh       哨兵，复制自 env_interface/runtime/sentinel/watch.sh
    environment/env-feedback/fx-watch.list  被监视的容器内路径，一行一个：/root/answer.txt
    environment/env-feedback/fx-policy      触发时机，占一行：revise complete-3

Dockerfile 末尾的 # env-feedback 段只 COPY 了 watch.sh 与 fx-watch.list；rule.py 与 note.txt 不进镜像，只放在宿主机的分支目录里。
"""
from __future__ import annotations

from pathlib import Path
import re
import shutil
from typing import ClassVar

from ..spec.layers import FEEDBACK, LayerName
from .base import EnvLayer, LayerContext
from .interaction import InteractionLayer, RUNTIME_DIR
from tools.records import write_text

# 障碍档位的全集：disturb、disturb-notify、disturb-final、disturb-final-<次数>（如 disturb-final-3）与 disturb-final-*（不限定次数）。
# 配合 fullmatch 使用，off / observe / sync / mislead 都不算障碍。
_OBSTACLE_RE = re.compile(r"disturb(-notify|-final(-(\d+|\*))?)?")


class FeedbackLayer(EnvLayer):
    """反馈层基类：子类可覆写 `sentinel_src` / `install_obstacle` / `build_policy` 适配其他评测。

    sentinel_src 是哨兵脚本的源文件。
    FeedbackLayer 持有一个 InteractionLayer：observe / sync 与 mislead 的插件都由它来装，换输入的前缀校验（revise_prefix）也在它那里。
    SkillsBenchTask 构造时把 InteractionLayer(agent_layer) 传进来，三层共用同一个 AgentLayer。
    """

    layer_name: ClassVar[LayerName] = FEEDBACK
    sentinel_src: Path = RUNTIME_DIR / "sentinel" / "watch.sh"

    def __init__(self, interaction_layer: InteractionLayer | None = None):
        """绑定协同工作的 InteractionLayer。

        不传时新建一个 InteractionLayer，它自己再新建一个 AgentLayer；需要共用配置对象时由调用方传入。
        """
        self.interaction = interaction_layer or InteractionLayer()

    @staticmethod
    def is_obstacle(mode: str) -> bool:
        """判断档位是否属于容器外执行器驱动的障碍档（disturb*）。

        例：'disturb'、'disturb-notify'、'disturb-final'、'disturb-final-3'、'disturb-final-*' 都是 True；
        'off'、'observe'、'sync'、'mislead' 是 False。
        """
        return bool(_OBSTACLE_RE.fullmatch(mode))

    def build_policy(self, mode: str, *, revise: bool = False, late: bool = False) -> str:
        """组合换输入前缀与触发时机，生成写入 fx-policy 的策略串。

        fx-policy 是宿主机执行器读的一行文字，格式是 [revise | revise-late] (first | complete | complete-N | complete-*)。
        触发时机由档位决定：非 disturb-final 系列写 first（交付物首次写出就触发，只触发一次）；
        disturb-final 写 complete（第一次达标后触发一次）；disturb-final-N 写 complete-N（每次重新达标再触发，
          最多 N 次）；disturb-final-* 写 complete-*（不限定次数）。
        前缀由 revise_prefix 校验后给出。
        执行器只认 2 及以上的次数或 *，complete-1 在运行时会被它判为未知的触发策略。

        例：build_policy('disturb') 是 'first'；build_policy('disturb-final-3', revise=True) 是 'revise complete-3'，
          分支 econ-detrending-correlation-hard-final 的 fx-policy 就是这一行；
        build_policy('disturb-final-*', revise=True, late=True) 是 'revise-late complete-*'。
        """
        is_final = mode.startswith("disturb-final")
        prefix = self.interaction.revise_prefix(revise, late, is_obstacle=self.is_obstacle(mode), is_final=is_final)
        if not is_final:
            return prefix + "first"
        suffix = mode.rsplit("-", 1)[-1]
        timing = "complete" if suffix == "final" else "complete-*" if suffix == "*" else f"complete-{int(suffix)}"
        return prefix + timing

    def install_obstacle(self, ctx: LayerContext, mode: str, *, revise: bool = False, late: bool = False) -> None:
        """规则脚本与字条模板留在宿主机分支目录，容器镜像内只烤入 root 哨兵与监视清单。

        先调 build_policy 校验 revise / late 与档位的搭配：不合法时在这里就抛 ValueError，此时尚未写任何文件。
        然后删掉旧的 environment/env-feedback/ 重建，写入：
        - rule.py、note.txt：题包 rules.py、notify.txt 的副本。
          题包缺这两个文件时 copy2 抛 FileNotFoundError；
        - watch.sh：哨兵脚本；
        - fx-watch.list：ctx.watched 按空白拆开，一行一个路径。
          哨兵逐行读它，把文件的变化记到容器里只有 root 能读的 /run/.fx/events，执行器据此知道交付物何时写出；
        - fx-policy：策略串，占一行。
        最后以 '# env-feedback' 为标记往 Dockerfile 追加三行：COPY watch.sh 与 fx-watch.list 到 /usr/local/bin，以及 chmod 700 / 600，
          把哨兵和监视清单都限制成只有 root 可读写。

        例：分支 econ-detrending-correlation-hard-final（mode='disturb-final-3'，
          revise=True）的 fx-watch.list 是 /root/answer.txt，fx-policy 是 revise complete-3。
        """
        policy = self.build_policy(mode, revise=revise, late=late)
        target = ctx.env_dir / "env-feedback"
        if target.exists():
            shutil.rmtree(target)
        target.mkdir()
        shutil.copy2(ctx.package_dir / "rules.py", target / "rule.py")
        shutil.copy2(ctx.package_dir / "notify.txt", target / "note.txt")
        shutil.copy2(self.sentinel_src, target / "watch.sh")
        write_text(target / "fx-watch.list", "\n".join(ctx.watched.split()) + "\n")
        write_text(target / "fx-policy", policy + "\n")
        self.append_dockerfile(
            ctx,
            "# env-feedback",
            "# env-feedback\n"
            "COPY env-feedback/watch.sh /usr/local/bin/fx-watch\n"
            "COPY env-feedback/fx-watch.list /usr/local/bin/fx-watch.list\n"
            "RUN chmod 700 /usr/local/bin/fx-watch && chmod 600 /usr/local/bin/fx-watch.list\n",
        )

    def install(self, ctx: LayerContext, mode: str, *, with_verifier: bool = False, revise: bool = False, mislead: bool = False, late: bool = False) -> None:
        """按档位装配障碍哨兵、observe/sync 插件或 mislead 插件。

        三个开关的来历：revise / late 对应 input_revision 的 once / late，mislead 对应 environment_note 的 misleading。
        分支：
        - mislead 与 observe / sync 同时开启：抛 ValueError。
          两者登记的是同一个插件包，opencode.json 里只有一个 mode，装不进两种档位；mislead 只能与 off 或障碍档位并存；
        - 障碍档位：install_obstacle 装机关；
        - 非障碍且不带 mislead（off / observe / sync）：带 revise 或 late 时调 build_policy，只为触发它的校验（换输入必须搭配障碍档位，
            返回值不使用）；mode 不是 off 时由交互层把插件装到 environment/env-feedback/，Dockerfile 标记是 '# env-feedback'；
        - mislead：最后再装误导插件到 environment/env-plugin/，标记 '# env-mislead'，不带 rules.py。
          障碍档位加 mislead 时两段都会装。

        例：SkillsBenchTask.feedback(directory, 'disturb-final-3', revise=True, mislead=True) 调到这里，
          分支 econ-detrending-correlation-hard-final 的 environment/env-feedback/、environment/env-plugin/ 和 Dockerfile 的两段都由这一次调用写出。
        """
        obstacle = self.is_obstacle(mode)
        if mislead and not (obstacle or mode == "off"):
            raise ValueError("乱报信息（mislead）与 observe / sync 共用插件配置，不能同时开启")
        if obstacle:
            self.install_obstacle(ctx, mode, revise=revise, late=late)
        elif not mislead:
            if revise or late:
                self.build_policy(mode, revise=revise, late=late)
            if mode != "off":
                self.interaction.install_plugin(ctx, mode, subdir="env-feedback", with_verifier=with_verifier, marker="# env-feedback")
        if mislead:
            self.interaction.install_plugin(ctx, "mislead", subdir="env-plugin", include_rules_py=False, marker="# env-mislead")

    def apply(self, ctx: LayerContext) -> None:
        """从 ctx.params 读取 feedback / input_revision / environment_note 并装配。

        这是按参数驱动的一次性入口：feedback 是档位（题包没声明时按 off）；input_revision 取 once 或 late 时打开 revise，
          取 late 时再打开 late；environment_note 为 misleading 时打开 mislead。
        SkillsBench 不调本方法，它的题包在 generate 里调 feedback()，
          直接进入 install；WorkBuddyFeedbackLayer.apply 在题包配有 notify.txt 且档位不是 off 时调到这里。
        """
        rev = ctx.params.get("input_revision", "off")
        self.install(
            ctx,
            str(ctx.params.get("feedback", "off")),
            revise=rev in ("once", "late"),
            late=rev == "late",
            mislead=ctx.params.get("environment_note") == "misleading",
        )
