"""统一环境接口器命令行入口（python3 -B -m env_interface <子命令>）。

把命令行参数翻译成对 registry.api（以及 propose.propose）的调用，本身没有业务逻辑。
成功的调用把结果的 JSON 写到 stdout 并返回 0；出错的调用把 {"error": "<消息>"} 写到 stderr 并返回 2。
这段说明同时是 `--help` 的描述文字（argparse 会把它排成一段），所以子命令一览、参数形式和出错约定的细节写在紧随其后的注释里。
"""
# 子命令一览（括号里是位置参数；评测名总是第一个，题目 ID、分支 ID 或运行 ID 是第二个）：
  # benchmarks                                列出已注册评测及能力
  # list [--benchmark 评测]                    列出任务包；不带 --benchmark 时列出全部评测的
  # describe (评测, 题目 ID)                   查询题目 TaskSpec 清单
  # preview (评测, 题目 ID)                    预览单组参数或预设效果
  # compose (评测, [题目 ID])                  校验单组参数，或按 --plan 批量校验（不写磁盘）
  # create (评测, [题目 ID])                   创建分支：单条，或按 --plan 批量；--as 给分支名后缀
  # branches (评测, [--task 题目 ID])          列出已生成的分支
  # update (评测, 分支 ID)                     从原题干净重建并替换已有分支；--replace 整体替换
  # delete / acceptance (评测, 分支 ID)        删除分支 / 验收分支
  # run (评测, 分支 ID, [--config '{}'])       提交运行；--config '{"dry_run": true}' 只演不跑
  # status (评测, 运行 ID)                     查询运行状态
  # propose (评测, jobs_dir, [--goal --model --out --apply])   评测全通过后让 opencode 生成下一轮方案
  # check (评测, 题目 ID) / serve (评测, [--host --port])      评测自己的能力，适配器声明了才能用
#
# 参数选择（preview / compose / create / update 共用）：--preset <预设 id>、--params '{...}'（JSON 对象）、--set key=value（可重复）。
# --set 在 --params 之后生效，同名维度以 --set 为准。
# 能批量操作的 compose 和 create 另有 --plan <文件>（方案列表，JSON 或 YAML；'-' 表示标准输入）。
#
# 出错约定的两个例外：serve 直接返回评测自己服务进程的退出码；命令行参数本身的错误（未知子命令、缺位置参数）由 argparse 处理，它把用法写到 stderr，退出码同样是 2，但不是 JSON。
# 例：python3 -B -m env_interface compose skillsbench-v1.1 econ-detrending-correlation --set input_revision=once 退出码是 2，
  # stderr 是 {"error": "组合冲突：input_revision='once' 要求 feedback 满足 'disturb*'，当前为 'off'"}。
from __future__ import annotations

import argparse
import json
import sys

from .editor import load_variants, validate_plan
from .propose import propose
from .protocol import InterfaceError
from .registry import api


def _parse_selection(params_json: str, sets: list[str]) -> dict:
    """合并 `--params '{...}'` 与多个 `--set key=value` 为参数字典（后者覆盖前者）。

    --params 必须是 JSON 对象，解析失败抛 ValueError（命令行转成退出码 2）。
    --set 的值先按 JSON 解析，不是合法 JSON 就当字符串：--set agent_timeout_sec=3600 得到整数 3600，
      --set environment_note=misleading 得到字符串 'misleading'。
    没有 "=" 的 --set 抛 InterfaceError。
    例：--params '{"skill": "bundled"}' --set skill=removed --set feedback=disturb-final-3
        得到 {'skill': 'removed', 'feedback': 'disturb-final-3'}。
    """
    params = json.loads(params_json) if params_json else {}
    for item in sets:
        if "=" not in item:
            raise InterfaceError(f"--set 参数格式应为 key=value，收到: {item}")
        key, raw = item.split("=", 1)
        try:
            params[key] = json.loads(raw)
        except ValueError:
            params[key] = raw
    return params


def _add_param_args(p: argparse.ArgumentParser, *, with_plan: bool = False) -> None:
    """为子命令注册通用的参数选择选项（--preset / --params / --set 及可选 --plan）。

    with_plan 用于可以按方案列表批量操作的 compose 和 create。
    """
    p.add_argument("--preset", help="预设 ID")
    if with_plan:
        p.add_argument("--plan", help="方案列表 YAML/JSON 路径，传 '-' 从 stdin 读取")
    p.add_argument("--params", default="{}")
    p.add_argument("--set", action="append", default=[])


def main() -> int:
    """解析子命令并调用全局 api / propose，成功向 stdout 输出 JSON，失败向 stderr 输出错误并返回 2。

    返回值就是进程的退出码（文件末尾 SystemExit(main())）。
    转成 JSON 错误的异常有四类：InterfaceError（适配器的预期内拒绝）、OSError（文件不存在等）、ValueError（参数不合法、JSON 解析失败；Pydantic 的 ValidationError 也是它的子类）、KeyError。
    其他异常不捕获，按 Python 的默认方式带 traceback 退出。
    命令行参数本身的错误（未知子命令、缺位置参数）由 argparse 处理：把用法写到 stderr，退出码同样是 2，但不是 JSON。
    check 和 serve 不是每个评测都有：先查 adapter.capabilities，没有就报"<评测> 不支持 <子命令>"。
    """
    parser = argparse.ArgumentParser(prog="python3 -m env_interface", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("benchmarks", help="列出已注册评测及能力")

    p_list = sub.add_parser("list", help="列出任务包")
    p_list.add_argument("--benchmark", help="按评测过滤")

    for cmd, help_text, arg2 in (
        ("describe", "查询题目 TaskSpec 清单", "task_id"),
        ("acceptance", "验收已生成的分支", "branch_id"),
        ("delete", "安全删除指定分支目录", "branch_id"),
        ("status", "查询运行状态", "run_id"),
    ):
        p = sub.add_parser(cmd, help=help_text)
        p.add_argument("benchmark")
        p.add_argument(arg2)

    p_prev = sub.add_parser("preview", help="预览单组参数或预设效果")
    p_prev.add_argument("benchmark")
    p_prev.add_argument("task_id")
    _add_param_args(p_prev)

    p_comp = sub.add_parser("compose", help="校验单组参数或 --plan 批量方案列表")
    p_comp.add_argument("benchmark")
    p_comp.add_argument("task_id", nargs="?")
    _add_param_args(p_comp, with_plan=True)
    p_comp.add_argument("--parent-branch-id")

    p_create = sub.add_parser("create", help="创建任务分支（单条或按 --plan 批量创建）")
    p_create.add_argument("benchmark")
    p_create.add_argument("task_id", nargs="?")
    _add_param_args(p_create, with_plan=True)
    p_create.add_argument("--as", dest="name")
    p_create.add_argument("--experiment", default="{}")
    p_create.add_argument("--parent-branch-id")

    p_br = sub.add_parser("branches", help="列出已生成的任务分支")
    p_br.add_argument("benchmark")
    p_br.add_argument("--task", dest="task_id", help="按原题 ID 过滤")

    p_upd = sub.add_parser("update", help="从原题干净重建并替换已有分支")
    p_upd.add_argument("benchmark")
    p_upd.add_argument("branch_id")
    _add_param_args(p_upd)
    p_upd.add_argument("--replace", action="store_true", help="从原题 defaults 起步整体替换")
    p_upd.add_argument("--experiment")

    p_run = sub.add_parser("run", help="提交分支评测运行")
    p_run.add_argument("benchmark")
    p_run.add_argument("branch_id")
    p_run.add_argument("--config", default="{}")

    p_prop = sub.add_parser("propose", help="扫描 jobs_dir 全通过题目，唤醒 opencode run 生成下一轮方案")
    p_prop.add_argument("benchmark")
    p_prop.add_argument("jobs_dir")
    p_prop.add_argument("--goal", default="")
    p_prop.add_argument("--model")
    p_prop.add_argument("--out")
    p_prop.add_argument("--apply", action="store_true")

    p_check = sub.add_parser("check", help="检查任务运行环境")
    p_check.add_argument("benchmark")
    p_check.add_argument("task_id")

    p_serve = sub.add_parser("serve", help="启动任务包网页")
    p_serve.add_argument("benchmark")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=9012)

    args = parser.parse_args()
    try:
        cmd = args.command
        if cmd == "benchmarks":
            out = api.list_benchmarks()
        elif cmd == "list":
            out = api.list_tasks(args.benchmark)
        elif cmd == "describe":
            out = api.describe(args.benchmark, args.task_id)
        elif cmd == "preview":
            out = api.preview(args.benchmark, args.task_id, _parse_selection(args.params, args.set), preset=args.preset)
        elif cmd == "compose":
            out = api.compose(args.benchmark, args.task_id, _parse_selection(args.params, args.set), preset=args.preset, plan_path=args.plan, parent_branch_id=args.parent_branch_id)
        elif cmd == "create":
            exp = json.loads(args.experiment)
            if args.plan:
                # 批量创建：先把整份方案校验一遍（有一条不合法，整份都不建），再逐条物化。
                # 批量模式下分支名固定用方案里的 variant（给了 --as 时是 "<--as>-<variant>"）；
                # recipe 记下方案来自哪个文件，之后翻分支记录时能追溯。
                checked = validate_plan(lambda tid: api.spec(args.benchmark, tid), load_variants(args.plan), task_id=args.task_id)
                out = [
                    api.materialize(
                        args.benchmark, v["task_id"], selection=v["params"],
                        name=f"{args.name}-{v['variant']}" if args.name else v["variant"],
                        experiment=exp, parent_branch_id=args.parent_branch_id,
                        recipe={"variant": v["variant"], "reason": v.get("reason", ""), "source": args.plan},
                    )
                    for v in checked
                ]
            else:
                if not args.task_id:
                    raise InterfaceError("未使用 --plan 时必须指定 task_id")
                out = api.materialize(args.benchmark, args.task_id, selection=_parse_selection(args.params, args.set), name=args.name, experiment=exp, parent_branch_id=args.parent_branch_id, preset=args.preset)
        elif cmd == "branches":
            out = api.list_branches(args.benchmark, args.task_id)
        elif cmd == "update":
            out = api.update(args.benchmark, args.branch_id, _parse_selection(args.params, args.set), preset=args.preset, replace=args.replace, experiment=json.loads(args.experiment) if args.experiment else None)
        elif cmd == "delete":
            out = api.delete(args.benchmark, args.branch_id)
        elif cmd == "acceptance":
            out = api.acceptance(args.benchmark, args.branch_id)
        elif cmd == "run":
            out = api.run(args.benchmark, args.branch_id, json.loads(args.config))
        elif cmd == "status":
            out = api.status(args.benchmark, args.run_id)
        elif cmd == "propose":
            out = propose(args.benchmark, args.jobs_dir, goal=args.goal, model=args.model, out_path=args.out, apply=args.apply)
        elif cmd in ("check", "serve"):
            adapter = api.adapter(args.benchmark)
            if cmd not in adapter.capabilities:
                raise InterfaceError(f"{args.benchmark} 不支持 {cmd}")
            if cmd == "serve":
                return adapter.serve(args.host, args.port)
            out = adapter.check(args.task_id)
        else:
            raise InterfaceError(f"未知命令: {cmd}")
    except (InterfaceError, OSError, ValueError, KeyError) as exc:
        # 错误消息原样放进 JSON：适配器的消息是写给用户看的，例如"组合冲突：…"、"分支不存在：…"。
        print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
