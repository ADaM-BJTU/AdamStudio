"""构建：把一条处方落到环境编辑器上，并执行驱动程序自己的门禁；任何一步不过就回滚。

物化与验收走现成的环境编辑器（registry.api 的 compose、preview、materialize、acceptance）。
驱动程序另加四道编辑器本身没有的门禁，原因是现有验收只检查"分支自洽"，不检查"这个分支是不是真的新"：

1. 单层：组合结果只改了初始状态、交互、验证器之一（prescriptions.check_single_layer）；
2. 新颖性：分支的逐文件哈希区别于父环境和同题所有已有分支，内容完全相同的分支会被判为重复；
3. mutator 确实执行：每个取了非默认值的维度，都要在分支清单的 mutations 里有执行记录；
   漏写 mutator 的维度是静默空操作，没有这一步它会原样通过验收；
4. 对照臂：改动会让判分不可比（C 级）时必须给对照臂，并且对照臂的公开输入与难臂逐字节相同。

新取值、新维度由构建阶段的 Agent 在**草稿副本**里实现（benchmarks/<评测>/output/evolution/staging/<题号>/），
驱动程序比较草稿与正式题包，把改过的文件落到正式题包（落盘前整包备份到 backup_dir），再跑门禁；
门禁不过时恢复备份、删除新建的分支，把报错交回 Agent 修补，最多 repair_rounds 轮。

一次 build() 的返回值例：

    {'ok': True, 'branch_id': '<题号>-ev-<处方名>', 'control_branch_id': '<题号>-ev-<处方名>-control' 或 None,
     'selection': {…完整参数…}, 'layer': 'feedback', 'authoring': {'changed_files': ['mutators.py', 'oracle.py'], 'rounds': 1},
     'gate_log': [{'gate': 'preview', 'ok': True, 'detail': ''}, …], 'errors': []}

副作用：题包里任何 .py 的改动都会改变这道题所有分支的 content_id（它把题包全部 .py 的哈希算在内），
已有分支仍可运行，但重新验收会失败；所以只在处方确实需要新代码时才动题包。
上游是 round.py；下游是 registry.api 和 env_interface/evalagent/prescriptions.py。
"""
from __future__ import annotations

from pathlib import Path
import shutil
from typing import Any, Callable

from tools.records import read_json, write_json
from .dossier import tasks_root
from .prescriptions import PART_OF_LAYER, Prescription, check_single_layer

# 公开输入：对照臂与难臂必须逐字节相同的文件。
PUBLIC_INPUTS = ("instruction.md", "environment/")
# 隐藏判分：成对的两臂至少要在这些位置上不同。
HIDDEN_GRADING = ("tests/", "solution/")


def manifest_of(benchmark: str, branch_id: str) -> dict[str, Any]:
    """读一个分支的 branch_manifest.json；不存在时抛 FileNotFoundError。"""
    return read_json(tasks_root(benchmark) / "branches" / branch_id / "branch_manifest.json")


def hashes(manifest: dict[str, Any]) -> dict[str, Any]:
    """分支清单里记录的逐文件哈希 {题内相对路径: sha256}。"""
    return dict(((manifest.get("provenance") or {}).get("branch_sha256")) or {})


def unique_name(api, benchmark: str, task_id: str, name: str) -> str:
    """给分支起一个不撞名的后缀：已有 <题号>-<名字> 时依次试 <名字>-2、<名字>-3……"""
    taken = {b["branch_id"] for b in api.list_branches(benchmark, task_id)}
    if f"{task_id}-{name}" not in taken:
        return name
    number = 2
    while f"{task_id}-{name}-{number}" in taken:
        number += 1
    return f"{name}-{number}"


def ensure_base_branch(api, benchmark: str, task_id: str) -> str:
    """保证有一道"参数全默认"的分支可当对照臂：有且验收通过的就用它，否则物化一个并验收。

    例：返回 '<题号>-ev-base'。它的环境就是原题，所以原题与它的试次成绩等价。
    """
    wanted = f"{task_id}-ev-base"
    existing = next((b for b in api.list_branches(benchmark, task_id) if b["branch_id"] == wanted), None)
    if existing and existing.get("accepted"):
        return wanted
    record = api.materialize(benchmark, task_id, {}, name="ev-base", recipe={"evalagent": True, "role": "control"})
    report = api.acceptance(benchmark, record["branch_id"])
    if not report.get("passed"):
        raise RuntimeError(f"原题对照分支没通过验收：{[c['name'] for c in report.get('checks') or [] if not c.get('passed')]}")
    return record["branch_id"]


# ---- 草稿副本与正式题包 ----
def stage(benchmark: str, task_id: str, staging_root: Path) -> Path:
    """把题包复制成草稿副本 staging/<题号>/（已有则先删掉重建），返回草稿目录。"""
    dest = Path(staging_root) / task_id
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(tasks_root(benchmark) / "tasks" / task_id, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"))
    return dest


def changed_files(staging: Path, real: Path) -> list[str]:
    """草稿相对正式题包新增或改动的文件（相对路径，去掉 __pycache__）。"""
    out = []
    for path in sorted(staging.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        rel = path.relative_to(staging)
        target = real / rel
        if not target.is_file() or target.read_bytes() != path.read_bytes():
            out.append(rel.as_posix())
    return out


def apply_staging(staging: Path, real: Path, backup_dir: Path) -> list[str]:
    """先把正式题包整包备份到 backup_dir，再把草稿里改动的文件覆盖进去；返回改动的文件列表。"""
    changed = changed_files(staging, real)
    if not changed:
        return []
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    shutil.copytree(real, backup_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"))
    for rel in changed:
        target = real / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(staging / rel, target)
    return changed


def restore(backup_dir: Path, real: Path) -> None:
    """用备份恢复正式题包；没有备份时不做事。"""
    if not backup_dir.exists():
        return
    shutil.rmtree(real, ignore_errors=True)
    shutil.copytree(backup_dir, real)


# ---- 门禁 ----
def gate_novelty(api, benchmark: str, task_id: str, branch_id: str, parent_branch_id: str | None) -> list[str]:
    """新颖性与 mutator 执行记录两道检查，返回错误说明（空列表表示通过）。

    例：只在清单里给成对维度加了一个取值而没改场景文件，新分支的哈希与已有的难臂完全相同，
        返回 ['与已有分支 <题号>-<已有难臂> 的内容完全相同，这个取值没有带来新环境']。
    """
    errors: list[str] = []
    manifest = manifest_of(benchmark, branch_id)
    mine = hashes(manifest)
    changed = manifest.get("changed_params") or {}
    if not changed:
        return ["所有参数都是默认值，分支与原题相同"]
    for other in api.list_branches(benchmark, task_id):
        if other["branch_id"] == branch_id:
            continue
        try:
            if hashes(manifest_of(benchmark, other["branch_id"])) == mine:
                errors.append(f"与已有分支 {other['branch_id']} 的内容完全相同，这组参数没有带来新环境")
                break
        except (FileNotFoundError, OSError, ValueError):
            continue
    ran = {m.get("parameter") for m in manifest.get("mutations") or []}
    for name in changed:
        if name not in ran:
            errors.append(f"维度 {name} 取了非默认值 {changed[name]!r}，但没有 mutator 执行记录：mutator 没声明或没生效，内容不会因它改变")
    return errors


def gate_pairing(benchmark: str, hard_branch: str, control_branch: str) -> list[str]:
    """成对检查：对照臂与难臂的公开输入逐字节相同，隐藏判分至少有一处不同；返回错误说明。"""
    hard, control = hashes(manifest_of(benchmark, hard_branch)), hashes(manifest_of(benchmark, control_branch))
    errors = []
    for key in hard:
        if key.startswith(PUBLIC_INPUTS) and hard[key] != control.get(key):
            errors.append(f"公开输入不相同：{key}")
    if not any(hard.get(key) != control.get(key) for key in set(hard) | set(control) if key.startswith(HIDDEN_GRADING)):
        errors.append("两臂的 tests/ 与 solution/ 完全相同，没有隐藏判分上的差异")
    return errors


def _parent_params(api, benchmark: str, rx: Prescription) -> dict[str, Any]:
    """处方指定的父环境的参数：原题是空字典，父分支是那个分支的参数。"""
    if not rx.parent_branch_id:
        return {}
    return dict(next(b for b in api.list_branches(benchmark, rx.task_id) if b["branch_id"] == rx.parent_branch_id).get("params") or {})


def _same_environment(api, benchmark: str, task_id: str, left: dict[str, Any], right: dict[str, Any]) -> bool:
    """两组参数补齐默认值之后是否完全相同（也就是不是同一个环境）。

    例：对照组写 {'d': 'default'}，父环境是原题，补齐后都等于默认值，返回 True。
    """
    spec = api.spec(benchmark, task_id)
    try:
        return spec.normalize(dict(left)) == spec.normalize(dict(right))
    except ValueError:
        return False


def selection_for(api, benchmark: str, rx: Prescription) -> dict[str, Any]:
    """处方对应的完整参数：select/chain 用处方给的（chain 先铺上父分支的参数）；新取值/新维度用 authoring 里的维度与取值。"""
    parent = {}
    if rx.parent_branch_id:
        row = next(b for b in api.list_branches(benchmark, rx.task_id) if b["branch_id"] == rx.parent_branch_id)
        parent = dict(row.get("params") or {})
    if rx.kind in ("new_option", "new_dimension"):
        if not rx.authoring or not rx.authoring.dimension or not rx.authoring.value:
            raise ValueError("新取值/新维度的处方必须写 authoring.dimension 与 authoring.value")
        return {**parent, rx.authoring.dimension: rx.authoring.value}
    return {**parent, **rx.params}


def build(api, benchmark: str, rx: Prescription, work_dir: Path, staging_root: Path,
          builder: Callable[[Path, Prescription, str], dict[str, Any]] | None = None, *, repair_rounds: int = 2) -> dict[str, Any]:
    """按处方构建难臂（和对照臂），过全部门禁；返回值见模块说明。

    builder 只在处方是新取值/新维度时用到：(草稿目录, 处方, 上一轮的报错) -> Agent 的结果字典。
    work_dir 下落 backup/（题包备份）与 build.json（门禁日志）。
    """
    task_id = rx.task_id
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    real = tasks_root(benchmark) / "tasks" / task_id
    backup_dir = work_dir / "backup"
    result: dict[str, Any] = {"ok": False, "branch_id": None, "control_branch_id": None, "selection": {}, "layer": rx.layer,
                              "authoring": {"changed_files": [], "rounds": 0}, "gate_log": [], "errors": []}
    created: list[str] = []
    touched_package = False

    def log(gate: str, ok: bool, detail: str = "") -> None:
        result["gate_log"].append({"gate": gate, "ok": ok, "detail": detail[:1200]})

    def cleanup() -> None:
        nonlocal touched_package
        for branch_id in created:
            try:
                api.delete(benchmark, branch_id)
            except Exception:
                pass
        created.clear()
        if touched_package:
            restore(backup_dir, real)
            touched_package = False

    feedback = ""
    for attempt in range(1 + max(0, repair_rounds)):
        try:
            # 1. 新取值/新维度：让构建 Agent 在草稿里实现，再落到正式题包。
            if rx.kind in ("new_option", "new_dimension"):
                if builder is None:
                    raise ValueError("处方需要写新代码，但没有提供建构阶段的 Agent")
                staging = stage(benchmark, task_id, staging_root)
                outcome = builder(staging, rx, feedback)
                result["authoring"]["rounds"] = attempt + 1
                data = read_json(staging / "manifest.json")
                dim = next((d for d in data.get("parameters") or [] if d.get("name") == rx.authoring.dimension), None)
                values = [o.get("value") for o in (dim or {}).get("options") or []]
                if rx.authoring.value not in values:
                    raise ValueError(f"草稿的 manifest.json 里，维度 {rx.authoring.dimension} 的 options 中没有取值 {rx.authoring.value!r}（现有：{values}）")
                changed = apply_staging(staging, real, backup_dir)
                result["authoring"]["changed_files"] = changed
                if not changed:
                    raise ValueError("草稿与正式题包没有任何差别：构建 Agent 没有改文件")
                touched_package = True
                log("authoring", True, "改动：" + "、".join(changed))
            selection = selection_for(api, benchmark, rx)
            result["selection"] = selection

            # 2. 单层。
            composed = api.compose(benchmark, task_id, selection, **({"parent_branch_id": rx.parent_branch_id} if rx.parent_branch_id else {}))
            parent_params = _parent_params(api, benchmark, rx)
            layers = sorted({info["layer"] for info in (composed.get("changes") or {}).values()})
            errors = check_single_layer(composed)
            if layers and layers != [rx.layer]:
                errors.append(f"处方声明的部分是{PART_OF_LAYER[rx.layer]}，实际改动的是{','.join(PART_OF_LAYER[l] for l in layers)}")
            log("single_layer", not errors, "；".join(errors))
            if errors:
                raise ValueError("；".join(errors))
            needs_control = ((composed.get("comparability") or {}).get("grading_compatibility") == "C")
            control_params = dict(rx.control.params) if rx.control and rx.control.params else None
            control_is_parent = control_params is not None and _same_environment(api, benchmark, task_id, control_params, parent_params)
            if needs_control and control_params is None:
                raise ValueError("这组改动让判分不可比（C 级），必须给对照臂：control.params 写原题的默认参数，或写公开输入相同、只有隐藏判分不同的参数")
            # 对照臂分两种。对照参数就是父环境（原题或父分支）时，对照就是父环境本身，不另建分支、也不做成对检查；
            # 只有对照参数是另一个环境时才另建分支，并要求它的公开输入与难臂逐字节相同（成对对照）。
            # 判分可比的改动（A、B 级）对照同样是父环境，处方里写了别的 control.params 也不用。
            use_control = bool(needs_control and control_params is not None and not control_is_parent)
            result["control_is_parent"] = bool(needs_control and control_is_parent) or not needs_control

            # 3. 预演：几秒内暴露 mutator 异常和起始状态错误。
            api.preview(benchmark, task_id, selection)
            log("preview", True)

            # 4. 物化难臂。
            name = unique_name(api, benchmark, task_id, f"ev-{rx.name[:40]}")
            record = api.materialize(benchmark, task_id, selection, name=name,
                                     **({"parent_branch_id": rx.parent_branch_id} if rx.parent_branch_id else {}),
                                     recipe={"evalagent": True, "kind": rx.kind, "mechanism": rx.mechanism, "targets_gap": rx.targets_gap,
                                             "expected": rx.expected.model_dump(), "rationale": rx.rationale[:2000]})
            hard_id = record["branch_id"]
            created.append(hard_id)

            # 5. 新颖性与 mutator 执行记录。
            errors = gate_novelty(api, benchmark, task_id, hard_id, rx.parent_branch_id)
            log("novelty", not errors, "；".join(errors))
            if errors:
                raise ValueError("；".join(errors))

            # 6. 对照臂与成对检查（只在判分不可比时）。
            control_id = None
            if use_control:
                cname = unique_name(api, benchmark, task_id, f"ev-{rx.name[:32]}-control")
                crecord = api.materialize(benchmark, task_id, rx.control.params, name=cname,
                                          recipe={"evalagent": True, "role": "control", "for": name})
                control_id = crecord["branch_id"]
                created.append(control_id)
                errors = gate_pairing(benchmark, hard_id, control_id)
                log("pairing", not errors, "；".join(errors))
                if errors:
                    raise ValueError("；".join(errors))
                creport = api.acceptance(benchmark, control_id)
                bad = [c["name"] for c in creport.get("checks") or [] if not c.get("passed")]
                log("control_acceptance", creport.get("passed", False), "未通过：" + "、".join(bad))
                if not creport.get("passed"):
                    raise ValueError(f"对照分支验收未通过：{bad}")

            # 7. 验收。
            report = api.acceptance(benchmark, hard_id)
            bad = [c["name"] for c in report.get("checks") or [] if not c.get("passed")]
            log("acceptance", report.get("passed", False), "未通过：" + "、".join(bad))
            if not report.get("passed"):
                details = {c["name"]: c.get("detail", "") for c in report.get("checks") or [] if not c.get("passed")}
                raise ValueError("验收未通过：" + json_detail(details))

            result.update(ok=True, branch_id=hard_id, control_branch_id=control_id)
            created.clear()
            break
        except (ValueError, RuntimeError, OSError, KeyError) as exc:
            message = str(exc)
            result["errors"].append(f"第 {attempt + 1} 轮：{message}")
            log("round", False, message)
            cleanup()
            if rx.kind not in ("new_option", "new_dimension") or attempt >= repair_rounds:
                break
            feedback = message
    write_json(work_dir / "build.json", result)
    return result


def json_detail(details: dict[str, str]) -> str:
    """把验收失败项写成一行：检查项名称加说明（各截 300 字符）。"""
    return "；".join(f"{name}: {str(detail)[:300]}" for name, detail in details.items())
