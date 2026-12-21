"""环境编辑的工作台后端：题包、分支、参数组合与预览。

处在依赖方向的中间：上游是 main.py（挂载 router）和 assistant/agent.py（复用 require_package）；下游是 platform.project（统一环境接口的入口）与 platform.errors，
  题面解读交给同包的 explanation。
每个路由只做三件事——校验请求体、确认任务包存在、转调 project.api——不在 Studio 里实现任何评测逻辑，也不出现评测的名字。

题包清单（GET /api/packages）的一行来自 api.list_tasks()，再补上所属评测的展示名：

    {"benchmark": "<评测标识>", "task_id": "cancel-async-tasks", "title": "异步任务取消",
     "description": "实现异步任务的并发上限、取消传播和清理等待。",
     "layers": ["feedback", "initial_state", "interaction"], "parameter_count": 9,
     "benchmark_label": "<评测展示名>"}

Selection 是所有 POST 请求的请求体。
四个 POST 里只有 /api/branches 会写磁盘（生成分支目录）；/api/compose、/api/preview、/api/preview/explanation 都只读，其中最后一个会调用模型。
"""
from typing import Self

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, JsonValue, model_validator

from env_interface import InterfaceError
from tools.records import identifier

from ..platform import project
from ..platform.errors import NotFound
from . import explanation

router = APIRouter()


class Selection(BaseModel):
    """所有 POST 请求的请求体：在哪个题包上、用哪些参数、相对哪个父分支。

    params 是"用户改过的参数"到取值的映射，例如 {"mode": "generated"}；没写的参数取默认值。
    parent_branch_id 给出时，参数和差异都相对那个分支计算。
    extra="forbid"：多传一个字段就 422；allow_inf_nan=False：NaN、Infinity 不能作为参数值。
    """
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    benchmark: str
    task_id: str
    params: dict[str, JsonValue]
    parent_branch_id: str | None = None
    name: str | None = None

    @model_validator(mode="after")
    def check_identifiers(self) -> Self:
        """提前校验两个标识，让错误停在请求体这一层，而不是等到拼路径时才出现。

        parent_branch_id 必须是合法标识；name 也必须是，因为带名字保存的分支，目录名就是 "<task_id>-<name>"。
        不合法时抛 ValueError，经 main.py 变成 400。
        """
        if self.parent_branch_id is not None:
            identifier(self.parent_branch_id)
        if self.name is not None:
            identifier(f"{self.task_id}-{identifier(self.name)}")
        return self


def require_package(benchmark: str, task_id: str) -> None:
    """确认评测已注册并且任务包存在，否则抛 NotFound（404）。

    路径里的 benchmark、task_id 直接来自浏览器，之后的接口调用并不都会检查它们，所以先在这里统一把关：未注册的评测回"未注册的评测"，没有的题包回"未注册的任务包"。
    assistant/agent.py 的 Draft 构造时也调用它。
    """
    try:
        tasks = project.api.list_tasks(benchmark)
    except InterfaceError as exc:
        raise NotFound("未注册的评测") from exc
    if not any(t["benchmark"] == benchmark and t["task_id"] == task_id for t in tasks):
        raise NotFound("未注册的任务包")


@router.get("/api/packages")
def packages():
    """题包清单：所有已注册评测的全部题包，每行补上 benchmark_label（评测的展示名）。"""
    labels = {b["benchmark"]: b["label"] for b in project.api.list_benchmarks()}
    return [{**row, "benchmark_label": labels[row["benchmark"]]} for row in project.api.list_tasks()]


@router.get("/api/packages/{benchmark}/{task_id}")
def manifest(benchmark: str, task_id: str):
    """一道题的完整清单（manifest.json 的内容），供编辑器渲染参数面板。"""
    require_package(benchmark, task_id)
    # 不经 TaskSpec 序列化，保留 step、generated_only 等评测扩展。
    data = project.api.describe(benchmark, task_id)
    # 清单里可能没写 defaults、presets，选项也可能没有 label：补成空结构，缺 label 的选项直接显示它的取值。
    defaults = data.setdefault("defaults", {})
    data.setdefault("presets", [])
    for parameter in data.setdefault("parameters", []):
        if "default" in parameter:
            defaults.setdefault(parameter["name"], parameter["default"])
        for option in parameter.get("options", []):
            if not option.get("label"):
                option["label"] = str(option["value"])
    return data


@router.get("/api/branches/{benchmark}/{task_id}")
def branches(benchmark: str, task_id: str):
    """这道题的全部分支记录：branch_id、task_id、params、changes、accepted、created_at 等。"""
    require_package(benchmark, task_id)
    return project.api.list_branches(benchmark, task_id)


@router.get("/api/traces/{benchmark}/{task_id}")
def list_traces(benchmark: str, task_id: str):
    """这道题的历史试次索引，每条含 id、date、branch、trial、reward；轨迹文件的路径不返回。

    记录由 env_interface.core.traces 按评测声明的输出布局扫出；评测不提供轨迹时是空列表。
    """
    require_package(benchmark, task_id)
    return project.api.trials(benchmark, task_id)


@router.get("/api/traces/{benchmark}/{task_id}/{trace_id}")
def trace_summary(benchmark: str, task_id: str, trace_id: str):
    """被选中试次的工具调用统计：call_count、tools、last_tools。

    trace_id 对不上（轨迹已被改写或删除）或轨迹不完整时，traces 抛 ValueError，经 main.py 变成 400，消息直接给用户。
    """
    require_package(benchmark, task_id)
    return project.api.trial_summary(benchmark, task_id, trace_id)


@router.post("/api/compose")
def compose(body: Selection):
    """校验一组参数并推导差异与可比性，不写磁盘；返回 params、layers、changes、comparability。

    例：对 cancel-async-tasks 提交
    {"benchmark": "<评测>", "task_id": "cancel-async-tasks", "params": {"mode": "generated"}}，返回的 changes 是
    {"mode": {"before": "original", "after": "generated", "layer": "initial_state"}}，comparability 是
    {"comparable_to_parent": true, "breaking_dims": [], "grading_compatibility": "A"}。
    参数不合法时接口抛 ValueError（400）。
    """
    require_package(body.benchmark, body.task_id)
    return project.api.compose(body.benchmark, body.task_id, body.params, parent_branch_id=body.parent_branch_id)


@router.post("/api/preview")
def preview(body: Selection):
    """预览：在参数组合的结果上追加最终题面 instruction，不写磁盘。"""
    require_package(body.benchmark, body.task_id)
    view = project.api.preview(body.benchmark, body.task_id, body.params)
    # 接口的 preview() 总是相对原题默认值计算差异。
    # 有父分支时用 compose() 的结果覆盖 params、layers、changes、comparability（它相对父分支计算），只保留 preview() 给出的题面，
      # 让预览里的差异与 /api/compose 一致。
    if body.parent_branch_id:
        view.update(project.api.compose(body.benchmark, body.task_id, body.params, parent_branch_id=body.parent_branch_id))
    return view


@router.post("/api/preview/explanation")
def explain_preview(body: Selection) -> explanation.Explanation:
    """题面解读：对 preview() 的结果调用 explanation.explain()，返回 {"explanation": "中文 Markdown 正文"}。"""
    return explanation.explain(body, preview(body))


@router.post("/api/branches")
def create_branch(body: Selection):
    """保存分支：生成分支目录和 branch.json，返回分支记录。

    带 name 时分支编号是 "<task_id>-<name>"，已存在时接口抛 FileExistsError（经 main.py 变成 409）；
    不带 name 时编号由接口按时间生成，形如 <task_id>-<时间戳>-<随机后缀>。
    """
    require_package(body.benchmark, body.task_id)
    return project.api.materialize(
        body.benchmark, body.task_id, body.params, name=body.name, parent_branch_id=body.parent_branch_id
    )
