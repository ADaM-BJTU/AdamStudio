"""跨评测共用的分支生命周期服务：组合校验、原子创建/干净重建、删除与验收落盘。

分支（branch）：在原题上按参数组合出来的变体。
这个基类管的是所有评测都一样的那部分——分支目录放在哪、branch.json 怎么写、怎样保证磁盘上的分支"要么是完整的旧版本、要么是完整的新版本"；题目具体怎么生成交给子类提供的 TaskPackage（见 task_package.py）。

上游是各评测的服务类（adapters/*/service.py 里继承 BranchService）和 registry.EnvInterface；下游是 editor.compose.compose（参数校验）、TaskPackage（instruction / generate / acceptance）和 tools.records（标识校验、原子写 JSON）。

分支目录由子类在构造时指定，三个内置评测都是各自的 task-packages/branches/。
每个分支一个子目录，以 branch.json 为准。
以 SkillsBench 为例：

    branches/econ-detrending-correlation-hard-final/
    ├── branch.json          参数、题面、相对原题的改动、可比性、生成时间
    ├── acceptance.json      验收之后才有；branches() 据此报 accepted
    ├── task.md              题面
    └── environment/         可运行的环境（Dockerfile、输入数据、opencode.json ...）

原子性靠"临时目录 + rename"：新内容先写进 branches/.build-*/<branch_id>/，
  写完连 branch.json 一起 rename 到正式位置（同一个文件系统上 rename 是原子的），见 _build。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from typing import Any

from ..editor.compose import compose as compose_params
from ..spec.schema import BranchRecord
from tools.records import identifier, new_id, now, read_json, write_json


class BranchService(ABC):
    """任务包加载由子类提供，分支预览、CRUD 与验收记录由公共基类统一处理。

    子类只需实现 package(task_id)（返回该题的 TaskPackage）；compose / preview / materialize / update / delete / branches / acceptance 都在这里。
    各评测的服务类继承它，例如 SkillsBenchService、WorkBuddyService。
    """

    def __init__(self, branches: str | Path):
        """指定分支产物根目录（如 benchmarks/skillsbench-v1.1/task-packages/branches）。

        所有分支目录都在它之下；临时构建目录 .build-* 也建在这里，这样最后的 rename 不跨文件系统。
        """
        self.branches_dir = Path(branches)

    @abstractmethod
    def package(self, task_id: str):
        """返回指定题目的 TaskPackage 实例。

        子类按题号定位任务包目录和原题目录并构造；题目不存在时由子类抛错（SkillsBench 抛 InterfaceError）。
        """

    def compose(self, task_id: str, selection: dict[str, Any] | None = None, *, parent_branch_id: str | None = None) -> dict[str, Any]:
        """补全参数、校验约束、按四层归类并推导 changes 与可比性（不写磁盘）。

        parent_branch_id 给出时以该分支的参数为基线计算 changes——分支必须属于同一个任务包，否则抛 ValueError("对照分支应来自同一个任务包")；不给时以原题的 defaults 为基线。
        """
        package = self.package(task_id)
        baseline = package.spec.defaults
        if parent_branch_id:
            parent = self.get_branch(parent_branch_id)
            if parent["task_id"] != task_id:
                raise ValueError("对照分支应来自同一个任务包")
            baseline = parent["params"]
        return compose_params(package.spec, selection or {}, baseline=baseline)

    def preview(self, task_id: str, selection: dict[str, Any] | None = None) -> dict[str, Any]:
        """校验参数组合并渲染最终题面正文 `instruction`（不写磁盘）。

        返回 compose() 的结果加 instruction：package.instruction(补全后的参数)。
        _build() 写进 branch.json 的是同一个调用，所以预览看到的就是将来分支里的题面。
        """
        package = self.package(task_id)
        composed = compose_params(package.spec, selection or {})
        return {**composed, "instruction": package.instruction(composed["params"])}

    def _build(
        self,
        branch_id: str,
        task_id: str,
        selection: dict[str, Any],
        *,
        parent_branch_id: str | None = None,
        experiment: dict[str, Any] | None = None,
        recipe: dict[str, Any] | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """在临时目录从只读原题干净构建分支，并原子发布（overwrite=True 时原子替换旧目录）。

        步骤：
        1. 校验参数（compose），确定目标目录 branches/<branch_id>；不是覆盖而目标已存在时抛 FileExistsError；
        2. 在 branches_dir 下建一个临时目录（.build-xxxx），在里面建 work = .build-xxxx/<branch_id>/；
        3. package.generate(work, params) 从原题生成完整的分支目录；
        4. 组装 BranchRecord，把 branch.json 写进 work；
        5. 发布：overwrite 且旧目录存在时，先把旧目录 rename 到临时目录里的 .old-<branch_id>，再把 work rename 到目标位置。
        2～5 都在 with TemporaryDirectory 里：中途任何一步抛错，临时目录连同半成品一起被清掉，正式位置不受影响。
        record["path"] 记的是正式位置（directory），不是临时目录。
        返回写进 branch.json 的那个字典。
        """
        package = self.package(task_id)
        composed = self.compose(task_id, selection, parent_branch_id=parent_branch_id)
        params = composed["params"]
        directory = self.branches_dir / branch_id
        self.branches_dir.mkdir(parents=True, exist_ok=True)
        # 不是覆盖模式而目标已存在：materialize 的语义是"新建"，不能悄悄盖掉已有的分支。
        if not overwrite and directory.exists():
            raise FileExistsError(f"分支已存在：{branch_id}")

        # 临时目录建在 branches_dir 里面：work 和目标位置在同一个文件系统上，下面的 rename 才是原子的。
        with TemporaryDirectory(prefix=".build-", dir=self.branches_dir) as temporary:
            work = Path(temporary) / branch_id
            work.mkdir()
            # 每次都从只读原题重新生成，不在旧分支目录上改：上一版的配置文件不会残留在新分支里。
            facts = package.generate(work, params)
            record = BranchRecord(
                branch_id=branch_id,
                task_id=package.spec.id,
                path=str(directory),
                params=params,
                instruction=package.instruction(params),
                created_at=now(),
                parent_branch_id=parent_branch_id,
                changes=composed["changes"],
                layers=composed["layers"],
                comparability=composed["comparability"],
                recipe=recipe or {},
                experiment=experiment or {},
                facts=facts,
            ).model_dump()
            write_json(work / "branch.json", record)
            # 旧目录先挪进临时目录，再让新目录就位：不会出现新旧文件混在一起的目录。
            # 两次 rename 之间目标位置短暂不存在，读者此时看到的是"分支不存在"。
            # 旧目录随 TemporaryDirectory 退出时一起删除。
            if overwrite and directory.exists():
                directory.rename(Path(temporary) / f".old-{branch_id}")
            work.rename(directory)
        return record

    def materialize(
        self,
        task_id: str,
        selection: dict[str, Any] | None = None,
        name: str | None = None,
        experiment: dict[str, Any] | None = None,
        parent_branch_id: str | None = None,
        recipe: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """创建新分支目录并写入 branch.json（同名已存在时报错）。

        分支编号：给了 name 就是 <task_id>-<name>（name 先经 identifier 校验：字母、数字、短横线、下划线、点）；
        没给就是 <task_id>-<UTC 时间>-<8 位随机十六进制>（tools.records.new_id），例如 constraints-scheduling-20261126T031916-06fff953。
        带随机后缀，所以不给 name 可以对同一组参数反复生成。
        """
        branch_id = identifier(f"{task_id}-{identifier(name)}") if name else new_id(task_id)
        return self._build(branch_id, task_id, selection or {}, parent_branch_id=parent_branch_id, experiment=experiment, recipe=recipe)

    def update(
        self,
        branch_id: str,
        selection: dict[str, Any] | None = None,
        *,
        replace: bool = False,
        experiment: dict[str, Any] | None = None,
        recipe: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """从只读原题干净重建并原子替换已有分支（清除过期 acceptance.json，避免旧配置残留）。

        replace=False：没给的维度沿用分支现有参数（{**旧参数, **selection}），只改给出的；replace=True：selection 就是全部参数，其余回到原题默认值。
        parent_branch_id、experiment、recipe 没给时沿用分支记录里的旧值。
        重建出来的目录里没有 acceptance.json：参数变了，旧验收结果不再作数，要重新验收。
        """
        branch_id = identifier(branch_id)
        old = self.get_branch(branch_id)
        merged = dict(selection or {}) if replace else {**old["params"], **(selection or {})}
        return self._build(
            branch_id,
            old["task_id"],
            merged,
            parent_branch_id=old.get("parent_branch_id"),
            experiment=experiment if experiment is not None else old.get("experiment", {}),
            recipe=recipe if recipe is not None else old.get("recipe", {}),
            overwrite=True,
        )

    def delete(self, branch_id: str) -> dict[str, Any]:
        """安全删除指定分支目录（仅限 branches_dir 下合法 identifier）。

        branch_id 先经 tools.records.identifier 校验（字母、数字、短横线、下划线、点，不能带斜杠），所以 "../x" 这样的输入在这里就被拒绝，删不到 branches 目录之外。
        分支不存在抛 FileNotFoundError。
        整个目录用 shutil.rmtree 删除，不进回收站。
        """
        branch_id = identifier(branch_id)
        directory = self.branches_dir / branch_id
        if not directory.is_dir():
            raise FileNotFoundError(f"分支不存在：{branch_id}")
        shutil.rmtree(directory)
        return {"branch_id": branch_id, "deleted": True, "path": str(directory)}

    def get_branch(self, branch_id: str) -> dict[str, Any]:
        """按 branch_id 读取 branch.json 元数据；branch_id 同样先经 identifier 校验。"""
        return read_json(self.branches_dir / identifier(branch_id) / "branch.json")

    def branches(self, task_id: str | None = None) -> list[dict[str, Any]]:
        """列出已有分支摘要（可按 task_id 过滤，并附带验收状态）。

        按分支目录名倒序排列（sorted(..., reverse=True)，不是按生成时间）。
        每项含 branch_id、task_id、params、changes、accepted、created_at、path。
        accepted 读分支目录里 acceptance.json 的 passed：验收过是 True 或 False，没验收过是 None。
        params、changes 等字段用 data.get(...) 取：磁盘上较早的 branch.json 没有 recipe 等字段，这里只取一定有的 branch_id 和 task_id，
          其余缺失时给空值；path 缺失时用实际目录。
        """
        items: list[dict[str, Any]] = []
        for path in sorted(self.branches_dir.glob("*/branch.json"), reverse=True):
            data = read_json(path)
            if task_id and data.get("task_id") != task_id:
                continue
            acc = path.parent / "acceptance.json"
            items.append({
                "branch_id": data["branch_id"],
                "task_id": data["task_id"],
                "params": data.get("params", {}),
                "changes": data.get("changes", {}),
                "accepted": read_json(acc).get("passed") if acc.is_file() else None,
                "created_at": data.get("created_at", ""),
                "path": data.get("path", str(path.parent)),
            })
        return items

    def acceptance_report(self, branch_id: str) -> dict[str, Any] | None:
        """读取已保存的 acceptance.json；尚未验收时返回 None。"""
        path = self.branches_dir / identifier(branch_id) / "acceptance.json"
        return read_json(path) if path.is_file() else None

    def acceptance(self, branch_id: str) -> dict[str, Any]:
        """执行任务专属验收，并将结果写入分支目录的 acceptance.json。

        报告是 package.acceptance(directory, params) 的返回值，再补上 branch_id 和 checked_at（UTC 时间）。
        之后 branches() 的 accepted 和 acceptance_report() 读的都是这个文件。
        分支不存在时 get_branch 读不到 branch.json，抛 FileNotFoundError。
        """
        branch = self.get_branch(branch_id)
        directory = self.branches_dir / branch_id
        report = self.package(branch["task_id"]).acceptance(directory, branch["params"])
        report.update(branch_id=branch_id, checked_at=now())
        write_json(directory / "acceptance.json", report)
        return report
