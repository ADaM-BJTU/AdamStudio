"""标准文本题：数据即任务，不导入题目代码，也不接受评测目录给出的命令。

"标准文本题"指只有一份题面模板和一份标准答案的题：模型只拿到一段文字，回答与标准答案逐字比对。
接入这类评测时，评测目录里没有任何东西被运行或导入，本模块只读下面三个位置（都在 benchmarks/<评测>/ 下）：

    task-packages/tasks/<题号>/manifest.json     TaskSpec 清单，scoring.method 必须是 'exact-text'
    task-packages/tasks/<题号>/instruction.md    题面模板，用 {{参数名}} 占位
    datasets/raw/<题号>/expected.txt             标准答案（评分材料），只在判分时读

所以"参数"只是替换题面里的占位符，一个分支的全部内容就是渲染好的 instruction.md 加 branch.json，
  物化在 output/branches/<分支>/；运行记录在 output/runs/<run_id>/。"
验收"只是核对分支里的题面与模板渲染结果一致。

接入要经 Studio 登记：env_studio 的接入接口调 TextAdapter.inspect() 给三份材料算指纹，
  写进 benchmarks/.studio-registered/<评测>.json；registry 启动时用 registered() 逐个复核，材料变了的评测不再注册。
上游是 registry.EnvInterface 与登记它的 Studio 后端；下游是 core.branch_service.BranchService、core.runs 和发请求并判分的 text_worker.py。
"""
import hashlib
import os
from pathlib import Path
import re
import sys

from tools.records import identifier, read_json, write_json
import json

from ..core import layout, runs
from ..core.branch_service import BranchService
from ..core.solver import project_solver
from ..core.task_package import TaskPackage
from ..protocol import BenchmarkAdapter, InterfaceError
from ..spec.runs import RunProfile, native_profile
from ..spec.schema import TaskSpec


def file_text(path):
    """读取一份文本材料（清单、题面或标准答案），不满足条件就拒绝。

    三个条件合起来对应错误消息"材料缺失、包含外部链接或超过 512 KiB"：
    - path.resolve() != path：路径本身或它的上级目录是符号链接。
      材料必须是评测目录里真实的文件，链接会把读取引到目录之外（例如指向项目外的文件）；
    - 不是普通文件：缺失，或者是个目录；
    - 超过 512 KiB：材料会被整个读进内存并算指纹，正常的题面和答案远小于这个数。
    通过后按 UTF-8 读成文本。
    不是 UTF-8（例如二进制文件）时抛 UnicodeDecodeError，它是 ValueError 的子类，调用方的 except ValueError 能接住。
    """
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 512 * 1024:
        raise ValueError('材料缺失、包含外部链接或超过 512 KiB')
    return path.read_text(encoding='utf-8')


def fingerprint(text):
    """文本的 SHA-256（十六进制）。

    inspect() 用它给清单、题面模板和标准答案各算一个，登记时存下来。
    """
    return hashlib.sha256(text.encode()).hexdigest()


class TextTask(TaskPackage):
    """一道标准文本题：清单、题面模板和标准答案，不涉及任何题目代码。

    构造时就把三份材料读完并做完全部检查，任何一项不过都抛 ValueError，所以构造成功即题目可用。
    """
    def __init__(self, root, task):
        """按固定布局加载题目并校验。
        root 是评测目录 benchmarks/<评测>/，task 是题号。

        依次做这些检查，前一步不过就不会去读后面的文件：
        1. 题号经 identifier 校验（以字母或数字开头，只含字母、数字、下划线、点和短横线），标准答案的路径 datasets/raw/<题号>/expected.txt 据此拼出。
           带路径分隔符或 '..' 的题号在这里就被挡住；
        2. manifest.json 经 file_text 读入并交给 TaskSpec 校验（不合法抛 pydantic 的 ValidationError，也是 ValueError）。
           spec.id 必须等于题号（目录名与清单一致），scoring.method 必须是 'exact-text'，否则它不是标准文本题；
        3. instruction.md 是题面模板，它与 expected.txt 都不能是空白；
        4. 模板里 {{参数名}} 的集合必须与清单声明的参数集合完全相同：既不能有没有声明的占位符，也不能有声明了却没在题面里用到的参数；
        5. normalize({}) 校验清单里的默认值本身合法。

        例：按本文件的布局搭一道最小题目 add-three，清单声明整数参数 n（默认 3），模板是 '计算 1+2+...+{{n}} 的和，只输出结果。'，标准答案是 '6\\n'。
        构造成功后 instruction({'n': 4}) 是 '计算 1+2+...+4 的和，只输出结果。'。
        """
        self.answer = root / 'datasets/raw' / identifier(task) / 'expected.txt'
        source = root / 'task-packages/tasks' / task
        manifest = json.loads(file_text(source / 'manifest.json'))
        spec = TaskSpec.model_validate(manifest)
        if spec.id != task or spec.scoring.get('method') != 'exact-text':
            raise ValueError('需要匹配的任务编号与 exact-text 评分声明')
        super().__init__(spec, source)
        self.template = file_text(source / 'instruction.md')
        if not self.template.strip() or not file_text(self.answer).strip():
            raise ValueError('题面和独立评分材料不能为空')
        if set(re.findall(r'{{([\w.-]+)}}', self.template)) != set(spec.defaults):
            raise ValueError('题面中的 {{参数名}} 与默认参数不匹配')
        self.normalize({})

    def instruction(self, params):
        """把题面模板里的每个 {{参数名}} 换成 params 里对应的值（按 str 转换）。

        params 须是补齐过的完整参数字典，BranchService 调用它之前都经过 normalize；模板里不会有未声明的占位符，这一点构造时已经校验。
        预览、生成分支、验收和判分用的都是这一个函数，所以模型看到的题面与验收、判分时重渲染的题面出自同一处。
        """
        return re.sub(r'{{([\w.-]+)}}', lambda m: str(params[m[1]]), self.template)

    def generate(self, directory, params):
        """在分支目录里写出 instruction.md，返回写进 branch.json 的 facts。

        一个文本题分支的全部内容就是这一份渲染好的题面，没有 Dockerfile、脚本或数据。
        返回
        {'format': 'exact-text'}。目录由 BranchService 在临时位置建好后整体改名发布，所以这里直接写文件。
        """
        (directory / 'instruction.md').write_text(self.instruction(params), encoding='utf-8')
        return {'format': 'exact-text'}

    def acceptance(self, directory, params):
        """验收：分支里的题面必须与模板按参数渲染的结果逐字相同，且不是空白。

        分支里只有题面，所以"分支可用"等价于"题面没有被动过"。
        instruction.md 经 file_text 读入（同样拒绝链接和超大文件）。
        返回 {'passed': …, 'method': 'text-contract'}，BranchService 再补上 branch_id 与 checked_at 写成分支目录的 acceptance.json。
        例：把分支的 instruction.md 改成别的文字后，passed 是 False。
        """
        actual = file_text(directory / 'instruction.md')
        return dict(passed=actual == self.instruction(self.normalize(params)) and bool(actual.strip()), method='text-contract')


class TextService(BranchService):
    """文本题的分支服务：分支与运行记录都放在评测自己的 output/ 下。

    runs 取 output/runs/，分支取 output/branches/，路径由 core.layout 给出。
    两处都不允许是符号链接：
    resolve() 之后与原路径不同就抛 ValueError。
    评测目录本身已要求不是链接（见 TextAdapter），输出目录同样不能被引到项目之外。
    """
    def __init__(self, root):
        """root 是评测目录；它的上两级是项目根，output/ 的位置由项目根与评测名拼出。"""
        self.root = root
        self.runs = layout.runs_dir(root.parents[1], root.name)
        branches = layout.branches_dir(root.parents[1], root.name)
        if self.runs.resolve() != self.runs or branches.resolve() != branches:
            raise ValueError('输出目录不能使用外部链接')
        super().__init__(branches)

    def package(self, task_id):
        """返回题目的 TextTask。

        题号不合法、材料缺失或不合规范时抛 ValueError（见 TextTask）。
        """
        return TextTask(self.root, task_id)


class TextAdapter(BenchmarkAdapter):
    """一个标准文本题评测的统一接口实现，评测由 Studio 登记后生效。

    capabilities 没有 update 与 delete：分支只能创建、列出和验收，不能改写或删除。
    没有 trace_layout，所以不提供原生试次的轨迹索引。
    """
    capabilities = ('list', 'describe', 'compose', 'preview', 'branches', 'materialize', 'acceptance', 'run', 'status')

    def __init__(self, repo_root, name):
        """绑定项目根下的 benchmarks/<name>/。
        name 经 identifier 校验后作为 benchmark_id。

        评测目录必须是项目内真实的目录：resolve() 之后与原路径不同（评测目录或它的上级是链接）时抛 ValueError('评测必须位于项目内')。
        随后构造 TextService，它再检查输出目录不是链接。
        """
        self.repo_root = repo_root.resolve()
        self.benchmark_id = identifier(name)
        self.root = self.repo_root / 'benchmarks' / name
        if self.root.resolve() != self.root:
            raise ValueError('评测必须位于项目内')
        self.service = TextService(self.root)

    def inspect(self):
        """逐题加载 task-packages/tasks/*/manifest.json，返回登记与复核用的清单。

        每行是 {'task_id', 'title', 'parameters', 'manifest', 'instruction', 'grading'}，后三项分别是清单、题面模板、标准答案的指纹。
        任何一道题构造失败（见 TextTask）都会让整个 inspect 抛出：有一道题不齐的评测不能登记。
        一道题都没有时抛 ValueError。
        例：最小题目 add-three 的一行是 {'task_id': 'add-three', 'title': '三个数相加', 'parameters': 1, 'manifest': 'c27bb0f4…', 'instruction': 'ad6e7d76…', 'grading': '06e9d52c…'}。
        """
        rows = []
        for path in sorted((self.root / 'task-packages/tasks').glob('*/manifest.json')):
            task = self.service.package(path.parent.name)
            rows.append(dict(task_id=task.spec.id, title=task.spec.title or task.spec.id,
                             parameters=len(task.spec.parameters), manifest=fingerprint(file_text(path)),
                             instruction=fingerprint(task.template), grading=fingerprint(file_text(task.answer))))
        if not rows:
            raise ValueError('未发现 task-packages/tasks 下的标准任务清单')
        return rows

    def list_tasks(self):
        """全部题目的摘要，每项是 {'benchmark', 'task_id', 'title', 'parameter_count'}。"""
        return [dict(benchmark=self.benchmark_id, task_id=r['task_id'], title=r['title'], parameter_count=r['parameters'])
                for r in self.inspect()]

    def describe(self, task_id):
        """题目的 TaskSpec 清单字典，另加 benchmark。

        只保留 TaskSpec 自己的字段：清单里多写的键允许存在（TaskSpec 的 extra='allow'），但不校验，也不会出现在返回值里。
        """
        spec = self.service.package(task_id).spec
        return dict(benchmark=self.benchmark_id, **spec.model_dump(exclude_none=True, include=set(TaskSpec.model_fields)))

    def compose(self, *args, **kwargs):
        """转给 BranchService.compose：补齐并校验参数组合，不写磁盘。"""
        return self.service.compose(*args, **kwargs)

    def preview(self, *args, **kwargs):
        """转给 BranchService.preview：在 compose 的结果上追加渲染好的 instruction，不写磁盘。"""
        return self.service.preview(*args, **kwargs)

    def materialize(self, *args, **kwargs):
        """转给 BranchService.materialize：在 output/branches/ 下生成分支并写 branch.json。

        不传 name 时分支号是 <题号>-<时间戳>-<随机后缀>。
        """
        return self.service.materialize(*args, **kwargs)

    def list_branches(self, task_id=None):
        """转给 BranchService.branches：列出分支摘要，可按 task_id 过滤。"""
        return self.service.branches(task_id)

    def acceptance(self, branch_id):
        """转给 BranchService.acceptance：跑 TextTask.acceptance 并把报告写成分支目录的 acceptance.json。"""
        return self.service.acceptance(branch_id)

    def profile(self):
        """项目的默认求解模型：返回 (模型参数字典, 保存其凭据的环境变量名)。

        由 core.solver.project_solver 从 envscaler/shared/llm.yaml 的 workbuddy 求解配置读出。
        字典里有 WB_SOLVER_MODEL_ID、WB_SOLVER_URL、WB_SOLVER_MAX_OUTPUT_TOKENS 等键；第二个返回值只是环境变量名，凭据的值到发请求时才从环境里取。
        """
        return project_solver(self.repo_root)

    def run(self, branch_id, config=None, *, slot=0):
        """提交一次文本题运行，返回 run.json 的记录；config 只能是 None、{} 或 {'dry_run': 布尔值}。

        模型固定是项目默认求解模型（run_profiles() 只声明这一个原生档位，没有可调的预算），没有别的可配置项；其他键一律抛 ValueError('文本评测只支持项目的默认模型')。
        步骤：
        1. 先重新验收分支，passed 为 False 时抛 ValueError('分支未通过文本验收')。
           验收只是字符串比对，代价很小，却能保证发出去的题面没有被动过；
        2. 不是干跑时要求凭据的环境变量已设置，否则抛 InterfaceError('项目模型凭据不可用')。
           这一步在建运行目录之前，失败不会留下记录；
        3. 在 output/runs/ 下建运行目录并写 run.json（状态 queued，带 task_id 与 benchmark）；
        4. 干跑：把状态改成 planned 直接返回，不发任何请求。
           正式提交：以独立会话启动后台 worker（python -B -m env_interface.adapters.text_worker <评测> <run_id>），由它调模型并判分。
        slot 是并发槽位编号，这里不使用。

        例：在上面的最小题目上，run('add-three-20261217T020008-1b004752', {'dry_run': True}) 返回
        {'task_id': 'add-three', 'benchmark': 'demo-text', 'run_id': 'run-20261217T020008-2da71017',
         'branch_id': 'add-three-20261217T020008-1b004752', 'status': 'planned',
         'config': {'dry_run': True}, …}
        """
        if config not in (None, {}, {'dry_run': False}, {'dry_run': True}):
            raise ValueError('文本评测只支持项目的默认模型')
        if not self.acceptance(branch_id)['passed']:
            raise ValueError('分支未通过文本验收')
        branch = self.service.get_branch(branch_id)
        dry = (config or {}).get('dry_run')
        if not dry and not os.getenv(self.profile()[1]):
            raise InterfaceError('项目模型凭据不可用')
        directory, record = runs.create_run(self.service.runs, branch_id, config or {},
                                            task_id=branch['task_id'], benchmark=self.benchmark_id)
        if dry:
            return runs.finish(directory, record, 'planned')
        return runs.submit(directory, record, [sys.executable, '-B', '-m', 'env_interface.adapters.text_worker',
                                               self.benchmark_id, record['run_id']], self.repo_root)

    def status(self, run_id):
        """按 run_id 读 output/runs/<run_id>/run.json；找不到时抛 FileNotFoundError。"""
        return runs.status(self.service.runs, run_id)

    def run_profiles(self) -> list[RunProfile]:
        """使用项目的默认求解模型，每题运行一次。

        返回 native_profile([<凭据的环境变量名>], model=<模型 ID>)：沿用评测自己的做法（一次问答），模型一栏显示实际使用的模型 ID，重复次数固定为 1，不接受其他运行参数。
        """
        settings, key = self.profile()
        return [native_profile([key], model=settings['WB_SOLVER_MODEL_ID'])]


def registry(repo_root):
    """登记目录 <项目根>/benchmarks/.studio-registered/，每个评测一个 <评测>.json。"""
    return repo_root / 'benchmarks' / '.studio-registered'


def registered(repo_root):
    """逐个产出仍然有效的已登记文本题评测，供 registry.EnvInterface 启动时注册。

    登记文件（由 env_studio 的接入接口写入）保存的是当时的 inspect() 结果，形如 {'tasks': [...]}。
    这里对每个 <评测>.json 重新构造 TextAdapter 并重算 inspect()，两者完全相等才产出：题面、清单或标准答案在登记之后有任何变化，指纹就对不上，这个评测就不再注册，要重新检查并登记。
    登记文件本身是符号链接时不产出。
    评测目录被删、材料损坏等情况抛出的 OSError / ValueError / KeyError / TypeError 一律跳过，不影响其他评测注册。
    """
    for path in sorted(registry(repo_root).glob('*.json')):
        try:
            adapter = TextAdapter(repo_root, path.stem)
            if not path.is_symlink() and read_json(path)['tasks'] == adapter.inspect():
                yield adapter
        except (OSError, ValueError, KeyError, TypeError):
            continue
