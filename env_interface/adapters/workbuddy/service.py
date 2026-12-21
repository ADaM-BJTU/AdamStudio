"""WorkBuddy 的任务基类与分支服务：加载题包清单、按四层装配分支、验收，并把分支提交给原生 Harbor 链路评测。

WorkBuddy 分三个分集（subset）：code、office、web。
每个分集对应一个只读的上游数据集 benchmarks/workbuddy/datasets/wb-bench-<subset>-v1.0/，原题在其中的 tasks/<task_id>/。
统一协议 v1 的题包放在 benchmarks/workbuddy/task-packages/ 下：tasks/<task_id>/ 是题包源码，branches/<branch_id>/ 是由它生成的分支。
以 office 的 channel-period-compare-L4-017 为例，分支物化并验收之后磁盘上是：

    task-packages/tasks/channel-period-compare-L4-017/
    ├── manifest.json          统一协议 v1 清单（WorkBuddyTaskSpec）：维度、预设、兼容等级、runtime
    ├── mutators.py            各维度的改写函数，可带 verify_start_state
    ├── oracle.py              宿主机验收自检
    └── task.py                可选：Task(WorkBuddyTask)，按题覆写某一层
    task-packages/branches/channel-period-compare-L4-017-rows_5000_skewed_commission/
    ├── branch.json            统一接口的分支记录，由 BranchService 写入
    ├── branch_manifest.json   原生运行器消费的清单：content_id、runtime_overrides、provenance 哈希
    ├── acceptance.json        最近一次验收报告
    └── wb-bench-office-v1.0/              微数据集：只含这一道题，Harbor 可以直接运行
        ├── dataset.toml、shared -> 上游数据集的 shared/   dataset.toml 复制自上游；shared 是符号链接，不复制
        └── tasks/channel-period-compare-L4-017/   原题副本，经 mutator 改写

上游是 registry.EnvInterface（经 adapter.py）和后台子进程 worker.py；下游是 layers.py 的四层装配、spec.py 的清单模型，
  以及 benchmarks/workbuddy/src/workbuddy_bench/env_harness 里的原生运行器（runner.run_branch）与 validator。

贯穿本模块的两个约定：
- content_id：分支的内容指纹，形如 <题号>__<维度>-<取值>__<8 位十六进制>；参数全为默认值时中间一段是 baseline。
  它由题号、改动的维度、原题文件哈希和题包源码哈希算出（_compute_content_id），所以原题或 mutators.py 一变，同一组参数的 content_id 也会变。
  运行记录保存提交时的 content_id，用它判断一条旧成绩是否还对得上当前分支。
- 评分兼容等级 A/B/C 写在每个维度上（A 原判分器不变，B 判分逻辑不变但真值联动重算，C 评分口径变更）；
  分支的等级取所有改动维度里最严的一个（_aggregate_compatibility）。
"""
from __future__ import annotations

from dataclasses import asdict, replace
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
from typing import Any

from ...core import layout
from ...core.branch_service import BranchService
from ...core.runs import create_run, finish, locate, submit
from ...core.task_package import TaskPackage
from ...protocol import InterfaceError
from .layers import (
    WorkBuddyAgentLayer,
    WorkBuddyFeedbackLayer,
    WorkBuddyInitialStateLayer,
    WorkBuddyInteractionLayer,
    WorkBuddyLayerContext,
)
from .spec import WorkBuddyTaskSpec
from tools.records import identifier, read_json, write_json

# <项目根>/benchmarks/workbuddy：题包、上游数据集、原生运行器和输出目录都在它下面。由本文件的位置推出，不依赖配置。
BENCH_DIR = Path(__file__).resolve().parents[3] / "benchmarks" / "workbuddy"
# 写进 branch_manifest.json 的 schema_version；原生运行器和 validator 都不按它分支。
BRANCH_MANIFEST_SCHEMA_VERSION = 1

# 题包 manifest 没有声明 runtime.tracked_files 时使用的跟踪清单。
# 生成分支时对跟踪文件逐个算 SHA-256，写进 branch_manifest.json 的 provenance，验收时据此发现分支目录被改动过。
# _tracked_files() 还会把原题和分支里 tests/、solution/ 下的全部文件并进来，所以判分器、参考补丁这类最常被改的文件不会落在清单之外。
DEFAULT_TRACKED_FILES = [
    "instruction.md",
    "task.toml",
    "environment/Dockerfile",
    "environment/workspace.tar.gz",
    "tests/verifier.toml",
    "tests/gold/gold_answer.json",
    "tests/grading/eval_core.py",
    "tests/grading/test_verify.py",
    "tests/grading/score_core.py",
]


def ensure_workbuddy_src(bench_dir: Path = BENCH_DIR) -> Path:
    """把 <bench_dir>/src 插到 sys.path 最前面并返回这个目录，让题包的 mutators / oracle 和原生运行器可以被导入。

    它们都直接写 import workbuddy_bench，而这个包没有安装进运行 env_interface 的解释器；不插入的话，
      _load_mutators 里的 from workbuddy_bench.env_harness.workspace_io import sha256_file 会报 ModuleNotFoundError。
    重复调用没有副作用：已经在 sys.path 里就不再插入。
    """
    src_dir = (bench_dir / "src").resolve()
    src_str = str(src_dir)
    if src_dir.is_dir() and src_str not in sys.path:
        sys.path.insert(0, src_str)
    return src_dir


def _env_flag(name: str, default: bool) -> bool:
    """读取一个布尔型的环境变量；没有设置或只有空白时返回 default。

    接受 1 / true / yes / on 和 0 / false / no / off，不区分大小写。
    写成别的值直接抛 ValueError，而不是悄悄当成真或假：
    这些开关决定验收是否放行（WORKBUDDY_ACCEPTANCE_DOCKER、WORKBUDDY_ACCEPTANCE_ALLOW_SKIPPED）。
    例：WORKBUDDY_ACCEPTANCE_DOCKER 设为 "0" 时返回 False，设为 "maybe" 时抛 ValueError。
    """
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    val = raw.strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"环境变量 {name} 应为布尔值，收到: {raw!r}")


def _load_python_module(module_path: Path, unique_name: str) -> ModuleType:
    """按文件路径加载一个 .py 并返回模块对象；构造不出 import 规格时抛 ImportError。

    unique_name 是它在 sys.modules 里登记的名字。
    调用方都用带题号的唯一名字（如 wb_tp_mutators_office_<题号>），这样同一个进程里先后加载的多个题包不会在 sys.modules 里互相覆盖。
    """
    spec = spec_from_file_location(unique_name, module_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块：{module_path}")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _isolate_task_modules(package_dir: Path) -> None:
    """清掉属于其他题包的 sys.modules 缓存项和 sys.path 条目，避免加载本题模块时串到别的题。

    题包的 mutators.py / oracle.py 会先把自己的目录插进 sys.path，再按裸名导入同目录的文件（from rules import ...）。
    于是 rules 这个名字留在 sys.modules 里；同一个进程再构建下一道题时，它的 from rules import 取到的就是上一道题的 rules.py，而且不报错。
    同一个进程里连续构建多道题时会一再踩到，所以每次动态加载题包模块之前都调用它。

    foreign(path) 判定"path 在 task-packages/tasks 之下、但不在本题包目录之下"，只清这类条目；本题自己的目录，
      以及 tasks 之外的路径（如 benchmarks/workbuddy/src）都保留。
    解析失败的条目不算外来，原样留下。
    """
    mine = package_dir.resolve()
    tasks_root = mine.parent

    def foreign(raw: object) -> bool:
        """raw 是 tasks 目录之下、但不属于本题包目录的路径时返回 True；不是字符串或解析失败时返回 False。"""
        if not isinstance(raw, str) or not raw:
            return False
        try:
            parents = Path(raw).resolve().parents
        except OSError:
            return False
        return tasks_root in parents and mine not in parents

    for name, mod in list(sys.modules.items()):
        if foreign(getattr(mod, "__file__", None)):
            sys.modules.pop(name, None)
    sys.path[:] = [entry for entry in sys.path if not foreign(entry)]


def _tree_hashes(root: Path) -> dict[str, str]:
    """返回 {相对路径: SHA-256}，覆盖 root 下的全部文件，不含 __pycache__ 里的字节码缓存。"""
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }


def _materialized_drift(branch_task_dir: Path, parent_task_dir: Path, recorded: dict[str, Any]) -> tuple[bool, str]:
    """核对分支目录里现存的文件是否仍与 branch_manifest.json 记录的哈希（recorded）一致，返回 (是否一致, 说明)。

    下面的确定性检查是在临时目录里重新生成一遍再比较，它看不到分支目录本身有没有被人改过。
    如果不先做这一步，一个在清单写完之后被手工改过、或被塞进了额外文件的分支目录，也能凭旧证据通过验收。
    两类问题都算不一致：
    - drifted：记录过的文件现在的哈希不同，或者已经不存在；
    - unexpected：现在有、但既没有记录过、原题里也没有的文件（从原题复制进来的文件不算）。
    例：一致时返回 (True, 'drifted=[] unexpected=[]')。
    """
    current = _tree_hashes(branch_task_dir)
    parent = _tree_hashes(parent_task_dir)
    drifted = sorted(rel for rel, digest in recorded.items() if current.get(rel) != digest)
    unexpected = sorted(rel for rel in current if rel not in recorded and rel not in parent)
    return not drifted and not unexpected, f"drifted={drifted[:10]} unexpected={unexpected[:10]}"


# 在宿主机上跑不了的参考解检查（reference_*）不构成"参考解能通过"的证据。
# 只有同一轮验收里，本题 oracle.py 的宿主机检查把同一份参考解跑到全过，才让这项检查保持绿色。
# 键是被覆盖的检查名，值是能覆盖它的 oracle 检查名前缀。
_ORACLE_REFERENCE_COVER = {
    "reference_gold_patch_passes_full": ("host_gold_patch_passes_full",),
    "reference_solve_sh_passes_full": ("host_solve_sh_passes_full",),
}


def _resolve_skipped_references(checks: list[Any], *, allow_skipped: bool) -> list[Any]:
    """决定被跳过（skipped）的参考解检查在报告里算通过还是不通过，返回处理后的检查列表。

    原生 validator 在宿主机缺依赖时会交回 passed=True、skipped=True 的检查，detail 以 'SKIPPED' 开头，意思是"没跑"。
    直接采信就等于没有验证参考解，所以逐条处理：
    - 本次验收里有 oracle 检查跑通了同一份参考解（名字以 _ORACLE_REFERENCE_COVER 里的前缀开头）：保持通过，
        detail 改写成 'SKIPPED on host, covered by [...]';
    - 没有这样的 oracle 检查，且 allow_skipped 为 False：改成不通过，detail 前加 'SKIPPED and no oracle check ran it:';
    - allow_skipped 为 True（环境变量 WORKBUDDY_ACCEPTANCE_ALLOW_SKIPPED=1）：原样保留。
    例：分支 tool_behavior-easy-diagnostics_and_observability-group_graph_cycles_and_version_conflict_solver 的验收报告里，
      reference_gold_patch_passes_full 的 detail 是 "SKIPPED on host, covered by
    ['host_gold_patch_passes_full_pytest']: SKIPPED: host lacks dependency 'fastjsonschema'"。
    """
    ran = sorted(c.name for c in checks if c.passed and not c.skipped)
    resolved: list[Any] = []
    for check in checks:
        prefixes = _ORACLE_REFERENCE_COVER.get(check.name)
        if check.skipped and prefixes:
            covering = [name for name in ran if name.startswith(prefixes)]
            if covering:
                check = replace(check, detail=f"SKIPPED on host, covered by {covering}: {check.detail}")
            elif not allow_skipped:
                check = replace(check, passed=False, detail=f"SKIPPED and no oracle check ran it: {check.detail}")
        resolved.append(check)
    return resolved


def _aggregate_compatibility(spec: WorkBuddyTaskSpec, changed: dict[str, Any]) -> tuple[str, bool]:
    """按改动的维度汇总分支的评分兼容等级，返回 (最严的等级, 是否与原题同口径可比)。

    changed 是 {维度名: 取值}，只含非默认值的维度。
    等级按 A < B < C 取最严的一个；只要有一个改动的维度声明了 comparable_to_parent=False，整体就判为不可比。
    没有改动任何维度时是原题基线，返回 ("A", True)。
    例：channel-period-compare-L4-017 只把 scale_and_weighted_rate_skew 设为 rows_5000_skewed_commission 时返回 ("C", False)；这两个值写进 branch_manifest.json 的 grading_compatibility 和 comparable_to_parent。
    """
    if not changed:
        return "A", True
    order = {"A": 0, "B": 1, "C": 2}
    dmap = spec.dimension_map
    worst = "A"
    comparable = True
    for name in changed:
        dim = dmap[name]
        compat = dim.grading_compatibility or "A"
        if order[compat] > order[worst]:
            worst = compat
        if not dim.comparable_to_parent:
            comparable = False
    return worst, comparable


def _compute_content_id(
    spec: WorkBuddyTaskSpec,
    changed: dict[str, Any],
    parent_hashes: dict[str, str | None],
    mutator_hash: str,
) -> str:
    """算出分支的内容指纹 content_id，形如 <题号>__<标签>__<8 位十六进制>。

    标签：没有改动任何维度时是 baseline；否则是按维度名排序后的 <维度>-<取值>，多个维度用 __ 连接。
    指纹是对
    {task_id, changed, parent_hashes, mutator_sha256} 做 JSON 序列化（键排序）后的 SHA-256 前 8 位。把原题文件哈希和
    题包源码哈希也算进去，是为了让"参数相同、但原题或 mutators.py 变了"的分支拿到不同的 content_id；验收的确定性
    检查和 worker 的"排队期间分支被重建"检查比对的也都是这个值。
    例：channel-period-compare-L4-017 改动 {"scale_and_weighted_rate_skew": "rows_5000_skewed_commission"} 得到
    channel-period-compare-L4-017__scale_and_weighted_rate_skew-rows_5000_skewed_commission__d56a2bb8。
    """
    if not changed:
        tag = "baseline"
    else:
        tag = "__".join(f"{k}-{changed[k]}" for k in sorted(changed))
    payload = json.dumps(
        {
            "task_id": spec.id,
            "changed": changed,
            "parent_hashes": parent_hashes,
            "mutator_sha256": mutator_hash,
        },
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:8]
    return f"{spec.id}__{tag}__{digest}"


def _params_cache_key(params: dict[str, Any]) -> str:
    """参数字典的规范化字符串（键排序的 JSON），用作题面缓存 _instruction_cache 的键。"""
    return json.dumps(params, sort_keys=True, ensure_ascii=False)


class WorkBuddyTask(TaskPackage):
    """WorkBuddy 的题包基类：一个实例对应一道题，负责生成分支（generate）和验收分支（acceptance）。

    四个装配层是类属性，生效顺序固定为 initial_state → interaction → feedback → agent，见 apply_layers()。
    题包可以在自己的 task.py 里定义 Task(WorkBuddyTask)，覆写其中一层或 generate()；没有 task.py 的题包用 DefaultWorkBuddyTask。
    实例由 WorkBuddyService.package() 创建，不直接构造。
    """

    bench_dir: Path = BENCH_DIR
    agent_layer: WorkBuddyAgentLayer = WorkBuddyAgentLayer()
    initial_state_layer: WorkBuddyInitialStateLayer = WorkBuddyInitialStateLayer(agent_layer)
    interaction_layer: WorkBuddyInteractionLayer = WorkBuddyInteractionLayer(agent_layer)
    feedback_layer: WorkBuddyFeedbackLayer = WorkBuddyFeedbackLayer(interaction_layer)

    def __init__(self, directory: str | Path, source: str | Path | None = None, *, bench_dir: Path | None = None):
        """读取题包的 manifest.json，并绑定上游只读原题目录。

        directory 是题包源码目录 task-packages/tasks/<task_id>/。
        source 是上游原题目录，省略时取 <bench_dir>/<spec.dataset_dir>/tasks/<spec.id>。
        manifest.json 不存在时抛 FileNotFoundError；内容不符合 WorkBuddyTaskSpec 时抛 pydantic 的 ValidationError。
        self.manifest 保留文件的原始字典（包括模型不认识的键），四层装配按原样读它的 runtime 段（如 workdir）。
        """
        self.package_dir = Path(directory)
        if bench_dir is not None:
            self.bench_dir = Path(bench_dir)
        ensure_workbuddy_src(self.bench_dir)
        raw_manifest = read_json(self.package_dir / "manifest.json")
        self.spec: WorkBuddyTaskSpec = WorkBuddyTaskSpec.model_validate(raw_manifest)
        self.subset: str = self.spec.subset
        self.dataset_root: Path = self.bench_dir / self.spec.dataset_dir
        resolved_source = Path(source) if source is not None else (self.dataset_root / "tasks" / self.spec.id)
        super().__init__(self.spec, resolved_source)
        self.manifest = raw_manifest
        self._instruction_cache: dict[str, str] = {}

    def _load_mutators(self) -> tuple[Path | None, ModuleType | None, str, dict[str, str]]:
        """动态加载本题的 mutators 模块，返回 (模块路径, 模块对象, 源码汇总哈希, 各文件哈希)。

        模块文件名取自 spec.mutator_module（缺省 mutators.py），文件不存在时返回 (None, None, "", {})。
        加载前先调用 _isolate_task_modules() 清掉别的题包留下的 rules 等模块。
        mutator_hash 是题包目录下全部 .py 的哈希再取哈希，它参与 content_id 的计算。
        """
        from workbuddy_bench.env_harness.workspace_io import sha256_file

        mutator_path = self.package_dir / self.spec.mutator_module
        if not mutator_path.is_file():
            return None, None, "", {}
        # rules.py / eval_kit.py 的内容会被拼进生成的文件，所以溯源哈希覆盖题包的全部模块，而不只是 mutators.py。
        package_hashes = {p.name: sha256_file(p) for p in sorted(self.package_dir.glob("*.py"))}
        mutator_hash = hashlib.sha256(json.dumps(package_hashes, sort_keys=True).encode()).hexdigest()
        _isolate_task_modules(self.package_dir)
        mod = _load_python_module(
            mutator_path,
            f"wb_tp_mutators_{self.subset}_{self.spec.id.replace('-', '_')}",
        )
        return mutator_path, mod, mutator_hash, package_hashes

    def _load_oracle(self) -> ModuleType | None:
        """动态加载本题的 oracle 模块；spec.oracle_module 没有声明或文件不存在时返回 None。

        acceptance() 从这个模块里取两个钩子：validate_branch_host（宿主机检查）和 build_oracle_workbook（Docker 验收）。
        """
        if not self.spec.oracle_module:
            return None
        oracle_path = self.package_dir / self.spec.oracle_module
        if not oracle_path.is_file():
            return None
        _isolate_task_modules(self.package_dir)
        return _load_python_module(
            oracle_path,
            f"wb_tp_oracle_{self.subset}_{self.spec.id.replace('-', '_')}",
        )

    def context(
        self,
        directory: Path,
        params: dict[str, Any],
        *,
        mutators_mod: ModuleType | None = None,
    ) -> WorkBuddyLayerContext:
        """构造四层装配共用的上下文 WorkBuddyLayerContext。

        branch_task_dir 是这道题在分支微数据集里的目录 directory/<数据集目录名>/tasks/<题号>，
          数据集目录名取自 spec.dataset_dir 的最后一段（如 wb-bench-office-v1.0）。
        runtime_overrides 记下两个运行时开关 practice_feedback_mode（缺省 none）和 judge_mode（缺省 rule_only）：它们不改题包里的文件，
          而是写进 branch_manifest.json，由 run_branch() 取走。
        instruction 固定为空串，因为 WorkBuddy 的题面 instruction.md 由 mutator 改写，不从这里覆写。
        """
        branch_task_dir = directory / self.dataset_root.name / "tasks" / self.spec.id
        return WorkBuddyLayerContext(
            task_id=self.spec.id,
            source=self.source,
            package_dir=self.package_dir,
            directory=directory,
            params=params,
            manifest=self.manifest,
            instruction="",
            subset=self.subset,
            dataset_root=self.dataset_root,
            branch_task_dir=branch_task_dir,
            spec=self.spec,
            mutators_mod=mutators_mod,
            runtime_overrides={
                "practice_feedback_mode": params.get("practice_feedback_mode", "none"),
                "judge_mode": params.get("judge_mode", "rule_only"),
            },
        )

    def apply_layers(self, ctx: WorkBuddyLayerContext) -> None:
        """按 initial_state → interaction → feedback → agent 的顺序，把四层依次装配到分支目录上。

        顺序不能换：initial_state 先复制原题、搭好微数据集壳，后面的层才有文件可改；feedback 层的 start-state 校验和防泄漏审计针对的是全部 mutator 跑完之后的状态，
          所以必须在 interaction 之后；agent 层只改 task.toml 里的时限。
        """
        self.initial_state_layer.apply(ctx)
        self.interaction_layer.apply(ctx)
        self.feedback_layer.apply(ctx)
        self.agent_layer.apply(ctx)

    def instruction(self, params: dict[str, Any]) -> str:
        """返回这组参数生效后的题面正文，供预览和写 branch.json 使用。
        三种情况：

        1. 这组参数刚构建过（缓存 _instruction_cache 里有）：直接返回缓存；
        2. 参数全是默认值：就是原题，直接读原题目录的 instruction.md，不构建；
        3. 其余：在系统临时目录（前缀 wb_preview_）里完整生成一次分支，读回 instruction.md 并放进缓存。
           WorkBuddy 的题面由 mutator 改写，不构建就拿不到最终正文。
        generate() 构建分支时也会填充这个缓存，所以物化之后 BranchService._build 再调用本函数不会重复构建。
        """
        normalized = self.normalize(params)
        key = _params_cache_key(normalized)
        if key in self._instruction_cache:
            return self._instruction_cache[key]
        if all(normalized.get(k) == v for k, v in self.spec.defaults.items()):
            return self.original_instruction()
        with TemporaryDirectory(prefix="wb_preview_") as tmp:
            work = Path(tmp) / self.spec.id
            work.mkdir()
            self.generate(work, normalized)
            return self._instruction_cache[key]

    def _tracked_files(self, branch_task_dir: Path | None = None) -> list[str]:
        """返回生成哈希时要跟踪的相对路径：题包声明的 tracked_files（没声明时用 DEFAULT_TRACKED_FILES），
          再加上原题和分支里 tests/、solution/ 下的全部文件（不含 __pycache__），排序去重后返回。

        并入这两个目录，是因为困难分支最常改的就是判分器、参考补丁和 judge 相关文件，它们不能落在清单哈希和验收比较的范围之外。
        branch_task_dir 为 None 时只看原题。
        例：channel-period-compare-L4-017 的 manifest 声明了 6 个 tracked_files；原题 tests/ 下还有 tests/judge.yaml、tests/grading/score_core.py 等 6 个文件，
          一并纳入，实际跟踪 12 个。
        """
        declared = list(self.spec.tracked_files or DEFAULT_TRACKED_FILES)
        roots = [self.source] + ([branch_task_dir] if branch_task_dir is not None else [])
        extra = [
            str(path.relative_to(root))
            for root in roots
            for sub in ("tests", "solution")
            for path in sorted((root / sub).rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts
        ]
        return sorted(set(declared) | set(extra))

    def generate(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """在 directory 下生成分支，写入 branch_manifest.json，返回构建统计 facts。

        directory 是分支目录：物化时是 BranchService 的临时构建目录，预览题面时是系统临时目录。
        步骤：
        1. normalize() 补齐默认值并校验参数，changed 只留下非默认值的维度；
        2. 加载 mutators、构造上下文，apply_layers() 跑完四层（微数据集壳、mutator 改写、start-state 校验、隔离审计）；
        3. 对跟踪文件分别算原题哈希 parent_hashes 和分支哈希 branch_hashes，两者不同的就是 changed_files；
        4. 汇总兼容等级、算 content_id，把 resolved_params、runtime_overrides 和溯源哈希写进 branch_manifest.json。
        返回的 facts 与 branch_manifest.json 的内容大部分重合，BranchService 把它存进 branch.json 的 facts 字段。
        抛错：参数非法抛 ValueError；题包缺少 mutator 模块抛 RuntimeError，模块里找不到 mutator 函数抛 AttributeError；
        start-state 校验或隔离审计失败抛 RuntimeError。
        任何一步抛错都不会写出 branch_manifest.json。
        """
        from workbuddy_bench.env_harness.workspace_io import sha256_files

        normalized = self.normalize(params)
        # 只记录与默认值不同的维度：content_id 的标签和分支的兼容等级都只看这部分。
        changed = {k: v for k, v in normalized.items() if v != self.spec.defaults.get(k)}
        mutator_path, mutators_mod, mutator_hash, package_hashes = self._load_mutators()

        ctx = self.context(directory, normalized, mutators_mod=mutators_mod)
        self.apply_layers(ctx)

        tracked = self._tracked_files(ctx.branch_task_dir)
        # 先对原题算一遍哈希，它进入 content_id；下面再对分支算一遍，两者之差就是 changed_files。
        parent_hashes = sha256_files(self.source, tracked)

        # 四层跑完后读回最终的 instruction.md 并放进缓存；branch.json 的 instruction 字段取的就是它。
        instr_path = ctx.branch_task_dir / "instruction.md"
        rendered_instruction = (
            instr_path.read_text(encoding="utf-8") if instr_path.is_file() else self.original_instruction()
        )
        self._instruction_cache[_params_cache_key(normalized)] = rendered_instruction

        # sha256_files() 对不存在的跟踪文件记 None，所以"原题有、分支里被 mutator 删掉"也会出现在 changed_files 里。
        branch_hashes = sha256_files(ctx.branch_task_dir, tracked)
        changed_files = sorted(rel for rel in tracked if parent_hashes.get(rel) != branch_hashes.get(rel))
        compat, comparable = _aggregate_compatibility(self.spec, changed)
        content_id = _compute_content_id(self.spec, changed, parent_hashes, mutator_hash)

        # BranchService._build() 在 .build-* 临时目录内构建后再原子重命名到最终目录；
        # branch_manifest.json 中的路径须记录发布后的最终路径，供 runner/validator 直接消费。
        final_branch_dir = (
            directory.parent.parent / directory.name
            if directory.parent.name.startswith(".build-")
            else directory
        ).resolve()
        final_micro_root = final_branch_dir / self.dataset_root.name

        # mutator 的位置：在 bench_dir 之下就记相对路径，否则记绝对路径。
        try:
            mutator_rel = str(mutator_path.relative_to(self.bench_dir)) if mutator_path else ""
        except ValueError:
            mutator_rel = str(mutator_path) if mutator_path else ""

        branch_manifest: dict[str, Any] = {
            "schema_version": BRANCH_MANIFEST_SCHEMA_VERSION,
            "branch_id": directory.name,
            "content_id": content_id,
            "benchmark": "workbuddy",
            "subset": self.subset,
            "parent_task_id": self.spec.id,
            "parent_dataset_dir": self.spec.dataset_dir,
            "branch_dataset_root": str(final_micro_root),
            "branch_dataset_tasks_dir": str(final_micro_root / "tasks"),
            "resolved_params": normalized,
            "changed_params": changed,
            "grading_compatibility": compat,
            "comparable_to_parent": comparable,
            "mutations": ctx.mutation_log,
            "runtime_overrides": ctx.runtime_overrides,
            "start_state_checks": ctx.start_state_checks,
            # 审计不通过时 WorkBuddyFeedbackLayer.apply 已经抛错，走不到这里；原题基线不做审计，也记为通过。
            "isolation_audit": {"passed": True, "violations": []},
            "provenance": {
                "mutator_module": mutator_rel,
                "mutator_sha256": mutator_hash,
                "package_sha256": package_hashes,
                "parent_sha256": parent_hashes,
                "branch_sha256": branch_hashes,
                "changed_files": changed_files,
            },
        }
        write_json(directory / "branch_manifest.json", branch_manifest)

        return {
            "subset": self.subset,
            "dataset_dir": self.spec.dataset_dir,
            "branch_dataset_root": str(final_micro_root),
            "branch_dataset_tasks_dir": str(final_micro_root / "tasks"),
            "content_id": content_id,
            "grading_compatibility": compat,
            "comparable_to_parent": comparable,
            "changed_files": changed_files,
            "runtime_overrides": ctx.runtime_overrides,
            "start_state_checks": ctx.start_state_checks,
            "isolation_audit": {"passed": True, "violations": []},
            "mutations": ctx.mutation_log,
            "provenance": branch_manifest["provenance"],
        }

    def acceptance(self, directory: Path, params: dict[str, Any]) -> dict[str, Any]:
        """验收一个分支目录，返回验收报告；BranchService.acceptance 再把它写成分支目录下的 acceptance.json。

        报告形如 {"benchmark": "workbuddy", "subset": "office", "task_id": ..., "params": {...}, "method": "native-host", "passed": true, "checks": [{"name", "passed", "detail", "skipped"}]}。
        passed 是所有检查全部通过。
        五步依次是：
        0. materialized_matches_manifest：分支目录里现存的文件与清单记录的哈希一致，见 _materialized_drift；
        1. fork_determinism_sha256：在临时目录里用同一组参数重新生成，content_id 和逐文件哈希都相同才算确定；
        2. manifest_start_and_isolation：生成时记录的 start-state 检查和隔离审计都通过；
        3. 题包 oracle.py 的 validate_branch_host 返回的宿主机检查，名字由题目自己定（如 host_oracle_passes_full）；
        4. 仅 code 分集：参考解 tests/gold.patch 和 solution/solve.sh 在分支自己的判分器上必须全过，
             对应 reference_gold_patch_passes_full、reference_solve_sh_passes_full 两项；被跳过时怎么算，见 _resolve_skipped_references；
        5. 仅 office 分集、且 oracle.py 定义了 build_oracle_workbook：再跑一次原生 Docker 验收（validate_branch），只追加前面没出现过的检查，
             method 变为 native-docker。
        分支缺少 branch_manifest.json 时抛 FileNotFoundError。
        第 1 步会重新执行 mutator，第 4、5 步会起进程或容器。
        """
        from workbuddy_bench.env_harness.schema import BranchHandle, ValidationCheck
        from workbuddy_bench.env_harness.validator import (
            _host_scratch_root,
            _reference_solution_host_checks,
            validate_branch,
        )

        manifest_path = directory / "branch_manifest.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(f"分支缺少 branch_manifest.json：{manifest_path}")
        branch_manifest = read_json(manifest_path)
        branch_task_dir = directory / self.dataset_root.name / "tasks" / self.spec.id
        # 优先用清单里记录的参数，而不是 branch.json 的 params：要验收的是磁盘上这份分支实际生成时的参数。
        resolved = branch_manifest.get("resolved_params") or self.normalize(params)
        checks: list[ValidationCheck] = []

        # 0. 现存物化目录检查：后续检查都基于重新生成的结果，须先确认现存文件与清单记录一致
        recorded = branch_manifest.get("provenance", {}).get("branch_sha256") or {}
        intact, drift_detail = _materialized_drift(branch_task_dir, self.source, recorded)
        checks.append(
            ValidationCheck(name="materialized_matches_manifest", passed=intact, detail=drift_detail)
        )

        # 1. 确定性复现检查：在临时目录里用 resolved_params 重新构建，content_id 与逐文件哈希都要与清单相同。
           # 这两者都不含分支目录名，所以用户给分支起的名字（别名）不影响这项检查。
        with TemporaryDirectory(prefix="wb_det_") as tmp:
            second_dir = Path(tmp) / directory.name
            second_dir.mkdir()
            second_facts = self.generate(second_dir, resolved)
            same_content = second_facts["content_id"] == branch_manifest.get("content_id")
            same_hashes = (
                second_facts["provenance"]["branch_sha256"]
                == branch_manifest["provenance"]["branch_sha256"]
            )
            checks.append(
                ValidationCheck(
                    name="fork_determinism_sha256",
                    passed=same_content and same_hashes,
                    detail=f"same_content_id={same_content}, same_hashes={same_hashes}",
                )
            )

        # 2. Start-state 与防泄漏隔离检查
        start_ok = all(c.get("passed") for c in branch_manifest.get("start_state_checks", []))
        iso_ok = bool((branch_manifest.get("isolation_audit") or {}).get("passed"))
        checks.append(
            ValidationCheck(
                name="manifest_start_and_isolation",
                passed=start_ok and iso_ok,
                detail=f"start_ok={start_ok}, iso_ok={iso_ok}",
            )
        )

        # 3. 宿主机 Oracle 自检
        oracle_mod = self._load_oracle()
        if oracle_mod is not None:
            validate_host = getattr(oracle_mod, "validate_branch_host", None)
            if callable(validate_host):
                host_checks = validate_host(
                    branch_task_dir=branch_task_dir,
                    resolved_params=resolved,
                    parent_task_dir=self.source,
                )
                for item in host_checks:
                    checks.append(
                        ValidationCheck(
                            name=str(item["name"]),
                            passed=bool(item["passed"]),
                            detail=str(item.get("detail", "")),
                        )
                    )

        # 4. Code 赛道参考解（tests/gold.patch + solution/solve.sh）宿主机门禁
        handle = BranchHandle(
            branch_id=directory.name,
            task_id=self.spec.id,
            subset=self.subset,
            branch_dir=directory,
            task_dir=branch_task_dir,
            manifest_path=manifest_path,
            manifest=branch_manifest,
        )
        if self.subset == "code":
            checks.extend(_reference_solution_host_checks(handle, tmp_root=_host_scratch_root(self.bench_dir)))
            # 宿主机缺依赖而被跳过的参考解检查默认算不通过；设置 WORKBUDDY_ACCEPTANCE_ALLOW_SKIPPED=1 才放行。
            checks = _resolve_skipped_references(
                checks, allow_skipped=_env_flag("WORKBUDDY_ACCEPTANCE_ALLOW_SKIPPED", False)
            )

        # 5. 可选 Docker 验收：仅 office 分集，且 oracle.py 定义了 build_oracle_workbook。
           # WORKBUDDY_ACCEPTANCE_DOCKER 没有设置时默认开启（下面 _env_flag 的第二个参数），设为 0 关闭。
        run_docker = _env_flag("WORKBUDDY_ACCEPTANCE_DOCKER", True)
        used_docker = False
        if (
            run_docker
            and self.subset == "office"
            and oracle_mod is not None
            and callable(getattr(oracle_mod, "build_oracle_workbook", None))
        ):
            used_docker = True
            docker_report = validate_branch(
                handle,
                run_docker=True,
                repo_root=self.bench_dir,
                catalog_root=self.package_dir.parent,
            )
            # 原生 validator 会把宿主机已经做过的检查再报告一遍，同名的只保留前面已有的那条。
            seen = {c.name for c in checks}
            for item in docker_report.checks:
                if item.name not in seen:
                    checks.append(item)

        return {
            "benchmark": "workbuddy",
            "subset": self.subset,
            "task_id": self.spec.id,
            "params": resolved,
            "method": "native-docker" if used_docker else "native-host",
            "passed": all(c.passed for c in checks),
            "checks": [asdict(c) for c in checks],
        }


class DefaultWorkBuddyTask(WorkBuddyTask):
    """题包目录里没有 task.py 时使用的任务类：不做任何覆写，四层装配和验收全部沿用 WorkBuddyTask。"""


class WorkBuddyService(BranchService):
    """WorkBuddy 的分支服务：题包清单的加载、分支的生命周期（校验、物化、重建、删除、验收）和原生评测的提交与查询。

    父类 BranchService 提供与评测无关的那一半（compose / preview / materialize / update / delete / branches / acceptance），
      它通过本类的 package(task_id) 拿到 WorkBuddyTask 实例。
    本类补上 WorkBuddy 特有的部分：题号写法的归一化（normalize_task_id）、题包 task.py 的动态加载（package）、预览结果的补充字段（_enrich_view），
      以及 run / run_root / get_run。
    WorkBuddyAdapter 持有一个实例；registry.EnvInterface.update 也会直接用到 adapter.service。
    """

    def __init__(self, bench_dir: Path | None = None):
        """绑定目录。
        bench_dir 省略时是 <项目根>/benchmarks/workbuddy。

        branches_dir 传给父类，是 task-packages/branches/；tasks_dir 是 task-packages/tasks/；
        output_dir 是新运行记录的根目录 output/runs/（历史运行的位置见 RUNS）。
        """
        self.bench_dir = (bench_dir or BENCH_DIR).resolve()
        ensure_workbuddy_src(self.bench_dir)
        super().__init__(self.bench_dir / "task-packages" / "branches")
        self.tasks_dir = self.bench_dir / "task-packages" / "tasks"
        self.repo_root = self.bench_dir.parents[1]
        self.output_dir = layout.runs_dir(self.repo_root, "workbuddy")

    def normalize_task_id(self, task_id: str) -> str:
        """把调用方写的题号归一化成任务包目录名，返回题号本身。

        接受两种写法：<task_id>，以及历史的 <subset>/<task_id>。
        后一种写法里分集必须是 code、office、web 之一，并且要与题包 manifest.json 的 subset 一致，否则报错；分集前缀只用来核对，不参与定位，因为题包目录是平铺的。
        例：normalize_task_id("office/channel-period-compare-L4-017") 返回 "channel-period-compare-L4-017"；
        normalize_task_id("code/channel-period-compare-L4-017") 抛 InterfaceError，说明题目属于分集 'office'。
        题号含非法字符时抛 ValueError（identifier），任务包不存在时抛 InterfaceError。
        """
        subset_filter: str | None = None
        if "/" in task_id:
            subset_filter, raw_id = task_id.split("/", 1)
            if subset_filter not in ("code", "office", "web"):
                raise ValueError(f"未知 WorkBuddy 分集：{subset_filter!r}")
            tid = identifier(raw_id)
        else:
            tid = identifier(task_id)

        manifest_path = self.tasks_dir / tid / "manifest.json"
        if not manifest_path.is_file():
            raise InterfaceError(f"workbuddy 任务包不存在：{tid}")
        if subset_filter is not None:
            actual_subset = read_json(manifest_path).get("subset")
            if actual_subset != subset_filter:
                raise InterfaceError(f"题目 {tid} 属于分集 {actual_subset!r}，与请求的 {subset_filter!r} 不匹配")
        return tid

    def packages(self) -> list[dict[str, Any]]:
        """按题号排序列出 task-packages/tasks/*/manifest.json 的原始字典；WorkBuddyAdapter.list_tasks() 的数据来源。"""
        return [read_json(p) for p in sorted(self.tasks_dir.glob("*/manifest.json"))]

    def describe(self, task_id: str) -> dict[str, Any]:
        """返回题目 manifest.json 的原始字典，不过模型；task_id 可以带分集前缀。"""
        tid = self.normalize_task_id(task_id)
        return read_json(self.tasks_dir / tid / "manifest.json")

    def load_spec(self, task_id: str) -> WorkBuddyTaskSpec:
        """返回经 WorkBuddyTaskSpec 校验的强类型清单；manifest.json 不符合协议时抛 pydantic 的 ValidationError。"""
        return WorkBuddyTaskSpec.model_validate(self.describe(task_id))

    def package(self, task_id: str) -> WorkBuddyTask:
        """返回题目的 WorkBuddyTask 实例，父类用它做组合校验、构建分支和验收。

        题包目录里有 task.py 时，按路径加载它并取其中的 Task 类；没有时用 DefaultWorkBuddyTask。
        两种情况的实例都绑定题包目录和上游原题目录，见 WorkBuddyTask.__init__。
        """
        tid = self.normalize_task_id(task_id)
        directory = self.tasks_dir / tid
        task_cls: type[WorkBuddyTask] = DefaultWorkBuddyTask
        if (directory / "task.py").is_file():
            mod = _load_python_module(directory / "task.py", f"workbuddy_tasks.{tid.replace('-', '_')}")
            task_cls = mod.Task
        return task_cls(directory, bench_dir=self.bench_dir)

    def _enrich_view(self, spec: WorkBuddyTaskSpec, data: dict[str, Any]) -> dict[str, Any]:
        """在 compose / preview 的通用结果上补三个 WorkBuddy 专属字段，只针对本次改动的维度：

        - subset：题目所属分集；
        - linked_mutations：{维度名: [{target, action}, ...]}，改这个维度会联动改到哪些文件、怎么改；
        - value_descriptions：{维度名: 该取值的说明}；选到的取值没有说明时，不出现这个键。
        例：compose("channel-period-compare-L4-017", {"scale_and_weighted_rate_skew": "rows_5000_skewed_commission"}) 的返回值，
          除通用的 task_id / params / layers / changes / comparability 外，
          多出 "subset": "office"、三条 linked_mutations（target 依次是 environment/workspace.tar.gz (input/*.xlsx)、tests/gold/gold_answer.json 和 tests/grading/eval_core.py）和一条 value_descriptions。
        """
        dmap = spec.dimension_map
        changed = data.get("changes") or {}
        linked_mutations = {
            name: [m.model_dump() for m in dmap[name].linked_mutations]
            for name in changed
            if name in dmap and dmap[name].linked_mutations
        }
        value_descriptions = {
            name: dmap[name].option_description_map()[str(data["params"][name])]
            for name in changed
            if name in dmap and str(data["params"][name]) in dmap[name].option_description_map()
        }
        return {
            **data,
            "subset": spec.subset,
            "linked_mutations": linked_mutations,
            "value_descriptions": value_descriptions,
        }

    def compose(
        self,
        task_id: str,
        selection: dict[str, Any] | None = None,
        *,
        parent_branch_id: str | None = None,
    ) -> dict[str, Any]:
        """校验一组参数并返回补全后的视图，不写磁盘；task_id 可带分集前缀，返回值的形状见 _enrich_view。

        传 parent_branch_id 时，以那个分支的参数为基线计算 changes；对照分支必须属于同一道题，否则抛 ValueError。
        """
        tid = self.normalize_task_id(task_id)
        data = super().compose(tid, selection, parent_branch_id=parent_branch_id)
        return self._enrich_view(self.load_spec(tid), data)

    def preview(self, task_id: str, selection: dict[str, Any] | None = None) -> dict[str, Any]:
        """校验参数并渲染最终题面 instruction，连同联动变更预览一起返回，不写磁盘；task_id 可带分集前缀。

        参数不全是默认值时，取题面要在系统临时目录里完整构建一次分支，见 WorkBuddyTask.instruction。
        """
        tid = self.normalize_task_id(task_id)
        data = super().preview(tid, selection)
        return self._enrich_view(self.load_spec(tid), data)

    def run(self, branch_id: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
        """把一个分支提交给 WorkBuddy 的原生 Harbor 链路，返回这次运行的记录（run.json 的内容，含 run_id、status、config）。

        branch_id 是分支目录名。
        config 只接受下面三个键，出现别的键直接抛 ValueError：
        - "harness"（字符串）：覆盖作业模板里的执行框架，写成 "<框架>/<版本>"，如 "codex/local"、"opencode/2.3.0"。
          不传时，原生运行器先看环境变量 WORKBUDDY_HARNESS，再看作业模板 configs/jobs/<subset>.yaml 里的值（现为 "deepseek-harness/local"）。
        - "dry_run"（布尔，缺省 False）：True 时只让原生启动器解析并打印作业清单，不构建镜像、不跑智能体；当前进程同步等它结束，status 是 "planned"（失败时是 "error"）。
          False 时后台执行，立即返回 status="queued" 的记录。
        - "base_trial"（路径字符串）：一个原题试次目录，须含 result.json。
          运行结束后以它为基线，与本次试次做同题、同配置核对，结果写进 run.json 的 comparison，规则见 results.compare_trials。
          例："output/office/native/2026-11-21__17-25-59/channel-period-compare-L4-017__LbFikBe"。

        过程：读分支的 branch_manifest.json → create_run() 在 output/runs/ 下建 run-<时间戳>-<随机串> 目录，
          写入 status="queued" 的 run.json → 非 dry_run 时 submit() 启动后台子进程 worker.py（命令见下面的 worker_cmd），由它把状态改成 running，
          结束后写成 completed 或 error。

        并发：env_interface 这一层没有锁，靠三件事保证互不干扰。
        1. 同一分集同时只能跑一个原生作业。
           这一点由 benchmarks/workbuddy/run.sh 保证：它用 flock -n 独占 <项目根>/runtime/docker/workbuddy-<subset>/workbuddy-job.lock，
             拿不到锁就立刻退出，对应的运行记录以 error 结束；不同分集的锁文件不同，可以并行。
        2. run.json 的写入都是先写临时文件再替换，轮询 get_run() 读到的总是完整的 JSON。
        3. 分支在排队期间被重建时，worker 启动后发现 content_id 对不上会拒绝执行，不会用新分支跑旧提交。

        抛错：config 不合法抛 ValueError；分支不存在或没有 branch_manifest.json 抛 FileNotFoundError；dry_run 的子进程以非零码退出抛 InterfaceError（细节在运行目录的 launch.log 里）。
        """
        branch_id = identifier(branch_id)
        config = config or {}
        # 多一个键都拒绝：如果悄悄忽略，调用方会以为某个参数（例如预算）生效了，实际原生链路根本不认它。
        if set(config) - {"harness", "dry_run", "base_trial"}:
            raise ValueError("WorkBuddy 支持 harness、dry_run 和 base_trial")
        # 在这里就把路径解析成绝对路径，并确认 result.json 存在：worker 是另一个进程、工作目录不同，而排队的作业要等到它启动时才会发现路径不对。
        if config.get("base_trial"):
            base = Path(config["base_trial"]).resolve()
            if not (base / "result.json").is_file():
                raise ValueError("base_trial 应指向包含 result.json 的原题试次目录")
            config = {**config, "base_trial": str(base)}
        if "dry_run" in config and type(config["dry_run"]) is not bool:
            raise ValueError("dry_run 应为布尔值")
        if "harness" in config and not isinstance(config["harness"], str):
            raise ValueError("harness 应为字符串")

        branch_dir = self.branches_dir / branch_id
        manifest_path = branch_dir / "branch_manifest.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(f"分支不存在或缺少 branch_manifest.json：{branch_id}")
        branch_manifest = read_json(manifest_path)

        directory, record = create_run(
            self.output_dir,
            branch_id,
            config,
            benchmark="workbuddy",
            subset=branch_manifest["subset"],
            task_id=branch_manifest["parent_task_id"],
            content_id=branch_manifest["content_id"],
            grading_compatibility=branch_manifest["grading_compatibility"],
        )
        worker_cmd = [
            sys.executable,
            "-B",
            "-m",
            "env_interface.adapters.workbuddy.worker",
            str(directory),
            str(branch_dir),
        ]
        # dry_run：当前进程同步等 worker 结束，输出写进 launch.log；worker 已把失败写进 run.json，这里再抛 InterfaceError。
        if config.get("dry_run"):
            try:
                with (directory / "launch.log").open("wb") as log:
                    proc = subprocess.run(worker_cmd, cwd=self.repo_root, stdout=log, stderr=subprocess.STDOUT)
                if proc.returncode:
                    raise InterfaceError(f"WorkBuddy 预览失败，见 {directory / 'launch.log'}")
                return read_json(directory / "run.json")
            except OSError as exc:
                finish(directory, record, "error", error=str(exc))
                raise
        # 非 dry_run：立即返回 queued 记录。
        # worker 在独立会话里运行（start_new_session=True），不随本进程退出而终止。
        return submit(directory, record, worker_cmd, self.repo_root)

    #: 运行记录可能所在的位置，都相对于 output/。"
    #: runs" 是统一布局 layout.runs_dir() 指定的位置，create_run() 只往这里写；"env_interface" 里封存的是统一布局之前的运行，只读不写。
    #: locate() 按这个顺序查找，先找到的为准。
    RUNS = ("runs", "env_interface")

    def run_root(self, run_id: str) -> Path:
        """返回一次运行的目录：新运行在 output/runs/<run_id>，封存的历史运行在 output/env_interface/<run_id>。

        两处都没有时抛 FileNotFoundError（由 locate 抛出）。
        """
        return locate([layout.output_dir(self.repo_root, "workbuddy") / name for name in self.RUNS], run_id)

    def get_run(self, run_id: str) -> dict[str, Any]:
        """按 run_id 返回运行记录，并在记录里补上 current_version 字段。

        记录来自 run_root(run_id)/run.json，新运行和封存的历史运行都能读。
        current_version 表示记录里的 content_id 是否还等于分支当前 branch_manifest.json 里的 content_id：分支被 update 重建过，
          或者分支目录已被删除时为 False。
        为 False 时，记录里已有的 comparison（与原题基线的对照结果）被替换成 {"state": "version_mismatch"}，
          因为它对照的是旧版本的分支；reward、profile 等其余字段原样保留。
        例：output/env_interface/run-20261215T145957-c68b35ec 的分支没有变过，返回的记录里 current_version 是 True；
        output/env_interface/run-20261126T071941-cf4eaae6 的分支目录已不存在，current_version 是 False。
        运行记录不存在时抛 FileNotFoundError。
        """
        record = read_json(self.run_root(run_id) / "run.json")
        # 分支重建之后 content_id 可能改变。
        # 这里不改写 reward 等原始成绩，只标注它们是否还对应分支的当前版本。
        path = self.branches_dir / record["branch_id"] / "branch_manifest.json"
        current = read_json(path).get("content_id") if path.is_file() else None
        record["current_version"] = bool(current and current == record.get("content_id"))
        if not record["current_version"] and "comparison" in record:
            record["comparison"] = {"state": "version_mismatch"}
        return record
