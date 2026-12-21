"""Terminal-Bench 的运行声明：三个执行框架跑同一组题包，各自的模型清单、版本和预算策略不同。

run_profiles() 把声明交给统一接口和 Studio，没有在这里声明的组合不能提交。
每个 RunProfile 的内容各来自一处：

- harness（标识）与 label（展示名）：harnesses/<名字>/profile.py 的 PROFILE，经 harnesses.profile() 取得。
  目录名是 rrsi、deepseek、codex，标识分别是 rrsi-terminus2、deepseek-harness、codex-acp；
- 模型清单与凭据的环境变量名：DeepSeek 与 Codex 取自评测自己的 config.acp.json（deepseek.models、codex.model、codex.api_key_env）；RRSI 取自 harnesses/rrsi/profile.py 的 MODELS 和各模型在 llm.yaml 里的 api_key_env；
- 预算：budgets.policy() 归并 config.acp.json 与 envscaler/shared/llm.yaml 得到，挂在每个模型上；
- 版本：只有 RRSI 有，来自 harnesses/rrsi/profile.py 登记的快照（versions()），基线是 rrsi.BASE；
- 可接受的参数名、对照范围、重复与并发上限：本模块的 ACCEPTS、SCOPES 和 profiles() 里的 common。

例：profile('codex-acp') 的 harness 是 'codex-acp'，label 是 'Codex ACP'，credentials 是 ['TB21_CODEX_API_KEY']，
  defaults 是 {'compaction': False}，模型只有 gpt-6.2-sol 一个。
"""
from ...spec.runs import BudgetPolicy, HarnessVersion, ModelProfile, RunProfile, Versions
from . import budgets
from harnesses import profile as declared
from harnesses.rrsi import profile as rrsi
from tools.machine_config import load_json
from tools.records import read_json

#: 模型的展示名；未列出的模型直接显示标识。
MODEL_LABELS = {'glm-5.3-flash-workbuddy': 'GLM 5.3 Flash', 'deepseek-v4.1-flash-workbuddy': 'DeepSeek V4.1 Flash', 'gpt-6.2-sol': 'GPT 6.2 Sol'}
#: submit() 在运行参数没给 harness 时使用的框架。
#: Studio 自己留空时取 profiles() 的第一项，不走这个常量。
DEFAULT = 'deepseek-harness'
#: run() 接受的参数名，三个框架共用一份。
#: 其中 harness_revision 与 compaction 只有声明了对应固定参数的框架（RRSI、Codex ACP）才被 runner.submit() 接受。
ACCEPTS = ('harness', 'model', 'repeats', 'harness_revision', 'compaction')
#: 批次的对照范围：只跑分支（branch）、只跑原题对照（original）或两者（both）。
#: 原题对照分支由 adapter.original_branch() 物化。
SCOPES = ('original', 'branch', 'both')


def model(model_id, **profile):
    """构造一个 ModelProfile：id 是模型标识，label 取 MODEL_LABELS，没有登记时就是标识本身；其余字段原样传入。

    例：model('glm-5.3-flash-workbuddy', credentials=[...], budget=...) 的 label 是 'GLM 5.3 Flash'；
    model('deepseek-v4.1-flash-ark1', budget=...) 的 label 是 'deepseek-v4.1-flash-ark1'。
    """
    return ModelProfile(id=model_id, label=MODEL_LABELS.get(model_id, model_id), **profile)


def profiles():
    """三个执行框架的 RunProfile，顺序固定：RRSI · Terminus-2、DeepSeek Harness、Codex ACP。

    每次调用都重新读 config.acp.json 和 RRSI 的登记表；没有基线快照时不提供 RRSI。
    三个 RunProfile 共用 accepts、scopes、max_repeats=20、max_concurrency=4，其余按框架各不相同：

    - rrsi-terminus2：versions 的 key 是 harness_revision，items 是全部已登记版本（基线排最前），
        defaults 把 harness_revision 定为基线 rrsi.BASE；每个模型的凭据是它在 llm.yaml 里的 api_key_env；
    - deepseek-harness：credentials 是 ['TB21_API_KEY']，模型是 config.acp.json 的 deepseek.models；
    - codex-acp：credentials 是 config.acp.json 的 codex.api_key_env，模型只有 codex.model，defaults 把 compaction 定为 False。

    例：profiles()[0].models[0] 的 id 是 'glm-5.3-flash-workbuddy'，label 是 'GLM 5.3 Flash'，
      budget.defaults 是 {'output_tokens': 32768, 'context_window': 131072, 'reasoning_effort': 'high'}。
    """
    rrsi_harness, deepseek_harness, codex_harness = (declared(name) for name in ('rrsi', 'deepseek', 'codex'))
    settings = load_json(budgets.BENCH / 'config.acp.json')
    deepseek, codex = settings['deepseek'], settings['codex']
    common = dict(accepts=ACCEPTS, scopes=SCOPES, max_repeats=20, max_concurrency=4)
    available = []
    revisions = rrsi.versions()
    # 首次检出不带本机快照。没有可解析的基线时，不向用户提供无法提交的版本选项。
    if any(item['commit'] == rrsi.BASE for item in revisions):
        available.append(RunProfile(
            harness=rrsi_harness.harness, label=rrsi_harness.label, **common,
            versions=Versions(key='harness_revision', baseline=rrsi.BASE,
                              items=[HarnessVersion(**item) for item in revisions]),
            defaults={'harness_revision': rrsi.BASE},
            models=[model(name, credentials=[rrsi.model(name)['api_key_env']],
                          budget=BudgetPolicy(**budgets.policy(None, name))) for name in rrsi.MODELS]))
    return [*available,
        RunProfile(
            harness=deepseek_harness.harness, label=deepseek_harness.label, **common,
            credentials=['TB21_API_KEY'],
            models=[model(name, budget=BudgetPolicy(**budgets.policy('deepseek', name, settings)))
                    for name in deepseek['models']]),
        RunProfile(
            harness=codex_harness.harness, label=codex_harness.label, **common, credentials=[codex['api_key_env']],
            defaults={'compaction': False},
            models=[model(codex['model'], budget=BudgetPolicy(**budgets.policy('codex', codex['model'], settings)))]),
    ]


def profile(harness):
    """按 harness 标识取执行框架声明；标识没有声明时抛 ValueError。

    例：profile('rrsi-terminus2') 取得到；profile('rrsi')、profile('codex')、profile('native') 都抛 ValueError('未配置的执行框架：<名字>')，
      因为标识不是 harnesses/ 下的目录名。
    """
    for item in profiles():
        if item.harness == harness:
            return item
    raise ValueError('未配置的执行框架：' + harness)
