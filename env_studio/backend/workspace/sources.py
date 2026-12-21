"""接入项目内的新评测：只检查选定的目录，任何路径、可执行文件和导入路径都不来自浏览器。

处在依赖方向的中间：上游是 main.py（挂载 /api/connections 下的路由）和 assistant/agent.py（"接入评测"的提议卡从这里取 candidates()）；下游是 platform.project 和 env_interface.adapters.text_tasks 的 TextAdapter。
能接入的只有"标准文本题"：

    benchmarks/<评测>/
    ├── task-packages/tasks/<id>/manifest.json    TaskSpec 清单，scoring.method 为 exact-text
    ├── task-packages/tasks/<id>/instruction.md    题面模板，{{参数名}} 是占位符
    └── datasets/raw/<id>/expected.txt             独立的评分材料（标准答案）

需要专用执行器的评测接不进来，inspect_source 会报告原因并给出需要人工审核的清单。
整个过程不运行目录里的任何脚本，也不从目录里 import 代码。

两个接口配合使用：GET /api/connections/<name> 检查目录并返回材料的指纹 key；POST /api/connections/<name> 带着这个 key 再来，材料没变才登记。
登记只是写一个数据文件——

    <项目根>/benchmarks/.studio-registered/<name>.json     {"tasks": [<inspect() 的每一行>, ...]}

——并把这个适配器注册进当前进程的 project.api。
下次启动服务时 env_interface 对每个文件重新 inspect() 并与文件内容比对，材料变了的评测不再注册，它会重新出现在候选列表里等待检查。
"""
from hashlib import sha256
import json
import os

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from env_interface import InterfaceError
from env_interface.adapters.text_tasks import TextAdapter, registry
from env_interface.spec.runs import NATIVE, RunProfile
from tools import machine_config
from tools.metrics import PricingTable, collector_problems, has_collector, harness_key
from tools.records import identifier, write_json

from ..platform import errors, project

router = APIRouter(prefix='/api/connections')


def candidates():
    """项目里尚未注册、名字可作为标识的评测目录，按名字排序；返回目录名的列表。

    列的是 <项目根>/benchmarks/ 的直接子目录，
      去掉四类：已经注册的（内置适配器和已登记的文本题）、首字符不是字母或数字的（例如登记目录 .studio-registered）、符号链接、以及解析后不在 benchmarks/ 之下的目录。
    """
    current = {r['benchmark'] for r in project.api.list_benchmarks()}
    root = project.ROOT / 'benchmarks'
    return sorted(p.name for p in root.iterdir() if p.name not in current and p.name[0].isalnum()
                  and p.is_dir() and not p.is_symlink() and p.resolve().parent == root)


@router.get('/{name}')
def inspect_source(name: str):
    """检查一个尚未注册的评测目录，报告它是否是可直接接入的标准文本题。

    ready=True 时带 count（题数）、key（材料的指纹）和前 10 道题的 task_id、title、parameters。
    ready=False 时带 reason、需要人工确认的 checks，以及给审阅者的 review：契约说明、适配器与测试的模板文本（adapter_template、test_template）。
    两种情况都带 found：目录里存在的 run.sh、datasets/tasks、datasets/raw、task-packages/tasks，只是线索，run.sh 存在也不会被执行。

    name 必须是 candidates() 之一，否则抛 ValueError（400）。
    这样 TextAdapter 的根目录只可能是项目内的真实目录，浏览器给不了任何路径。
    """
    if identifier(name) not in candidates():
        raise ValueError('只可检查项目内尚未注册的评测目录')
    adapter = TextAdapter(project.ROOT, name)
    root = adapter.root
    # 只认"解析后仍是自己"的路径：任何一级是符号链接都算不存在，材料不能指向目录之外。
    def exists(file):
        """file 解析后仍是自己（任何一级都不是链接）并且存在。"""
        path = root / file
        return path.resolve() == path and path.exists()
    found = [p for p in ('run.sh', 'datasets/tasks', 'datasets/raw', 'task-packages/tasks') if exists(p)]
    # inspect() 只读文件并算指纹（manifest、题面、评分材料各一个），不执行任何东西；读不全就当作不可接入。
    try:
        tasks = adapter.inspect()
    except (ValueError, OSError, TypeError, KeyError):
        return dict(name=name, ready=False, found=found, count=0, tasks=[],
                    reason='未找到完整的标准文本题，或该评测需要专用执行器。不会自动运行目录中的脚本。',
                    checks=['需要确认公开题面与可调参数的来源', '需要核对执行方式、环境依赖和验收入口', '保留项目原生评分规则，核对成绩和异常字段'],
                    review=dict(benchmark=name, detected=found, interface='env-interface-v1',
                                files={'adapter.py': adapter_template(name), 'test_adapter.py': test_template(name)},
                                text_contract={'manifest': 'task-packages/tasks/<id>/manifest.json', 'scoring.method': 'exact-text',
                                               'template': 'task-packages/tasks/<id>/instruction.md', 'answer': 'datasets/raw/<id>/expected.txt'},
                                adapter='env_interface.protocol.BenchmarkAdapter',
                                required=['list_tasks', 'describe', 'compose', 'preview', 'materialize', 'list_branches', 'acceptance', 'run', 'status'],
                                tests=['题面不包含评分材料', '生成与预览一致', '验收检查正反例', 'dry_run 不发模型请求', '原生评分、状态、异常可回收']))
    return dict(name=name, ready=True, found=found, count=len(tasks), key=digest(tasks),
                tasks=[{k: r[k] for k in ['task_id', 'title', 'parameters']} for r in tasks[:10]],
                checks=['只读取公开题面和已声明参数', '使用项目默认模型进行文本推理', '由独立评分材料精确比对答案'])


def readiness(name):
    """项目里一个评测目录接入到哪一步了、还差什么；给助手自查用（adam_connect_benchmark 带 benchmark 时调用）。

    只读不写，不运行评测目录里的任何脚本。分三种情况看：
    - 标准文本题：目录布局齐全、adapter.inspect() 读得出题目，留卡片让用户确认即可登记；
    - 带适配器的评测：依次看适配器包（放进 env_interface/adapters/ 就算登记，不用改别的文件）、Studio 有没有加载成功
      （project.adapters()、project.adapter_failures()），加载之后再看能不能列题、运行声明、凭据和轨迹声明，
      最后看评测中心能不能直接评（每道题有分支、有一套现成的题集，_evaluation）；
    - 两者都还没有。
    适配器是 EnvInterface 按磁盘上 adapters/ 里的适配器加载的（env_interface.registry 的 _sync），放进去之后不用重启 Studio：
    读一次评测清单就加载了，加载不了的原因记在 registry.failures() 里，这里把它写进 steps。
    接入一个评测不改任何随版本更新的公共文件：适配器放 adapters/，采集器放 tools/collectors/，单价放 configs/pricing.local.yaml，
    这样 Studio 更新时本地改动不会和新版冲突。

    返回 {"benchmark", "directory", "found", "standard_text", "adapter", "loaded", "tasks", "run_profiles", "trace_layout", "metrics", "evaluation", "machine", "steps"}：
      found 是目录里的线索（run.sh、datasets、task-packages 等哪些存在）；
      adapter 是 {"module", "class", "builtin"}，builtin 表示它是随包发布的内置评测；loaded 表示 Studio 当前加载着这个评测；
      tasks、run_profiles（每个框架的展示名、模型、对照范围、缺少的凭据环境变量）、trace_layout、metrics 只在加载之后才有值；
      metrics 是每个自带运行器的框架一项：harness 是展示名，id 是标识，collector 表示有没有它的采集器（tools/metrics.py 里的，或 tools/collectors/ 下的），
        unpriced 是单价表（含本机的 pricing.local.yaml）里找不到的模型；
      evaluation 是评测中心现在能不能直接评这个评测（见 _evaluation），只在加载之后、且适配器声明了 run 时才有值；
      machine 是本机设置里还没填、不填有后果的项（见 _machine），每次都有值；
      steps 是还差的事，按先后排列，空列表表示接入完成——能在环境编辑器里列题、建分支，也能在评测中心里直接评。
    例：目录里只有上游仓库、既不是标准文本题也没有适配器时，steps 是 ["写适配器 env_interface/adapters/<评测>/ …"]。
    例：适配器已放进 adapters/ 但有语法错误时，steps 是 ["适配器已经放进 env_interface/adapters/，但 Studio 加载不了它：SyntaxError: invalid syntax (adapter.py, line 12)。改好后 Studio 会自动重新加载，再核对一次"]。
    例：适配器声明的框架 <框架> 还没有采集器、模型 <模型> 还没有单价时，steps 的最后两项是
      ["效率指标：执行框架 <框架>（<标识>）还没有采集器：在 tools/collectors/ 下加一个文件，做法见 .opencode/skills/metrics-onboarding（不用改 tools/metrics.py）",
       "效率指标：单价表里没有 <模型> 的单价。请用户给，或联网查官方价格，写进 configs/pricing.local.yaml（不进 Git，写法同 pricing.yaml）并在注释里写明来源和日期；查不到时成本保持 null，不要估一个填上"]。
    例：tools/collectors/ 下的 <文件> 加载不了、又看不出它是哪个框架的采集器时，steps 里有一项
      "效率指标：tools/collectors/<文件> 加载不了：SyntaxError: invalid syntax (<文件>, line 12)。改好后自动重新加载，再核对一次"。
    例：刚登记的标准文本题有 1 道题、还没有分支和题集时，steps 的最后两项是
      ["评测中心只能评分支：1 道题里还有 1 道没有任何分支。给每道题建一个不改参数的基线分支并通过验收，做法见 .opencode/skills/connect-benchmark 的「能在评测中心跑」",
       "评测中心还没有一套现成的题集：在适配器的 suites() 里发布一套基线题集（评测中心打开时默认选它），或在评测中心把基线分支另存为一套题集"]。
    例：本机还没有填容器网关时，一个带运行声明的评测的 steps 里有一项
      "本机设置缺 network.container_gateway（容器里的模型请求和容器代理不可用）。请用户在 configs/machine.toml 里填写，每一项的含义见 configs/machine.example.toml"。
    """
    root = project.ROOT / "benchmarks" / name
    report = dict(benchmark=name, directory=root.is_dir(), found=[], standard_text=False, adapter=None, loaded=False,
                  tasks=None, run_profiles=None, trace_layout=None, metrics=None, evaluation=None, machine=_machine(), steps=[])
    if not report["directory"]:
        report["steps"] = [f"把题库和运行环境放进 benchmarks/{name}/：题包与数据、启动脚本、依赖说明；做法见 .opencode/skills/connect-benchmark"]
        return report
    # 只认解析后仍是自己的路径，和 inspect_source 一样：材料不能指向目录之外。
    def exists(file):
        path = root / file
        return path.resolve() == path and path.exists()
    report["found"] = [p for p in ("run.sh", "datasets/raw", "datasets/tasks", "task-packages/tasks", "output") if exists(p)]
    try:
        report.update(standard_text=True, tasks=len(TextAdapter(project.ROOT, name).inspect()))
    except (ValueError, OSError, TypeError, KeyError):
        pass
    # 这一次 list_benchmarks() 顺带让 EnvInterface 按磁盘上的适配器同步，刚放进 adapters/ 的适配器这时就加载了。
    report["loaded"] = any(row["benchmark"] == name for row in project.api.list_benchmarks())
    for row in project.adapters():
        if row["benchmark"] == name:
            report["adapter"] = {k: row[k] for k in ("module", "class", "builtin")}
    pricing_error = None
    if report["loaded"]:
        rows = project.api.list_tasks(name)
        report.update(tasks=len(rows), trace_layout=project.api.adapter(name).trace_layout is not None)
        try:
            profiles = project.api.run_profiles(name)
        except InterfaceError:
            # 适配器还没声明 run_profiles()（刚放进去、还在写）：按"没有运行声明"报，下面 steps 里会提醒，不让自查在这里报错。
            profiles = []
        report["run_profiles"] = [dict(harness=profile.label or profile.harness, models=[model.label or model.id for model in profile.models],
                                        scopes=list(profile.scopes),
                                        missing=sorted({key for model in profile.models for key in profile.required_env(model.id) if not os.environ.get(key)}))
                                   for profile in profiles]
        report["metrics"], pricing_error = _metrics(profiles, project.ROOT / 'configs' / 'pricing.yaml')
        # 评测中心只列出声明了 run 的评测；这样的评测接进来就是为了评，所以再看它能不能在评测中心直接评。
        if 'run' in project.api.adapter(name).capabilities:
            report["evaluation"] = _evaluation(name, rows)
    # 写好了却加载不了的原因；上一次加载成功的版本还在用时 loaded 仍是 True。
    failure = next((row["error"] for row in project.adapter_failures() if row["benchmark"] == name), None)
    steps = []
    if report["standard_text"] and not report["loaded"]:
        steps.append("用 adam_connect_benchmark（不带参数）留下接入卡片，请用户在卡片上确认登记")
    if not report["standard_text"] and not report["adapter"] and not failure:
        steps.append("写适配器 env_interface/adapters/<评测>/：实现 BenchmarkAdapter 并声明 run_profiles()，在包的 __init__.py 里导出适配器类；"
                     "放进 adapters/ 就算登记，不用改 env_interface/registry.py。做法见 .opencode/skills/connect-benchmark")
    if failure:
        where = "适配器已经放进 env_interface/adapters/，但 Studio 加载不了它" if not report["loaded"] else "适配器的最新改动 Studio 加载不了，现在用的是上一次能加载的版本"
        steps.append(f"{where}：{failure}。改好后 Studio 会自动重新加载，再核对一次")
    if report["loaded"]:
        if not report["tasks"]:
            steps.append("适配器已加载，但列不出题目：核对题库数据和 list_tasks()")
        if not report["run_profiles"]:
            steps.append("run_profiles() 还是空的：声明这个评测默认怎么运行（第一版用 native_profile）")
        steps.extend(f"缺少凭据环境变量：{'、'.join(profile['missing'])}" for profile in report["run_profiles"] if profile["missing"])
        # 地址、代理和网段只写在一份本机设置里；缺的项让用户去填，助手不要把真实的地址写进代码或评测配置。
        if report["run_profiles"] and report["machine"]["unset"]:
            steps.append("本机设置缺 " + "、".join(f"{key}（{without}）" for key, without in report["machine"]["unset"])
                         + "。请用户在 configs/machine.toml 里填写，每一项的含义见 configs/machine.example.toml")
        for row in report["metrics"]:
            if not row["collector"]:
                steps.append(f"效率指标：执行框架 {row['harness']}（{row['id']}）还没有采集器：在 tools/collectors/ 下加一个文件，"
                             "做法见 .opencode/skills/metrics-onboarding（不用改 tools/metrics.py）")
            if row["unpriced"]:
                steps.append(f"效率指标：单价表里没有 {'、'.join(row['unpriced'])} 的单价。请用户给，或联网查官方价格，"
                             "写进 configs/pricing.local.yaml（不进 Git，写法同 pricing.yaml）并在注释里写明来源和日期；查不到时成本保持 null，不要估一个填上")
        if pricing_error:
            steps.append(f"效率指标：单价表读不了（{pricing_error}）。改好后自动重新读取")
        # tools/collectors/ 里加载不了的文件：看得出它是哪个框架的，就只列在用这个框架的评测下面；看不出的（还在写、有语法错误）列在每个评测下面。
        used = {harness_key(row["id"]) for row in report["metrics"]}
        for problem in collector_problems():
            if problem["harness"] is None or problem["harness"] in used:
                steps.append(f"效率指标：tools/collectors/{problem['file']} 加载不了：{problem['error']}。改好后自动重新加载，再核对一次")
        if evaluation := report["evaluation"]:
            # 最后是评测中心这一段：分支和题集都有了，用户打开评测中心就能评（或让助手留一张评测卡）。
            if evaluation["unbranched"]:
                steps.append(f"评测中心只能评分支：{evaluation['tasks']} 道题里还有 {evaluation['unbranched']} 道没有任何分支。"
                             "给每道题建一个不改参数的基线分支并通过验收，做法见 .opencode/skills/connect-benchmark 的「能在评测中心跑」")
            if not evaluation["published"] and not evaluation["saved"]:
                steps.append("评测中心还没有一套现成的题集：在适配器的 suites() 里发布一套基线题集（评测中心打开时默认选它），或在评测中心把基线分支另存为一套题集")
    report["steps"] = steps
    return report


def _machine():
    """本机设置里还没填、不填有后果的项：{"file", "unset"}。

    file 表示 configs/machine.toml 在不在；unset 是 [(键, 不填的后果)]，键和后果都登记在 tools/machine_config.py 里，这里不出现任何地址。
    例：新检出的目录还没有本机设置时是 {"file": False, "unset": [("network.container_gateway", "容器里的模型请求和容器代理不可用"), …]}。
    """
    return dict(file=machine_config.PATH.is_file(), unset=[list(row) for row in machine_config.unset()])


def _evaluation(name, tasks):
    """评测中心现在能不能直接评这个评测：{"tasks", "unbranched", "published", "saved"}。

    评测中心评的是分支，按题集成批提交，题目本身不能直接评，所以看两样：
    - unbranched：没有任何分支的题数。分支要先用适配器建出来（materialize），评测中心自己不建；
    - published、saved：评测用 suites() 发布的题集数、在评测中心另存的自定义题集数（platform.project 的 suite_files），
      两样都是 0 时评测中心打开是空的"当前题单"，每次评测前都要先挑题。
    适配器没有实现 branches 时（InterfaceError）按一道题都没有分支报，待办里会说明。
    例：刚登记的标准文本题有 1 道题、还没有分支和题集时是 {"tasks": 1, "unbranched": 1, "published": 0, "saved": 0}。
    """
    try:
        branched = {row['task_id'] for row in project.api.list_branches(name)}
    except InterfaceError:
        branched = set()
    return dict(tasks=len(tasks), unbranched=sum(1 for row in tasks if row['task_id'] not in branched),
                published=len(project.api.suites(name)), saved=len(project.suite_files(name)))


def _metrics(profiles: list[RunProfile], pricing_path):
    """效率指标接没接上：每个自带运行器的框架一项，{harness, id, collector, unpriced}；外加单价表读不了的原因（没有就是 None）。

    效率指标协议在 tools/metrics.py：采集器是内置的或 tools/collectors/ 下的文件（has_collector），单价在 configs/pricing.yaml，
      本机的 configs/pricing.local.yaml 叠在它上面，不用去改 pricing.yaml。
    框架标识先经 harness_key() 按名字归一，标识不同的同一个框架共用一个采集器，这里不认识任何框架的名字。
    沿用评测自身作业模板的框架（NATIVE）不查：它实际用哪个执行框架、哪个模型要到运行时才知道，采集时按输出自己认。
    例：框架 <框架>（标识 <标识>）声明了模型 <模型>、采集器和单价都有时是 ([{"harness": "<框架的展示名>", "id": "<标识>", "collector": True, "unpriced": []}], None)。
    """
    pricing, error = PricingTable(), None
    try:
        pricing = PricingTable.load(pricing_path)
    except (OSError, ValueError) as exc:
        error = str(exc)
    return [dict(harness=profile.label or profile.harness, id=profile.harness,
                 collector=has_collector(profile.harness),
                 unpriced=[model.id for model in profile.models if pricing.match(model.id)[1] is None])
            for profile in profiles if profile.harness != NATIVE], error


class Register(BaseModel):
    """POST 的请求体：只有 key——inspect_source 返回的指纹。

    strict=True：类型不对直接 422。
    """
    model_config = ConfigDict(extra='forbid', strict=True)
    key: str


@router.post('/{name}')
def connect(name: str, body: Register):
    """登记一个检查通过的评测目录，返回 {"benchmark": name, "count": 题数, "first": 第一道题的 task_id}。

    三步核对都在重新读盘之后：
    1. 重新检查：ready 必须为 True，且 body.key 等于这次的 key，保证用户确认的正是眼前的材料；
    2. 再 inspect() 一次并与 body.key 比对：两次读取之间材料不能变；
    3. 登记目录 benchmarks/.studio-registered 必须真实存在于项目内（不是链接、不指向别处）。
    通过后写 <name>.json（write_json 原子替换），并把适配器注册进当前进程的 project.api。
    任何一步不符都抛 ValueError（400）。
    """
    result = inspect_source(name)
    if not result['ready'] or body.key != result['key']:
        raise ValueError('材料不完整或已发生变化，请重新检查')
    adapter = TextAdapter(project.ROOT, name)
    tasks = adapter.inspect()
    if digest(tasks) != body.key:
        raise ValueError('题目已发生变化')
    root = registry(project.ROOT)
    if root.resolve() != root:
        raise ValueError('注册目录不可用')
    write_json(root / (name + '.json'), dict(tasks=tasks))
    project.api.register(adapter)
    return dict(benchmark=name, count=len(tasks), first=tasks[0]['task_id'])


def digest(value):
    """接入材料的指纹：value 的规范化 JSON（键排序）的 sha256。

    inspect() 的每一行含 manifest、题面、评分材料三个指纹，任一变化 digest 就变；之后必须重新检查并带着新的 key 来登记。
    """
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def adapter_template(name):
    """生成一份只供人审阅的适配器骨架（Python 源码）：名为 ProjectAdapter 的类，九个接口方法全部抛"待接入并审核"。"""
    # 仅供审阅的惰性材料；绝不从用户选定的目录导入提议的适配器。
    methods = ['list_tasks(self)', 'describe(self, task_id)', 'compose(self, task_id, selection=None, *, parent_branch_id=None)',
               'preview(self, task_id, selection=None)', 'materialize(self, task_id, selection=None, name=None, **kwargs)',
               'list_branches(self, task_id=None)', 'acceptance(self, branch_id)', 'run(self, branch_id, config=None)',
               'status(self, run_id)']
    return '\n'.join(['from env_interface.protocol import BenchmarkAdapter, InterfaceError', '', '',
                      'class ProjectAdapter(BenchmarkAdapter):', f'    benchmark_id = {name!r}', '    capabilities = ()',
                      '    def __init__(self, root):', "        self.root = root / 'benchmarks' / self.benchmark_id", ''] +
                     [f'    def {method}:\n        raise InterfaceError("待接入并审核：{method.split("(")[0]}")\n' for method in methods])


def test_template(name):
    """生成一份只供审阅的契约测试模板。

    模板经 env_interface.api 把接口走一遍并断言结果：list_tasks 取第一道题，spec 读清单，preview 有题面，materialize 生成分支，acceptance 通过，
      run(dry_run=True) 的状态是 planned。
    dry_run 不发模型请求。
    """
    return f"""from env_interface import api


def test_contract():
    benchmark = {name!r}
    task = api.list_tasks(benchmark)[0]['task_id']
    spec = api.spec(benchmark, task)
    assert api.preview(benchmark, task, spec.defaults)['instruction']
    row = api.materialize(benchmark, task, spec.defaults)
    assert api.acceptance(benchmark, row['branch_id'])['passed']
    result = api.run(benchmark, row['branch_id'], {{'dry_run': True}})
    assert result['status'] == 'planned'
"""
