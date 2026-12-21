"""Terminal-Bench 的预算策略：按执行框架配置、项目配置和模型配置确定默认值与上限。

三个数据来源，policy() 取值时优先级从高到低：
1. 执行框架配置：<项目根>/benchmarks/terminal-bench-2.1/config.acp.json 里该框架的配置段（deepseek 或 codex）；
2. 项目配置：envscaler/shared/llm.yaml 的 terminal_bench_defaults；
3. 模型配置：llm.yaml 的 models 里该模型的 max_tokens、context_window、reasoning_effort。

policy() 把它们归并成 BudgetPolicy（defaults、sources、limits、efforts），profiles.profiles() 把它挂到每个模型上。
真正为一次运行选值的是 env_interface.spec.runs.resolve_budget()：它在这些默认值之上再叠加题目包的 run_defaults 和原题 task.toml 的时限。
本模块另有 native_run() 与 limits()，分别读原题 task.toml 的 agent 段和三个时限。
"""
from functools import lru_cache
from pathlib import Path
import tomllib

import yaml

from ...spec.runs import LABELS
from tools.machine_config import load_json
from tools.records import identifier, read_json

ROOT = Path(__file__).resolve().parents[3]
#: 评测目录 <项目根>/benchmarks/terminal-bench-2.1，config.acp.json 与 datasets/tasks/ 都在它下面。
BENCH = ROOT / 'benchmarks/terminal-bench-2.1'
#: reasoning_effort 允许的取值，与评测 tb21_acp.config.codex_agent_config() 校验的集合一致。
EFFORTS = ('low', 'medium', 'high', 'xhigh')


@lru_cache(maxsize=1)
def _load(path, mtime):
    """读取并解析一个 YAML 文件；按 (路径, 修改时间) 缓存，文件改动后下一次调用自动重读。

    profiles() 一次要为每个模型调 policy()，policy() 每次都要读 llm.yaml，缓存让一个进程里只解析一次。
    """
    return yaml.safe_load(path.read_text(encoding='utf-8'))


def shared():
    """项目共享的模型配置 envscaler/shared/llm.yaml 解析后的字典，顶层键有 models、terminal_bench_defaults 等。"""
    path = ROOT / 'envscaler/shared/llm.yaml'
    return _load(path, path.stat().st_mtime_ns)


def native_run(task_id):
    """原题 datasets/tasks/<题目 ID>/task.toml 的 agent 段（字典）；原题目录里没有 task.toml 时是空字典。

    例：native_run('nginx-request-logging') 是 {'timeout_sec': 900.0}。
    它有两个用途：题目包没有声明 run_defaults 时，resolve_budget() 用它回落预算；它给出该题答题时限的上限，任何运行都不能超过。
    """
    path = BENCH / 'datasets/tasks' / identifier(task_id) / 'task.toml'
    return tomllib.loads(path.read_text())['agent'] if path.is_file() else {}


def limits(directory):
    """读一个题目目录（原题或分支）的 task.toml，返回 (构建时限, 答题时限, 评分时限)，单位是秒。

    例：nginx-request-logging 的原题和它的 V2.1 交互分支都是 (600.0, 900.0, 900.0)。
    adapter.check_limits() 比较两处的值，分支的时限与原题不同就拒绝。
    """
    config = tomllib.loads((directory / 'task.toml').read_text())
    return (config['environment']['build_timeout_sec'], config['agent']['timeout_sec'],
            config['verifier']['timeout_sec'])


def policy(section, model, settings=None):
    """生成一个模型在一个执行框架下的 BudgetPolicy。

    section 是 config.acp.json 中该框架的配置段名，'deepseek' 或 'codex'；RRSI 没有配置段，传 None。
    model 是 llm.yaml 里的模型名。
    settings 一般不传，默认读 config.acp.json。

    返回 {'defaults', 'sources', 'limits', 'efforts'}，只有这四项，不含地址和凭据：
    - defaults 与 sources：output_tokens、context_window、reasoning_effort 逐项取第一个有值的来源，顺序是执行框架 > 项目配置 > 模型配置，
        并记下来源名；三处都没有值时抛 ValueError。
      timeout_sec 不在这里给默认值，它总由题目包或原题提供。
      DeepSeek Harness 只开放 output_tokens；
    - limits：每项 (下限, 上限)。
      output_tokens 的上限是 65536 与模型 max_tokens 中较小者，context_window 是 1048576 与模型 context_window 中较小者，
        timeout_sec 固定为 [60, 7200]；
    - efforts：开放 reasoning_effort 时是全部可选取值，否则是空列表。

    例：policy(None, 'glm-5.3-flash-workbuddy') 的 defaults 是 {'output_tokens': 32768, 'context_window': 131072, 'reasoning_effort': 'high'}，
      sources 是 {'output_tokens': '项目配置', 'context_window': '项目配置', 'reasoning_effort': '模型配置'}，
      limits 是 {'output_tokens': [256, 50000], 'timeout_sec': [60, 7200], 'context_window': [4096, 250000]}。
    默认值超过上限时截断而不报错：policy('deepseek', 'glm-5.3-flash-bigmodel') 的 output_tokens 取执行框架配置的 32768，
      超过模型 max_tokens 16384，结果记 16384，来源记 '模型或框架上限'。
    """
    settings = settings or load_json(BENCH / 'config.acp.json')
    project = shared()
    models = project['models']
    engine = settings.get(section, {}) if section else {}
    profile = models.get(model, {})
    # llm.yaml 用 model 字段区分同一模型的不同推理强度条目（gpt-6.2-sol 与 gpt-6.2-sol-high 的 model 都是 gpt-6.2-sol）。
    # Codex 按配置段的 reasoning_effort 挑条目，挑不到时退回以模型名命名的条目。
    if section == 'codex':
        profile = next((p for p in models.values() if p['model'] == model and
                        p.get('reasoning_effort') == engine.get('reasoning_effort')), profile)
    common = project.get('terminal_bench_defaults', {})
    # 上限里的 65536 与 1048576 是写死的绝对上限：模型配置只能把它压低，不能抬高。
    limits = {'output_tokens': [256, min(65536, profile.get('max_tokens', 65536))], 'timeout_sec': [60, 7200]}
    if section != 'deepseek':
        limits['context_window'] = [4096, min(1048576, profile.get('context_window', 1048576))]
    defaults, sources = {}, {}
    for key, model_key in [('output_tokens', 'max_tokens'), ('context_window', 'context_window'),
                           ('reasoning_effort', 'reasoning_effort')]:
        # DeepSeek Harness 不开放上下文窗口与推理强度，跳过这两项。
        if section == 'deepseek' and key != 'output_tokens':
            continue
        # 同一个键在三个来源里的名字：output_tokens 对应模型配置的 max_tokens，另两项同名。
        for source, value in [('执行框架', engine.get(key)), ('项目配置', common.get(key)), ('模型配置', profile.get(model_key))]:
            if value is not None:
                # 非自定义的默认值超过上限时截断到上限，来源改记为模型或框架上限；自定义值越界由 resolve_budget() 报错。
                if key in limits and value > limits[key][1]:
                    value, source = limits[key][1], '模型或框架上限'
                defaults[key], sources[key] = value, source
                break
        # for-else：三个来源都没有给出这一项的值。
        # BudgetPolicy 要求每个默认值都有来源，所以不补无来源的默认值。
        else:
            raise ValueError(f'缺少{LABELS[key]}默认配置')
    # efforts 只有在开放了 reasoning_effort 时才非空。
    return dict(defaults=defaults, sources=sources, limits=limits,
                efforts=list(EFFORTS) if 'reasoning_effort' in defaults else [])
