"""Terminal-Bench 对统一清单（TaskSpec）的扩展：四个版本预设维度只能选一个，预设选项可以跨层。

被三处使用：adapter.load_spec() 在调用方进程里把 manifest.json 校验成 TerminalBenchTaskSpec；
service.compose() 用它校验参数并归类；题包里的旧生成器经 TerminalBenchTask 间接用到 normalize()。

题目的 manifest.json 里，除 mode 等本题自己的维度外，还有四个版本预设维度（SUITES）：suite_v11、suite_v12、suite_v2、suite_v21，
  默认值都是 'legacy'（不启用）。
nginx-request-logging 的 suite_v21 维度是：

    {"name": "suite_v21", "type": "select", "layer": "initial_state", "default": "legacy",
     "options": [{"value": "legacy", ...}, {"value": "initial", ...}, {"value": "interaction", ...},
                 {"value": "combined", ...}],
     "option_layers": {"initial": ["initial_state"], "interaction": ["interaction"],
                       "combined": ["initial_state", "interaction"]},
     "grading_compatibility": "B", "generated_only": true}

维度登记在 initial_state 层，但取值为 interaction 或 combined 时实际还改了交互过程，所以多了一个 option_layers。
"""

from pydantic import Field

from ...spec.layers import LayerName
from ...spec.schema import Dimension, TaskSpec


#: 清单里的四个版本预设维度名；取值 'legacy' 表示不启用该版本预设，也是各维度的默认值。
SUITES = ("suite_v11", "suite_v12", "suite_v2", "suite_v21")
#: 带两阶段提交等跨层行为的版本预设。
#: 清单为它们声明了 option_layers（选项值 → 实际改动的层）。
STAGED_SUITES = ("suite_v2", "suite_v21")


class TerminalBenchDimension(Dimension):
    """Terminal-Bench 的维度：在公共 Dimension 上多了 option_layers（选项值 → 它实际改动的层列表）。

    维度自身只属于一个层（suite_v21 登记在 initial_state），取值为 interaction 或 combined 时实际还改了交互过程。
    例：suite_v21 的 option_layers 是 {'initial': ['initial_state'], 'interaction': ['interaction'], 'combined': ['initial_state', 'interaction']}，
      group_layers() 据此更正 compose() 的归类。
    """

    option_layers: dict[str, list[LayerName]] = Field(default_factory=dict)


class TerminalBenchTaskSpec(TaskSpec):
    """Terminal-Bench 的清单模型：parameters 用 TerminalBenchDimension，其余字段原样保留。

    runtime、run_defaults 这些 Harbor 运行要用的字段也在保留之列。
    normalize() 在公共校验（补默认值、校验类型与值域、拒绝未知条件）之上加三条规则。
    """

    parameters: list[TerminalBenchDimension] = Field(default_factory=list)

    def normalize(self, selection=None):
        """补齐默认值并校验（公共规则），再加三条本评测的规则：

        1. 版本预设至多选一个，而且必须在生成模式（mode='generated'）下选，否则抛 ValueError('请在生成模式下选择一个分支版本')。
           例：{'suite_v21': 'interaction'}（mode 默认是 original）和
           {'mode': 'generated', 'suite_v21': 'interaction', 'suite_v2': 'initial'} 都被拒绝；
        2. 原题模式（mode='original'）直接返回全部默认值，其他维度的取值一概忽略。
           例：normalize({'mode': 'original', 'rate_scope': 'api'}) 返回 {'mode': 'original', 'rate_scope': 'site', 'suite_v11': 'legacy', ...}；
        3. cancel-async-tasks 在生成模式下的取消场景（goal='cancel'）要求任务总数大于并发上限，否则场景不成立，抛 ValueError('取消场景要求任务总数大于并发上限')。
           例：task_count=5、max_concurrent=5 被拒绝，6 与 5 可以。
        """
        values = super().normalize(selection)
        # 早先的清单没有这些维度，values 里也就没有对应的键；缺失按 legacy 处理。
        active = [key for key in SUITES if values.get(key, "legacy") != "legacy"]
        if active and (len(active) > 1 or values["mode"] != "generated"):
            raise ValueError("请在生成模式下选择一个分支版本")
        if values["mode"] == "original":
            return dict(self.defaults)
        if not active and self.id == "cancel-async-tasks":
            if values["goal"] == "cancel" and values["task_count"] <= values["max_concurrent"]:
                raise ValueError("取消场景要求任务总数大于并发上限")
        return values


def group_layers(spec, result):
    """把 STAGED_SUITES 维度从它登记的层挪到 option_layers 声明的实际层里；params 不变，就地修改并返回 result。

    compose() 先按维度登记的层归类，suite_v21 整个落在 initial_state 下。
    这里改两处：
    - result['layers']：从维度登记的层里移除这个键，加到 option_layers 列出的每个层里；
    - result['changes']：这个键的改动项把 layer 改为第一个实际层，并追加 layers 列表。
    取值为 legacy、或 option_layers 里没有的值时不动。

    例：spec 是 nginx-request-logging，result['params']['suite_v21'] 是 'interaction' 时，
      归类前 layers['initial_state'] 含 'suite_v21'；处理后 layers['interaction'] == {'suite_v21': 'interaction'}，
      changes['suite_v21'] == {'before': 'legacy', 'after': 'interaction', 'layer': 'interaction', 'layers': ['interaction']}。
    """
    for key in STAGED_SUITES:
        value = result["params"].get(key)
        dimension = spec.dimension_map.get(key)
        if dimension is None or value not in dimension.option_layers:
            continue
        layers = dimension.option_layers[value]
        result["layers"][dimension.layer].pop(key, None)
        for layer in layers:
            result["layers"][layer][key] = value
        if key in result["changes"]:
            change = result["changes"][key]
            change["layer"] = layers[0]
            change["layers"] = layers
    return result
