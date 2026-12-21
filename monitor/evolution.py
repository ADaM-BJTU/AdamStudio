"""协同进化全自动观测聚合引擎：只读扫描题包分支与评测输出，产出漏斗、噪声剥离、环境层归因与六维指标快照。

本模块不启动、不修改任何评测，也不在源码里写死任何评测名、执行框架名或模型名：
- 评测清单、题目规格与四层声明读自 env_interface.registry.api 和 env_interface.spec.layers.LAYERS；
- 同模型不同通道的前缀归一与美元计价读自 configs/pricing.yaml（经 tools.metrics.PricingTable）；
- 磁盘上的分支与试次目录按统一布局扫描，缓存写在 cache/monitor/observatory-v1.json（Git 忽略）。

磁盘上的两类核心输入（以某评测为例）：

    benchmarks/<评测>/
    ├── task-packages/
    │   ├── tasks/<题号>/manifest.json               题目参数维度、所属层与 A/B/C 评分兼容等级
    │   └── branches/<分支号>/
    │       ├── branch.json                          实际改动层（changes）、参数与渲染后的题面（instruction）
    │       └── acceptance.json                      正例（oracle）与反例（start_state_not_passed）双测验收记录
    └── output/
        ├── batches/<批次>/plan.json + case-*.json   评测中心提交的批次记录
        └── <实验目录>/**/native/<时间>/<试次>__<后缀>/
            ├── result.json                          得分、异常与 agent_result 用量
            ├── agent/trajectory.json                步骤、工具调用与 final_metrics
            └── verifier/
                ├── results.xml 或 test_output.txt   逐项检查通过情况
                └── evidence/eval-report.json        Web 真实页面回放的分层取证与 rule/llm/vlm 评审明细

六个核心观测口径：
- 噪声先行剥离：6 类环境与取证噪声（50k 截断、Playwright 启动、视觉取证、时间显示口径、动态 DOM 竞态、Python 运行时约束）
  连同执行异常单独归桶，不计入有效掉分；
- 有效掉分与复核：零异常、零硬噪声且均分低于同模型族 Clean Base 才算有效掉分，区分单次候选（k=1）与复核确认（k>=min_k）；
- 正反例双测门禁：同时核对正例（参考解通过）与反例（未修复初始态或边界反例不通过）；
- Web 分层独立记分：时间/状态属性、动态数据矩阵、点击交互输出、视觉响应式四层独立统计，不互相补位，并单列 LLM Judge 波动；
- 单分支单层归因：按 branch.json 实际改动的环境层归类，跨层混改直接标违规；多模型交叉验证自动划分普适困难与模型特定弱点；
- 六维核心指标：均分（Mean@k）、配对降幅（Δ）、得分保留率（Retention）、稳定性（Pass^k 对比 Pass@k）、Token/成本、工具调用数。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
import xml.etree.ElementTree as ET
from typing import Any

from env_interface.registry import api
from env_interface.spec.layers import LAYERS
from monitor.trace import file_tail, problem, stamp, trial_result
from tools.metrics import PRICING_PATH, PricingTable, read_trial as read_trial_metrics

# 项目根目录与增量解析缓存位置；缓存只加速历史试次重扫，删掉后随时可从 output/ 重建。
REPO_ROOT = Path(__file__).resolve().parents[1]
CACHE_PATH = REPO_ROOT / "cache" / "monitor" / "observatory-trials-v1.json"

# 环境层的中文展示名映射，顺序跟随 env_interface.spec.layers.LAYERS。
LAYER_LABELS: dict[str, str] = {
    "initial_state": "初始状态",
    "interaction": "交互方式",
    "feedback": "反馈判分",
    "agent": "智能体约束",
}

# 六类环境/判分噪声与基础运行故障的中文展示名，供漏斗面板与异常收件箱直接展示。
NOISE_LABELS: dict[str, str] = {
    "truncation_50k": "50k 输出截断",
    "playwright_boot": "Playwright 启动异常",
    "visual_evidence": "视觉取证缺失/空白",
    "dynamic_dom_race": "动态 DOM 漏读/未水合",
    "time_display_skew": "相对时间/跨日 UTC 口径疑似漂移",
    "python_runtime_constraint": "Python 运行时/依赖约束误报",
    "timeout": "执行超时",
    "rate_limit": "接口限流 (429)",
    "registry_eof": "镜像拉取中断",
    "image_short_read": "镜像层损坏",
    "connection_reset": "网络连接重置",
    "proxy_error": "代理连接错误",
    "pytest_missing": "测试解释器缺失 pytest",
    "execution_exception": "未分类运行/判分异常",
}

# Web 分层取证的四列固定顺序与中文名：各层独立算分，禁止高分项给零分项补位。
WEB_LAYER_LABELS: dict[str, str] = {
    "time_and_state": "时间与状态属性",
    "dynamic_matrix": "动态数据矩阵",
    "interaction_output": "点击交互输出",
    "visual_responsive": "视觉与响应式",
}


def _norm_text_hash(text: str) -> str:
    """将题面空白归一化后计算 SHA-256 指纹，用于把暂存槽位还原回对应的分支或原题基线。

    例：_norm_text_hash('Fix  path\\nnormalization') == _norm_text_hash('Fix path normalization')。
    """
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


def _safe_json(path: Path) -> Any:
    """安全读取普通 JSON 文件；路径不存在、是符号链接或写入未完成导致解析失败时返回 None。

    例：正在运行中的试次写了一半的 result.json 返回 None，调用方跳过它而不中断整轮扫描。
    """
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None


def normalize_model(raw_model: str | None, pricing: PricingTable) -> tuple[str, str]:
    """用单价表前缀将同模型不同通道名归一为标准模型族名称，返回 (归一模型族, 去渠道前缀的原始名)。

    先剥离 'provider/' 前缀和 '#variant' 推理档位后缀，再用 configs/pricing.yaml 的精确表与最长前缀表匹配。
    例：
    - normalize_model('deepseek-official/glm-5.3-flash-workbuddy', pricing) -> ('glm-5.3-flash', 'glm-5.3-flash-workbuddy')
    - normalize_model('glm-5.3-flash-ark1', pricing) -> ('glm-5.3-flash', 'glm-5.3-flash-ark1')
    - normalize_model('gpt-6.2-sol-high', pricing) -> ('gpt-6.2-sol', 'gpt-6.2-sol-high')
    """
    if not raw_model or not isinstance(raw_model, str):
        return ("unknown", "unknown")
    cleaned = raw_model.strip().split("#", 1)[0]
    if "/" in cleaned:
        cleaned = cleaned.rsplit("/", 1)[-1]
    matched, _ = pricing.match(cleaned)
    return (matched or cleaned, cleaned)


def parse_acceptance(acc_doc: dict[str, Any] | None) -> dict[str, Any]:
    """解析分支的 acceptance.json，拆出正例（Oracle）、反例（未修复起始态/边界反例）与隔离确定性三类检查结果。

    例：包含 host_start_state_not_passed=True 与 host_oracle_report_valid=True 且 passed=True 的报告，
      返回 {'status': 'dual_passed', 'passed': True, 'positive_ok': True, 'negative_ok': True, 'isolation_ok': True, ...}。
    """
    if not isinstance(acc_doc, dict):
        return {
            "status": "unverified",
            "passed": None,
            "method": None,
            "checked_at": None,
            "positive_ok": None,
            "negative_ok": None,
            "isolation_ok": None,
            "checks": [],
        }
    passed = bool(acc_doc.get("passed"))
    checks = [c for c in (acc_doc.get("checks") or []) if isinstance(c, dict)]
    pos_hits, neg_hits, iso_hits = [], [], []
    formatted_checks = []
    for item in checks:
        name = str(item.get("name") or "")
        low = name.lower()
        ok = bool(item.get("passed"))
        skipped = bool(item.get("skipped"))
        kind = "other"
        if any(k in low for k in ("start_state_not_passed", "negative", "mutant", "fail_before", "reject", "counterexample")):
            kind = "negative"
            if not skipped:
                neg_hits.append(ok)
        elif any(k in low for k in ("oracle", "reference", "gold", "solve", "positive")):
            kind = "positive"
            if not skipped:
                pos_hits.append(ok)
        elif any(k in low for k in ("determinism", "sha256", "isolation", "leak", "manifest_start")):
            kind = "isolation"
            if not skipped:
                iso_hits.append(ok)
                # manifest_start_and_isolation 里含 start_ok=True 时同时覆盖了起始未通过反例核对。
                detail_low = str(item.get("detail") or "").lower()
                if "start_ok=true" in detail_low:
                    neg_hits.append(True)
        formatted_checks.append({
            "name": name,
            "kind": kind,
            "passed": ok,
            "skipped": skipped,
            "detail": str(item.get("detail") or "")[:240],
        })

    pos_ok = all(pos_hits) if pos_hits else None
    neg_ok = all(neg_hits) if neg_hits else None
    iso_ok = all(iso_hits) if iso_hits else None
    if not passed:
        status = "failed"
    elif pos_ok and neg_ok:
        status = "dual_passed"
    else:
        status = "single_passed"
    return {
        "status": status,
        "passed": passed,
        "method": acc_doc.get("method"),
        "checked_at": acc_doc.get("checked_at"),
        "positive_ok": pos_ok,
        "negative_ok": neg_ok,
        "isolation_ok": iso_ok,
        "checks": formatted_checks,
    }


def classify_branch_layer(branch_doc: dict[str, Any], spec_dims: dict[str, str], spec_defaults: dict[str, Any]) -> dict[str, Any]:
    """根据分支实际修改的参数维度推导所属环境层（看"改了什么"而非"考什么"），并校验单分支单层原则。

    优先读取 branch_doc['changes']；早期未写 changes.layer 的记录回退用 params 与 spec_defaults 对比并查 spec_dims。
    例：
    - 只改了 interaction 层维度的分支 -> {'layer': 'interaction', 'changed_layers': ['interaction'], 'single_layer_valid': True, ...}
    - 同时改了 initial_state 与 feedback 两层的分支 -> {'layer': 'multi_layer', 'changed_layers': ['feedback', 'initial_state'], 'single_layer_valid': False, ...}
    """
    changes = branch_doc.get("changes")
    changed_dims: list[dict[str, Any]] = []
    if isinstance(changes, dict) and changes:
        for dim_name, info in changes.items():
            if not isinstance(info, dict):
                continue
            layer = info.get("layer") or spec_dims.get(dim_name) or "initial_state"
            changed_dims.append({
                "name": dim_name,
                "layer": layer,
                "before": info.get("before"),
                "after": info.get("after"),
            })
    else:
        params = branch_doc.get("params") or {}
        for dim_name, val in params.items():
            default_val = spec_defaults.get(dim_name)
            if default_val is not None and val != default_val:
                changed_dims.append({
                    "name": dim_name,
                    "layer": spec_dims.get(dim_name) or "initial_state",
                    "before": default_val,
                    "after": val,
                })

    layers = sorted({d["layer"] for d in changed_dims if d.get("layer")})
    if not layers:
        return {"layer": "base", "changed_layers": [], "changed_dims": [], "single_layer_valid": True}
    if len(layers) == 1:
        return {"layer": layers[0], "changed_layers": layers, "changed_dims": changed_dims, "single_layer_valid": True}
    return {"layer": "multi_layer", "changed_layers": layers, "changed_dims": changed_dims, "single_layer_valid": False}


def _parse_junit_xml(xml_path: Path) -> dict[str, bool]:
    """解析 JUnit results.xml 中的检查项通过情况，去掉 '000_' 序号前缀以对齐跨分支同名检查。

    例：testcase name='test_atomic_check[001_has_2_sheets]' 且无 failure 子节点 -> {'has_2_sheets': True}。
    """
    if not xml_path.is_file() or xml_path.is_symlink():
        return {}
    try:
        root = ET.fromstring(xml_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ET.ParseError):
        return {}
    checks: dict[str, bool] = {}
    for case in root.iter("testcase"):
        raw_name = case.attrib.get("name") or ""
        if "[" in raw_name and raw_name.endswith("]"):
            raw_name = raw_name.split("[", 1)[1][:-1]
        clean_name = re.sub(r"^\d+_", "", raw_name)
        if not clean_name:
            continue
        failed = any(child.tag in ("failure", "error") for child in case)
        checks[clean_name] = not failed
    return checks


def _classify_web_item_layer(item: dict[str, Any]) -> str:
    """将 Web eval-report.json 的单条检查按自身 id、category 与 judge_type 归入四层正交取证维度之一。

    规则按特异度先后匹配：
    1. 视觉或 VLM 检查归入 visual_responsive；
    2. 时间、UTC、倒计时、窗口期或基础完成态属性归入 time_and_state；
    3. 点击、切换、抽屉、搜索过滤、复制按钮等动作后反馈归入 interaction_output；
    4. 其余动态渲染表格、数据行对齐、规则矩阵归入 dynamic_matrix。
    例：id='t58_data_and_interaction_25_per_row_flag_state_toggle_swaps_copy' -> 'interaction_output'。
    """
    jtype = str(item.get("judge_type") or item.get("source") or "").lower()
    cat = str(item.get("category") or "").lower()
    ident = f"{item.get('id', '')} {item.get('label', '')}".lower()
    tokens = set(re.split(r"[^a-z0-9]+", ident))
    if jtype == "vlm" or "visual" in cat or "responsive" in cat or "collapse" in tokens or "collapses" in tokens:
        return "visual_responsive"
    if tokens & {"utc", "timezone", "countdown", "timestamp", "schedule", "date", "asof", "expiry"} or "relative_time" in ident:
        return "time_and_state"
    if cat in ("completion", "objective") and not (tokens & {"table", "matrix", "row", "rows", "click", "toggle", "filter"}):
        return "time_and_state"
    if "interaction_evidence" in cat or bool(
        tokens & {"toggle", "toggles", "click", "drawer", "copy", "button", "filter", "filters", "search", "modal", "tab", "tabs", "switch", "input"}
    ):
        return "interaction_output"
    return "dynamic_matrix"


def _extract_verifier_details(trial_dir: Path) -> dict[str, Any]:
    """读取试次 verifier/ 下的逐项检查结果、Web 四层取证子分以及 rule/llm/vlm 分评审器得分。

    支持三种常见判分产物：
    - verifier/evidence/eval-report.json：提取 checks 布尔表、web_layers 四层得分率与 judge_scores 分类型得分率；
    - verifier/results.xml：提取 JUnit checks 布尔表；
    - verifier/test_output.txt（或 test-stdout.txt）：JSON 格式时提取 tests[].name / passed。
    """
    verifier = trial_dir / "verifier"
    checks: dict[str, bool] = {}
    web_layers: dict[str, dict[str, int]] = {}
    judge_buckets: dict[str, list[float]] = defaultdict(list)
    visual_blank = False
    dom_empty_hint = False

    report_path = verifier / "evidence" / "eval-report.json"
    report_doc = _safe_json(report_path)
    if isinstance(report_doc, dict):
        dims = report_doc.get("dimensions") or {}
        for group in dims.values():
            if not isinstance(group, dict):
                continue
            for item in group.get("items") or []:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                cid = str(item["id"])
                passed = item.get("status") == "pass" or item.get("passed") is True
                checks[cid] = passed
                wlayer = _classify_web_item_layer(item)
                slot = web_layers.setdefault(wlayer, {"passed": 0, "total": 0})
                slot["total"] += 1
                if passed:
                    slot["passed"] += 1
                jtype = str(item.get("judge_type") or item.get("source") or "rule").lower()
                if jtype in ("rule", "llm", "vlm"):
                    judge_buckets[jtype].append(1.0 if passed else 0.0)

                actual_str = str(item.get("actual") or "").lower()
                if not passed and jtype == "vlm" and any(k in actual_str for k in ("missing", "blank", "empty", "not found", "error")):
                    visual_blank = True
                if not passed and wlayer == "dynamic_matrix" and any(
                    k in actual_str for k in ("[]", "0 rows", "empty", "timeout waiting", "not rendered")
                ):
                    dom_empty_hint = True

    if not checks:
        checks = _parse_junit_xml(verifier / "results.xml")

    if not checks:
        txt_doc = _safe_json(verifier / "test_output.txt")
        if isinstance(txt_doc, dict) and isinstance(txt_doc.get("tests"), list):
            for row in txt_doc["tests"]:
                if isinstance(row, dict) and row.get("name"):
                    checks[str(row["name"])] = bool(row.get("passed"))

    web_rates = {
        k: {"passed": v["passed"], "total": v["total"], "rate": round(v["passed"] / v["total"], 4)}
        for k, v in web_layers.items()
        if v["total"] > 0
    }
    judge_rates = {
        k: round(sum(vals) / len(vals), 4)
        for k, vals in judge_buckets.items()
        if vals
    }
    return {
        "checks": checks,
        "web_layers": web_rates,
        "judge_rates": judge_rates,
        "visual_blank": visual_blank,
        "dom_empty_hint": dom_empty_hint,
    }


def _detect_noise(
    trial_dir: Path,
    result_doc: dict[str, Any],
    output_tokens: int,
    max_output_tokens: int | None,
    reward: float | None,
    verifier_info: dict[str, Any],
    final_extra: dict[str, Any],
) -> dict[str, Any]:
    """扫描单次试次的异常字段、输出上限与日志尾部，识别 6 类环境/评分噪声与基础运行故障。

    返回 {'is_clean': bool, 'hard_noise': [...], 'soft_warnings': [...]}：
    - hard_noise 非空表示试次受环境、截断或判分故障污染，必须从有效掉分统计中剔除；
    - soft_warnings 记录疑似时间口径漂移或动态 DOM 漏读等软告警，供异常收件箱提示复核。
    例：max_output_tokens=50000 且 output_tokens=50000 且 reward<1.0 -> hard_noise 含 'truncation_50k'。
    """
    hard: list[str] = []
    soft: list[str] = []

    exc = result_doc.get("exception_info") or result_doc.get("error") or result_doc.get("verifier_error")
    tail_Parts = [
        str(exc or "").lower(),
        file_tail(trial_dir / "exception.txt"),
        file_tail(trial_dir / "trial.log"),
        file_tail(trial_dir / "verifier" / "test_output.txt"),
        file_tail(trial_dir / "verifier" / "test-stdout.txt"),
    ]
    blob = "\n".join(p for p in tail_Parts if p)

    # 1. 50k 输出截断：单轮输出触顶（stop_reason 为 max_tokens/length，或单轮 last_token_usage 打满上限）或日志明确记录输出被 50k 截断。
    finish_kind = str((final_extra.get("final_reason") or {}).get("kind") or final_extra.get("stop_reason") or "").lower()
    last_out = int((final_extra.get("last_token_usage") or {}).get("output_tokens") or 0)
    single_turn_saturated = bool(max_output_tokens and max_output_tokens <= 65536 and last_out >= int(max_output_tokens * 0.98))
    if (reward is None or reward < 1.0) and (
        single_turn_saturated
        or finish_kind in ("max_tokens", "length", "output_limit")
        or ("50000" in blob and "truncat" in blob)
        or ("50k" in blob and "truncat" in blob)
        or "output truncated" in blob
        or "max_output_tokens exceeded" in blob
    ):
        hard.append("truncation_50k")

    # 2. Playwright 启动异常与浏览器上下文崩溃。
    if any(
        sig in blob
        for sig in (
            "browsertype.launch",
            "playwright._impl._errors",
            "target page, context or browser has been closed",
            "failed to launch browser",
            "executable doesn't exist at",
        )
    ):
        hard.append("playwright_boot")

    # 3. 视觉取证空白或截图文件缺失。
    if verifier_info.get("visual_blank") or ("screenshot" in blob and any(k in blob for k in ("enoent", "blank image", "failed to capture"))):
        hard.append("visual_evidence")

    # 4. Python 运行时或测试环境依赖约束误报。
    if any(
        sig in blob
        for sig in (
            "requires-python",
            "python_requires",
            "unsupported python version",
            "no module named pytest",
            "pytest: command not found",
        )
    ):
        hard.append("python_runtime_constraint")

    # 5. 基础运行环境故障码（timeout / rate_limit / registry_eof 等）。
    infra = problem(blob)
    if infra and infra not in hard:
        hard.append(infra)

    if exc is not None and not hard:
        hard.append("execution_exception")
    if reward is None and not hard:
        hard.append("execution_exception")

    # 6. 动态 DOM 漏读与相对时间/跨日 UTC 口径漂移软告警（不直接抹除成绩，但推入异常收件箱提示排查）。
    web_layers = verifier_info.get("web_layers") or {}
    if verifier_info.get("dom_empty_hint") or (
        web_layers.get("dynamic_matrix", {}).get("rate") == 0.0
        and web_layers.get("time_and_state", {}).get("rate", 0.0) >= 0.8
    ):
        soft.append("dynamic_dom_race")

    checks: dict[str, bool] = verifier_info.get("checks") or {}
    if len(checks) >= 4:
        failed_ids = [cid.lower() for cid, ok in checks.items() if not ok]
        if 0 < len(failed_ids) <= 2 and all(
            any(k in fid for k in ("utc", "timezone", "time", "countdown", "date", "asof", "relative"))
            for fid in failed_ids
        ):
            soft.append("time_display_skew")

    return {
        "is_clean": len(hard) == 0 and reward is not None,
        "hard_noise": hard,
        "soft_warnings": soft,
    }


_TRAJ_AGENT_RE = re.compile(r'"agent"\s*:\s*(\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\})')
_TRAJ_METRICS_RE = re.compile(r'"final_metrics"\s*:\s*(\{.*\})\s*\}?\s*$', re.S)


def _fast_trajectory_summary(traj_path: Path) -> tuple[dict[str, Any], dict[str, Any], int, int]:
    """无需全量反序列化数十 MB 的 trajectory.json，快速读取头部 agent 信息、尾部 final_metrics 及工具调用总数。

    步骤：
    1. 文件小于 128 KiB 时直接 json.loads 精确读取；
    2. 大文件只读前 4 KiB 提取顶层 agent 段，读末尾 8 KiB 提取 final_metrics 段，并用字节计数统计 '"tool_call_id"' 出现次数。
    例：20 MiB 的轨迹文件在 1 毫秒内返回 (agent_dict, final_metrics_dict, steps_count, tool_calls_count)。
    """
    if not traj_path.is_file() or traj_path.is_symlink():
        return {}, {}, 0, 0
    try:
        size = traj_path.stat().st_size
        if size == 0:
            return {}, {}, 0, 0
        if size <= 131072:
            doc = json.loads(traj_path.read_bytes())
            if not isinstance(doc, dict):
                return {}, {}, 0, 0
            steps_list = doc.get("steps") if isinstance(doc.get("steps"), list) else []
            tcalls = sum(len(s.get("tool_calls") or []) for s in steps_list if isinstance(s, dict))
            fm = doc.get("final_metrics") if isinstance(doc.get("final_metrics"), dict) else {}
            return (doc.get("agent") or {}), fm, (len(steps_list) or int(fm.get("total_steps") or 0)), tcalls

        raw = traj_path.read_bytes()
        head = raw[:4096].decode("utf-8", errors="replace")
        tail = raw[max(0, size - 8192) :].decode("utf-8", errors="replace")
        agent_dict: dict[str, Any] = {}
        fm_dict: dict[str, Any] = {}
        m_ag = _TRAJ_AGENT_RE.search(head)
        if m_ag:
            try:
                agent_dict = json.loads(m_ag.group(1))
            except ValueError:
                agent_dict = {}
        idx = tail.rfind('"final_metrics"')
        if idx != -1:
            brace_start = tail.find("{", idx)
            if brace_start != -1:
                snippet = tail[brace_start:].rstrip()
                if snippet.endswith("}"):
                    # 剥离轨迹最外层闭合右花括号。
                    for trim in (snippet[:-1].rstrip(), snippet):
                        try:
                            parsed = json.loads(trim)
                            if isinstance(parsed, dict):
                                fm_dict = parsed
                                break
                        except ValueError:
                            continue
        tcalls = raw.count(b'"tool_call_id"')
        steps = int(fm_dict.get("total_steps") or raw.count(b'"step_id"'))
        return agent_dict, fm_dict, steps, tcalls
    except (OSError, ValueError):
        return {}, {}, 0, 0


def _resolve_proxy_solver_model(trial_dir: Path, task_cfg_path: str) -> str | None:
    """当容器内代理把模型名记成占位符 'solver' 时，从同次运行的实例清单或同级 plan.json 还原真实模型名。

    例：task_cfg_path 为 '.workspace/tmp/staged/<instance_id>/...' 时，读取 scripts/logs/instances/<instance_id>/manifest.json 的 backend_model_name。
    """
    if task_cfg_path:
        tp = Path(task_cfg_path)
        if len(tp.parents) >= 4 and tp.parents[3].name == "staged":
            instance_id = tp.parents[2].name
            # 向上找所属评测目录（benchmarks/<评测>）。
            for anc in trial_dir.parents:
                if anc.parent.name == "benchmarks":
                    mf = anc / "scripts" / "logs" / "instances" / instance_id / "manifest.json"
                    doc = _safe_json(mf)
                    if isinstance(doc, dict) and doc.get("backend_model_name"):
                        return str(doc["backend_model_name"])
                    break
    for anc in list(trial_dir.parents)[:4]:
        for cfg_name in ("plan.json", "job-config-p1_50000.json", "job-config-p2_50000.json"):
            pdoc = _safe_json(anc / cfg_name)
            if isinstance(pdoc, dict):
                m = pdoc.get("model") or pdoc.get("backend_model_name") or (pdoc.get("solver") or {}).get("model")
                if isinstance(m, str) and m and m != "solver":
                    return m
    return None


def _extract_single_trial(trial_dir: Path, pricing: PricingTable) -> dict[str, Any] | None:
    """从单个试次目录读取分数、模型配置、Token/成本、工具调用数、分层取证与噪声指纹。

    返回可直接进 JSON 缓存的纯数据字典；目录里还没有 result.json 时返回 None。
    """
    res_path = trial_dir / "result.json"
    result_doc = trial_result(res_path)
    if not result_doc:
        return None

    rewards_obj = (result_doc.get("verifier_result") or {}).get("rewards") or result_doc.get("rewards") or {}
    raw_reward = rewards_obj.get("reward")
    reward = float(raw_reward) if isinstance(raw_reward, (int, float)) and math.isfinite(raw_reward) else None
    tests_passed = rewards_obj.get("tests_passed")
    tests_total = rewards_obj.get("tests_total")

    config = result_doc.get("config") or {}
    agent_cfg = config.get("agent") or {}
    kwargs = agent_cfg.get("kwargs") or {}
    backend_model = (kwargs.get("connection") or {}).get("backend_model_name")
    max_out_cfg = (kwargs.get("model_params") or {}).get("max_output_tokens")
    max_output_tokens = int(max_out_cfg) if isinstance(max_out_cfg, (int, float)) and max_out_cfg > 0 else None
    context_window = kwargs.get("context_window")

    traj_agent, fm, fast_steps, fast_tcalls = _fast_trajectory_summary(trial_dir / "agent" / "trajectory.json")
    raw_model = (
        traj_agent.get("model_name")
        or backend_model
        or ((result_doc.get("agent_info") or {}).get("model_info") or {}).get("name")
        or agent_cfg.get("model_name")
        or (result_doc.get("model") if isinstance(result_doc.get("model"), str) else None)
    )
    if raw_model in (None, "", "solver"):
        raw_model = backend_model or _resolve_proxy_solver_model(trial_dir, str(((config.get("task") or {}).get("path")) or "")) or raw_model
    if raw_model in (None, "", "solver"):
        # 当历史实例清单已被清理时，仅按 configs/pricing.yaml 已声明的前缀表匹配父目录标识（不写死任何模型名）。
        path_low = "/".join(p.name.lower() for p in list(trial_dir.parents)[:5])
        prefix_hits = [pfx for pfx in pricing.prefixes if pfx.lower() in path_low]
        if prefix_hits:
            raw_model = max(prefix_hits, key=len)
    harness = (
        traj_agent.get("name")
        or (result_doc.get("agent_info") or {}).get("name")
        or result_doc.get("agent_name")
        or (result_doc.get("agent") if isinstance(result_doc.get("agent"), str) else None)
        or agent_cfg.get("name")
        or agent_cfg.get("import_path")
        or "native"
    )
    family, clean_model = normalize_model(raw_model, pricing)

    # 优先读已落盘的 metrics.json；未落盘时用 result.json 的 agent_result 与 trajectory 快速摘要计算，避免阻塞解压。
    metrics_file = trial_dir / "metrics.json"
    uncached_in = cache_read = cache_write = out_tok = reason_tok = total_tok = tool_calls = steps = 0
    cost_usd: float | None = None
    if metrics_file.is_file():
        tm = read_trial_metrics(trial_dir, compute_missing=False)
        if tm is not None:
            uncached_in = tm.uncached_input_tokens
            cache_read = tm.cache_read_tokens
            cache_write = tm.cache_write_tokens
            out_tok = tm.output_tokens
            reason_tok = tm.reasoning_tokens
            total_tok = tm.total_tokens
            tool_calls = tm.tool_calls
            steps = tm.steps
            cost_usd = tm.cost_usd
    else:
        ar = result_doc.get("agent_result") or {}
        if not fm and isinstance(result_doc.get("final_metrics"), dict):
            fm = result_doc["final_metrics"]
        extra = (fm.get("extra") or {}) if isinstance(fm, dict) else {}
        raw_in = int(ar.get("n_input_tokens") or fm.get("total_prompt_tokens") or fm.get("input_tokens") or 0)
        cache_read = int(ar.get("n_cache_tokens") or fm.get("total_cached_tokens") or fm.get("cache_read_tokens") or 0)
        out_tok = int(ar.get("n_output_tokens") or fm.get("total_completion_tokens") or fm.get("output_tokens") or 0)
        reason_tok = int(extra.get("reasoning_tokens") or extra.get("reasoning_output_tokens") or fm.get("reasoning_tokens") or 0)
        is_codex = "codex" in str(harness).lower()
        uncached_in = max(0, raw_in - cache_read) if is_codex else max(0, raw_in)
        if not is_codex and "opencode" in str(harness).lower() and reason_tok > 0 and out_tok < reason_tok:
            out_tok = out_tok + reason_tok
        total_tok = uncached_in + cache_read + cache_write + out_tok
        steps = fast_steps or int(fm.get("total_steps") or result_doc.get("n_prompts") or 0)
        tool_calls = fast_tcalls or int(result_doc.get("n_tool_calls") or 0)
        _, rate = pricing.match(clean_model)
        if rate is not None and total_tok > 0:
            cost_usd = rate.cost_usd(uncached_in, cache_read, cache_write, out_tok)

    final_extra = (fm.get("extra") or {}) if isinstance(fm, dict) else {}
    verifier_info = _extract_verifier_details(trial_dir)
    if tests_total is None and verifier_info["checks"]:
        tests_total = len(verifier_info["checks"])
        tests_passed = sum(1 for v in verifier_info["checks"].values() if v)

    noise = _detect_noise(trial_dir, result_doc, out_tok, max_output_tokens, reward, verifier_info, final_extra)
    started = stamp(result_doc.get("started_at"))
    finished = stamp(result_doc.get("finished_at")) or int(res_path.stat().st_mtime)
    elapsed_sec = max(0, finished - started) if started and finished and finished >= started else None

    # 供题面指纹匹配的可选提示词哈希（仅当试次内含 dsh-prompt.txt 时提取）。
    prompt_hash = None
    prompt_txt = trial_dir / "agent" / "dsh-prompt.txt"
    if prompt_txt.is_file() and not prompt_txt.is_symlink():
        try:
            prompt_hash = _norm_text_hash(prompt_txt.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            prompt_hash = None

    return {
        "trial_name": trial_dir.name,
        "task_name": str(result_doc.get("task_name") or ""),
        "task_cfg_path": str(((config.get("task") or {}).get("path")) or ""),
        "model_family": family,
        "raw_model": clean_model,
        "harness": str(harness),
        "max_output_tokens": max_output_tokens,
        "context_window": context_window,
        "reward": reward,
        "tests_passed": tests_passed,
        "tests_total": tests_total,
        "uncached_input_tokens": uncached_in,
        "cache_read_tokens": cache_read,
        "output_tokens": out_tok,
        "reasoning_tokens": reason_tok,
        "total_tokens": total_tok,
        "tool_calls": tool_calls,
        "steps": steps,
        "cost_usd": cost_usd,
        "started_at": started,
        "finished_at": finished,
        "elapsed_sec": elapsed_sec,
        "is_clean": noise["is_clean"],
        "hard_noise": noise["hard_noise"],
        "soft_warnings": noise["soft_warnings"],
        "checks": verifier_info["checks"],
        "web_layers": verifier_info["web_layers"],
        "judge_rates": verifier_info["judge_rates"],
        "prompt_hash": prompt_hash,
    }


class _TrialCache:
    """按 (试次相对路径, result.json 修改时间纳秒) 缓存单试次提取结果，避免每次前端轮询重读数千个文件。"""

    def __init__(self, cache_path: Path = CACHE_PATH):
        self.cache_path = cache_path
        self._entries: dict[str, dict[str, Any]] = {}
        self._dirty = False
        self._loaded = False

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        doc = _safe_json(self.cache_path)
        if isinstance(doc, dict) and isinstance(doc.get("entries"), dict):
            self._entries = doc["entries"]

    def get_or_extract(self, repo_root: Path, trial_dir: Path, pricing: PricingTable) -> dict[str, Any] | None:
        self._ensure_loaded()
        res_path = trial_dir / "result.json"
        try:
            st = res_path.stat()
        except OSError:
            return None
        key = str(trial_dir.relative_to(repo_root))
        cached = self._entries.get(key)
        if isinstance(cached, dict) and cached.get("_mtime_ns") == st.st_mtime_ns:
            return cached["data"]
        extracted = _extract_single_trial(trial_dir, pricing)
        if extracted is not None:
            self._entries[key] = {"_mtime_ns": st.st_mtime_ns, "data": extracted}
            self._dirty = True
        return extracted

    def flush(self) -> None:
        if not self._dirty:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"schema": 1, "entries": self._entries}, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.cache_path)
            self._dirty = False
        except OSError:
            pass

    def clear(self) -> None:
        self._entries.clear()
        self._loaded = True
        self._dirty = True
        if self.cache_path.is_file():
            try:
                self.cache_path.unlink()
            except OSError:
                pass


_CACHE = _TrialCache()


def clear_observatory_cache() -> None:
    """清空试次增量缓存，供前端手动点击"强制重扫"时调用。"""
    _CACHE.clear()


def _load_benchmark_catalog(repo_root: Path, benchmark: str) -> dict[str, Any]:
    """加载指定评测的全部题目清单、分支元数据、双测验收记录与题面指纹映射表。"""
    tasks_raw = api.list_tasks(benchmark)
    tasks: dict[str, dict[str, Any]] = {}
    spec_dims: dict[str, dict[str, str]] = {}
    spec_defaults: dict[str, dict[str, Any]] = {}
    instruction_to_target: dict[str, tuple[str, str]] = {}

    for row in tasks_raw:
        tid = row["task_id"]
        tasks[tid] = row
        try:
            spec = api.spec(benchmark, tid)
            spec_dims[tid] = {d.name: d.layer for d in spec.parameters}
            spec_defaults[tid] = dict(spec.defaults)
        except Exception:
            spec_dims[tid] = {}
            spec_defaults[tid] = {}

    # 扫描 task-packages/branches/*/branch.json 与 acceptance.json。
    bench_dir = repo_root / "benchmarks" / benchmark
    branches_dir = bench_dir / "task-packages" / "branches"
    branches: dict[str, dict[str, Any]] = {}
    if branches_dir.is_dir():
        for bf in sorted(branches_dir.glob("*/branch.json")):
            bdoc = _safe_json(bf)
            if not isinstance(bdoc, dict) or not bdoc.get("branch_id") or not bdoc.get("task_id"):
                continue
            bid = str(bdoc["branch_id"])
            tid = str(bdoc["task_id"])
            layer_info = classify_branch_layer(bdoc, spec_dims.get(tid, {}), spec_defaults.get(tid, {}))
            acc_doc = _safe_json(bf.parent / "acceptance.json")
            acc_info = parse_acceptance(acc_doc)
            comp = bdoc.get("comparability") or {}
            inst = bdoc.get("instruction")
            if isinstance(inst, str) and inst.strip():
                target_kind = "base" if layer_info["layer"] == "base" else bid
                instruction_to_target[_norm_text_hash(inst)] = (tid, target_kind)
            branches[bid] = {
                "branch_id": bid,
                "task_id": tid,
                "task_title": (tasks.get(tid) or {}).get("title") or tid,
                "subset": (tasks.get(tid) or {}).get("subset") or "",
                "created_at": bdoc.get("created_at") or "",
                "parent_branch_id": bdoc.get("parent_branch_id"),
                "layer": layer_info["layer"],
                "changed_layers": layer_info["changed_layers"],
                "changed_dims": layer_info["changed_dims"],
                "single_layer_valid": layer_info["single_layer_valid"],
                "comparable_to_parent": comp.get("comparable_to_parent", True),
                "grading_compatibility": comp.get("grading_compatibility") or "A",
                "recipe": bdoc.get("recipe") or {},
                "acceptance": acc_info,
            }

    return {
        "tasks": tasks,
        "branches": branches,
        "instruction_to_target": instruction_to_target,
    }


_PRUNE_DIRS = frozenset({
    "agent",
    "verifier",
    "artifacts",
    "trajectory",
    "trainer",
    "branches",
    "node_modules",
    ".git",
    ".venv",
    "dsh-home",
    "environment",
    "tests",
    "solution",
    "proxy-logs",
    "__pycache__",
})


def _scan_output_tree(
    output_dir: Path,
    instruction_to_target: dict[str, tuple[str, str]],
) -> tuple[list[Path], dict[str, tuple[str, str, str | None, str | None]], dict[tuple[str, str], tuple[str, str]]]:
    """单趟剪枝遍历 output/ 目录，同时收集试次目录、summary.json/run.json 索引与 _staged_* 题面指纹。

    一旦识别出某个目录是试次目录（含 result.json 且带 agent/ 或 verifier/），或遇到环境/工作区子目录（_PRUNE_DIRS），
      立即剪枝不再向下递归，避免扫入容器挂载的数十万个源码与依赖文件。
    """
    trial_dirs: list[Path] = []
    by_trial_dir: dict[str, tuple[str, str, str | None, str | None]] = {}
    by_exp_slot: dict[tuple[str, str], tuple[str, str]] = {}
    run_roots: dict[Path, tuple[str, str]] = {}
    if not output_dir.is_dir():
        return trial_dirs, by_trial_dir, by_exp_slot

    resolved_out = output_dir.resolve()
    for cur, dirs, files in os.walk(output_dir, followlinks=False):
        cur_path = Path(cur)
        fset = set(files)
        dset = set(dirs)

        if "summary.json" in fset:
            doc = _safe_json(cur_path / "summary.json")
            if isinstance(doc, list):
                for row in doc:
                    if not isinstance(row, dict):
                        continue
                    tdir, tid, kind, target_id, alias, smodel = (
                        row.get("trial_dir"),
                        row.get("task_id"),
                        row.get("kind"),
                        row.get("target_id"),
                        row.get("label"),
                        row.get("model"),
                    )
                    if tid and tdir:
                        target_key = "base" if kind == "base" else str(target_id or tid)
                        by_trial_dir[str(Path(tdir).resolve())] = (
                            str(tid),
                            target_key,
                            str(alias) if alias else None,
                            str(smodel) if smodel else None,
                        )

        if "run.json" in fset:
            rdoc = _safe_json(cur_path / "run.json")
            if isinstance(rdoc, dict) and rdoc.get("branch_id"):
                run_roots[cur_path.resolve()] = (str(rdoc.get("task_id") or ""), str(rdoc["branch_id"]))

        if "instruction.md" in fset and cur_path.parent.name == "tasks":
            rel_parts = cur_path.relative_to(output_dir).parts
            if any(p.startswith("_staged") for p in rel_parts):
                try:
                    ihash = _norm_text_hash((cur_path / "instruction.md").read_text(encoding="utf-8", errors="replace"))
                    hit = instruction_to_target.get(ihash)
                    if hit:
                        by_exp_slot[(rel_parts[0], cur_path.name)] = hit
                except OSError:
                    pass
                dirs[:] = []
                continue

        if "result.json" in fset and ("agent" in dset or "verifier" in dset):
            trial_dirs.append(cur_path)
            dirs[:] = []
            continue

        dirs[:] = sorted(d for d in dirs if d not in _PRUNE_DIRS)

    if run_roots:
        for tdir in trial_dirs:
            resolved_t = tdir.resolve()
            if str(resolved_t) in by_trial_dir:
                continue
            for anc in resolved_t.parents:
                if anc == resolved_out:
                    break
                hit_run = run_roots.get(anc)
                if hit_run is not None:
                    by_trial_dir[str(resolved_t)] = (hit_run[0], hit_run[1], None, None)
                    break

    return trial_dirs, by_trial_dir, by_exp_slot


def _resolve_trial_target(
    trial_dir: Path,
    output_dir: Path,
    trial_data: dict[str, Any],
    known_tasks: dict[str, Any],
    known_branches: dict[str, dict[str, Any]],
    by_trial_dir: dict[str, tuple[str, str, str | None]],
    by_exp_slot: dict[tuple[str, str], tuple[str, str]],
    instruction_to_target: dict[str, tuple[str, str]],
) -> tuple[str | None, str | None, str | None, str]:
    """将单个试次还原为 (task_id, target_key, short_alias, experiment_group)。

    target_key 取 'base'（Clean Base）或具体 branch_id；无法归属到当前评测已知题目的噪声目录返回 (None, None, None, exp)。
    """
    rel_parts = trial_dir.relative_to(output_dir).parts
    exp_group = rel_parts[0] if rel_parts else "default"
    resolved_path = str(trial_dir.resolve())

    # 优先级 1：summary.json 或 run.json 的精确记录。
    if resolved_path in by_trial_dir:
        tid, target_key, alias, _ = by_trial_dir[resolved_path]
        if target_key in known_branches:
            binfo = known_branches[target_key]
            tid = binfo["task_id"]
            if binfo["layer"] == "base":
                target_key = "base"
        elif target_key == tid:
            target_key = "base"
        if tid in known_tasks:
            return tid, target_key, alias, exp_group

    raw_name = trial_data["task_name"].split("/")[-1]
    slot_prefix = trial_dir.name.rsplit("__", 1)[0]

    # 优先级 2：task_name 本身是已知分支 ID。
    if raw_name in known_branches:
        binfo = known_branches[raw_name]
        return binfo["task_id"], ("base" if binfo["layer"] == "base" else raw_name), None, exp_group

    # 优先级 3：外层路径段中直接包含已知分支目录名（如 output/<批次>/<branch_id>/native/...）。
    for part in rel_parts[:-1]:
        if part in known_branches:
            binfo = known_branches[part]
            return binfo["task_id"], ("base" if binfo["layer"] == "base" else part), None, exp_group

    # 优先级 4：暂存槽位或试次内提示词的题面 SHA-256 指纹命中。
    cfg_slot = Path(trial_data["task_cfg_path"]).name if trial_data["task_cfg_path"] else slot_prefix
    for sname in (cfg_slot, slot_prefix):
        if (exp_group, sname) in by_exp_slot:
            tid, target_key = by_exp_slot[(exp_group, sname)]
            return tid, target_key, None, exp_group
    if trial_data.get("prompt_hash") and trial_data["prompt_hash"] in instruction_to_target:
        tid, target_key = instruction_to_target[trial_data["prompt_hash"]]
        return tid, target_key, None, exp_group

    # 优先级 5：task_name 是已知原题 ID（常规原题基线运行）。
    if raw_name in known_tasks:
        return raw_name, "base", None, exp_group

    return None, None, None, exp_group


def _summarize_cell(trials: list[dict[str, Any]], min_k: int) -> dict[str, Any]:
    """对同一个 (题目/分支, 归一模型族) 下的多次试次计算均分、Pass@k、Pass^k、Token、工具调用与 Judge 波动。"""
    clean = [t for t in trials if t["is_clean"] and t["reward"] is not None]
    noisy = [t for t in trials if not t["is_clean"]]
    scores = [float(t["reward"]) for t in clean]
    k = len(scores)
    mean_score = round(sum(scores) / k, 4) if k else None
    max_score = round(max(scores), 4) if k else None
    min_score = round(min(scores), 4) if k else None
    pass_count = sum(1 for s in scores if s >= 1.0 - 1e-6)
    pass_at_k = (max_score >= 1.0 - 1e-6) if max_score is not None else None
    # Pass^k：至少完成 min_k 次无噪试次且全部满分才记 True；不足 min_k 次时单独给出 all_pass_current 供参考，不冒充复核稳定。
    pass_hat_k = (k >= min_k and min_score is not None and min_score >= 1.0 - 1e-6) if k else None
    all_pass_current = (min_score >= 1.0 - 1e-6) if min_score is not None else None

    def _avg(field: str) -> float | None:
        vals = [t[field] for t in clean if isinstance(t.get(field), (int, float))]
        return round(sum(vals) / len(vals), 2) if vals else None

    # Web 四层取证均值（独立对每层求多次试次均值，层间不互补）。
    web_agg: dict[str, list[float]] = defaultdict(list)
    judge_agg: dict[str, list[float]] = defaultdict(list)
    for t in clean:
        for lk, lv in (t.get("web_layers") or {}).items():
            web_agg[lk].append(float(lv["rate"]))
        for jk, jv in (t.get("judge_rates") or {}).items():
            judge_agg[jk].append(float(jv))

    llm_vals = judge_agg.get("llm") or []
    rule_vals = judge_agg.get("rule") or []
    llm_spread = round(max(llm_vals) - min(llm_vals), 4) if len(llm_vals) >= 2 else 0.0
    rule_spread = round(max(rule_vals) - min(rule_vals), 4) if len(rule_vals) >= 2 else 0.0

    # 汇总多次试次的逐项检查通过率，用于与 Base 做共有项保留率（common_retention）和新增项通过率（added_pass_rate）对齐。
    check_rates: dict[str, float] = {}
    check_acc: dict[str, list[float]] = defaultdict(list)
    for t in clean:
        for cid, ok in (t.get("checks") or {}).items():
            check_acc[cid].append(1.0 if ok else 0.0)
    for cid, vals in check_acc.items():
        check_rates[cid] = sum(vals) / len(vals)

    return {
        "k": k,
        "noisy_count": len(noisy),
        "total_runs": len(trials),
        "scores": [round(s, 4) for s in scores],
        "mean_score": mean_score,
        "max_score": max_score,
        "min_score": min_score,
        "pass_count": pass_count,
        "pass_at_k": pass_at_k,
        "pass_hat_k": pass_hat_k,
        "all_pass_current": all_pass_current,
        "avg_tokens": _avg("total_tokens"),
        "avg_uncached_input": _avg("uncached_input_tokens"),
        "avg_cache_read": _avg("cache_read_tokens"),
        "avg_output_tokens": _avg("output_tokens"),
        "avg_reasoning_tokens": _avg("reasoning_tokens"),
        "avg_cost_usd": round(sum(t["cost_usd"] for t in clean if t.get("cost_usd") is not None) / max(1, sum(1 for t in clean if t.get("cost_usd") is not None)), 6)
        if any(t.get("cost_usd") is not None for t in clean)
        else None,
        "avg_tool_calls": _avg("tool_calls"),
        "avg_steps": _avg("steps"),
        "avg_elapsed_sec": _avg("elapsed_sec"),
        "channels": sorted({t["raw_model"] for t in trials if t.get("raw_model")}),
        "harnesses": sorted({t["harness"] for t in trials if t.get("harness")}),
        "noise_codes": dict(Counter(c for t in noisy for c in t["hard_noise"])),
        "soft_warnings": dict(Counter(c for t in trials for c in t["soft_warnings"])),
        "web_layers": {lk: round(sum(vals) / len(vals), 4) for lk, vals in web_agg.items() if vals},
        "judge_means": {jk: round(sum(vals) / len(vals), 4) for jk, vals in judge_agg.items() if vals},
        "llm_judge_spread": llm_spread,
        "rule_judge_spread": rule_spread,
        "_check_rates": check_rates,
        "trials": [
            {
                "trial_name": t["trial_name"],
                "exp_group": t.get("exp_group", ""),
                "raw_model": t["raw_model"],
                "harness": t["harness"],
                "reward": t["reward"],
                "tests_passed": t["tests_passed"],
                "tests_total": t["tests_total"],
                "is_clean": t["is_clean"],
                "hard_noise": t["hard_noise"],
                "soft_warnings": t["soft_warnings"],
                "total_tokens": t["total_tokens"],
                "uncached_input_tokens": t["uncached_input_tokens"],
                "cache_read_tokens": t["cache_read_tokens"],
                "output_tokens": t["output_tokens"],
                "reasoning_tokens": t["reasoning_tokens"],
                "cost_usd": t["cost_usd"],
                "tool_calls": t["tool_calls"],
                "steps": t["steps"],
                "elapsed_sec": t["elapsed_sec"],
                "finished_at": t["finished_at"],
                "is_replay": t.get("is_replay", False),
                "web_layers": t["web_layers"],
                "judge_rates": t["judge_rates"],
            }
            for t in sorted(trials, key=lambda x: x.get("finished_at") or 0)
        ],
    }


def list_registered_benchmarks(repo_root: Path = REPO_ROOT) -> list[dict[str, Any]]:
    """列出已注册的全部评测及其题目数、分支数与输出试次目录概况。"""
    items = []
    for row in api.list_benchmarks():
        bid = row["benchmark"]
        bdir = repo_root / "benchmarks" / bid
        br_count = len(list((bdir / "task-packages" / "branches").glob("*/branch.json"))) if (bdir / "task-packages" / "branches").is_dir() else 0
        has_output = (bdir / "output").is_dir()
        items.append({
            "benchmark": bid,
            "label": row.get("label") or bid,
            "task_count": row.get("task_count", 0),
            "branch_count": br_count,
            "has_output": has_output,
        })
    return items


def build_evolution_snapshot(
    benchmark: str,
    *,
    min_k: int = 3,
    experiment_filter: str | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """生成指定评测的四层协同进化全自动观测快照。

    参数：
    - benchmark：已注册的评测 ID（来自 env_interface.registry.api.list_benchmarks）；
    - min_k：复核确认与 Pass^k 稳定性的最少无噪试次数（默认 3，可切 1 对照单次未复核口径）；
    - experiment_filter：可选限定只看 output/ 下某个批次/实验目录，留空时汇总全部运行并支持按批次查看时间线。
    """
    t0 = time.time()
    pricing = PricingTable.load(repo_root / "configs" / "pricing.yaml")
    catalog = _load_benchmark_catalog(repo_root, benchmark)
    known_tasks = catalog["tasks"]
    known_branches = dict(catalog["branches"])
    instruction_to_target = catalog["instruction_to_target"]

    output_dir = repo_root / "benchmarks" / benchmark / "output"
    trial_dirs, by_trial_dir, by_exp_slot = _scan_output_tree(output_dir, instruction_to_target)

    # 扫描所有原生试次目录。
    grouped_trials: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    branch_aliases: dict[str, str] = {}
    exp_stats: dict[str, dict[str, Any]] = {}
    global_noise_counter: Counter[str] = Counter()
    global_soft_counter: Counter[str] = Counter()
    replay_trials_count = 0
    total_scanned_trials = 0
    clean_scanned_trials = 0

    for trial_dir in trial_dirs:
        rel_parts = trial_dir.relative_to(output_dir).parts
        exp_group = rel_parts[0] if rel_parts else "default"
        if experiment_filter and exp_group != experiment_filter:
            continue

        tdata = _CACHE.get_or_extract(repo_root, trial_dir, pricing)
        if tdata is None:
            continue
        tid, target_key, alias, _ = _resolve_trial_target(
            trial_dir, output_dir, tdata, known_tasks, known_branches, by_trial_dir, by_exp_slot, instruction_to_target
        )
        if not tid or not target_key:
            continue

        is_replay = any(k in exp_group.lower() for k in ("rejudge", "replay", "regrade"))
        trial_copy = {**tdata, "exp_group": exp_group, "is_replay": is_replay}
        if trial_copy["model_family"] in ("solver", "unknown"):
            hint_entry = by_trial_dir.get(str(trial_dir.resolve()))
            if hint_entry and hint_entry[3]:
                fam, clean_m = normalize_model(hint_entry[3], pricing)
                trial_copy["model_family"] = fam
                trial_copy["raw_model"] = clean_m
                if trial_copy.get("cost_usd") is None and trial_copy["total_tokens"] > 0:
                    _, rate = pricing.match(clean_m)
                    if rate is not None:
                        trial_copy["cost_usd"] = rate.cost_usd(
                            trial_copy["uncached_input_tokens"],
                            trial_copy["cache_read_tokens"],
                            0,
                            trial_copy["output_tokens"],
                        )
        if is_replay:
            replay_trials_count += 1

        total_scanned_trials += 1
        if trial_copy["is_clean"]:
            clean_scanned_trials += 1
        else:
            for c in trial_copy["hard_noise"]:
                global_noise_counter[c] += 1
        for c in trial_copy["soft_warnings"]:
            global_soft_counter[c] += 1

        if alias and target_key != "base":
            branch_aliases[target_key] = alias

        # 若某个历史运行分支的目录已不在 task-packages/branches/ 下，为其补一条只读占位记录以便完整观测。
        if target_key != "base" and target_key not in known_branches:
            known_branches[target_key] = {
                "branch_id": target_key,
                "task_id": tid,
                "task_title": (known_tasks.get(tid) or {}).get("title") or tid,
                "subset": (known_tasks.get(tid) or {}).get("subset") or "",
                "created_at": "",
                "parent_branch_id": None,
                "layer": "unknown",
                "changed_layers": [],
                "changed_dims": [],
                "single_layer_valid": True,
                "comparable_to_parent": True,
                "grading_compatibility": "A",
                "recipe": {},
                "acceptance": parse_acceptance(None),
            }

        grouped_trials[(tid, target_key, trial_copy["model_family"])].append(trial_copy)

        es = exp_stats.setdefault(
            exp_group,
            {
                "experiment": exp_group,
                "is_replay": is_replay,
                "total_trials": 0,
                "clean_trials": 0,
                "noisy_trials": 0,
                "scores": [],
                "cost_usd": 0.0,
                "total_tokens": 0,
                "models": set(),
                "latest_ts": 0,
            },
        )
        es["total_trials"] += 1
        es["models"].add(trial_copy["model_family"])
        es["latest_ts"] = max(es["latest_ts"], trial_copy.get("finished_at") or 0)
        if trial_copy["is_clean"] and trial_copy["reward"] is not None:
            es["clean_trials"] += 1
            es["scores"].append(float(trial_copy["reward"]))
            es["total_tokens"] += int(trial_copy["total_tokens"] or 0)
            if trial_copy.get("cost_usd") is not None:
                es["cost_usd"] += float(trial_copy["cost_usd"])
        else:
            es["noisy_trials"] += 1

    _CACHE.flush()

    # 找出本次快照中活跃的模型族列表（按有效试次数降序排列，保证主力评测模型排在最前）。
    model_counts: Counter[str] = Counter()
    for (_, _, mfam), tlist in grouped_trials.items():
        model_counts[mfam] += sum(1 for t in tlist if t["is_clean"])
    model_families = [m for m, _ in model_counts.most_common() if m != "unknown"]

    # 先汇总每道原题在各模型族下的 Clean Base 基准单元格。
    base_cells: dict[tuple[str, str], dict[str, Any]] = {}
    for (tid, target_key, mfam), tlist in grouped_trials.items():
        if target_key == "base":
            base_cells[(tid, mfam)] = _summarize_cell(tlist, min_k)

    # 逐个分支做同模型族 Base 配对、多模型交叉象限划分、Web 分层取证汇总与异常告警收集。
    branch_rows: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []

    # 漏斗计数器：N0 全部候选分支 -> N1 单分支单层合规 -> N2 双测验收通过 -> N3 已完成无噪配对评测 -> N4 单次掉分候选 -> N5 k>=min_k 复核确认困难分支。
    funnel = {
        "total_branches": 0,
        "single_layer_compliant": 0,
        "acceptance_passed": 0,
        "dual_acceptance_passed": 0,
        "evaluated_clean_paired": 0,
        "candidate_drop_k1": 0,
        "verified_drop_min_k": 0,
    }

    for bid, bmeta in sorted(known_branches.items()):
        if bmeta["layer"] == "base":
            continue
        tid = bmeta["task_id"]
        funnel["total_branches"] += 1
        if bmeta["single_layer_valid"]:
            funnel["single_layer_compliant"] += 1
        else:
            alerts.append({
                "severity": "error",
                "kind": "multi_layer_violation",
                "title": "违反单分支单层原则",
                "branch_id": bid,
                "task_id": tid,
                "detail": f"同时修改了多个环境层：{', '.join(bmeta['changed_layers'])}",
            })

        acc = bmeta["acceptance"]
        if acc["passed"] is True:
            funnel["acceptance_passed"] += 1
        if acc["status"] == "dual_passed":
            funnel["dual_acceptance_passed"] += 1
        elif acc["status"] == "failed":
            alerts.append({
                "severity": "error",
                "kind": "acceptance_failed",
                "title": "分支正反例验收未通过",
                "branch_id": bid,
                "task_id": tid,
                "detail": f"验收方式：{acc.get('method') or '未知'}",
            })

        per_model: dict[str, dict[str, Any]] = {}
        paired_models = 0
        dropping_models_k1 = 0
        dropping_models_verified = 0
        zero_max_models = 0
        inverted_models = 0
        retained_high_models = 0
        branch_noisy_runs = 0
        max_llm_spread = 0.0
        web_layer_merge: dict[str, list[float]] = defaultdict(list)
        judge_merge: dict[str, list[float]] = defaultdict(list)

        for mfam in model_families:
            tlist = grouped_trials.get((tid, bid, mfam))
            if not tlist:
                continue
            cell = _summarize_cell(tlist, min_k)
            branch_noisy_runs += cell["noisy_count"]
            max_llm_spread = max(max_llm_spread, cell["llm_judge_spread"])
            for lk, lv in cell["web_layers"].items():
                web_layer_merge[lk].append(lv)
            for jk, jv in cell["judge_means"].items():
                judge_merge[jk].append(jv)

            base_cell = base_cells.get((tid, mfam))
            base_mean = base_cell["mean_score"] if base_cell else None
            br_mean = cell["mean_score"]
            paired_drop = None
            retention = None
            common_retention = None
            added_pass_rate = None
            tool_ratio = None
            valid_drop_k1 = False
            valid_drop_verified = False

            if br_mean is not None and base_mean is not None:
                paired_models += 1
                paired_drop = round(br_mean - base_mean, 4)
                retention = round(br_mean / base_mean, 4) if base_mean > 1e-6 else None
                if cell["avg_tool_calls"] and base_cell and base_cell.get("avg_tool_calls"):
                    tool_ratio = round(cell["avg_tool_calls"] / max(1.0, base_cell["avg_tool_calls"]), 2)

                # 共有检查项保留率与新增检查项通过率（尤其针对 C 类扩容判分）。
                br_checks = cell.get("_check_rates") or {}
                ba_checks = (base_cell.get("_check_rates") if base_cell else None) or {}
                if br_checks and ba_checks:
                    common_ids = br_checks.keys() & ba_checks.keys()
                    added_ids = br_checks.keys() - ba_checks.keys()
                    if common_ids:
                        ba_sum = sum(ba_checks[k] for k in common_ids)
                        br_sum = sum(br_checks[k] for k in common_ids)
                        common_retention = round(br_sum / ba_sum, 4) if ba_sum > 1e-6 else None
                    if added_ids:
                        added_pass_rate = round(sum(br_checks[k] for k in added_ids) / len(added_ids), 4)

                # 经验 ②：有效掉分 = 零异常无噪试次且低于同模型 Base。
                if paired_drop < -1e-4:
                    valid_drop_k1 = True
                    dropping_models_k1 += 1
                    if cell["k"] >= min_k:
                        valid_drop_verified = True
                        dropping_models_verified += 1
                elif paired_drop > 0.05:
                    inverted_models += 1
                if retention is not None and retention >= 0.95:
                    retained_high_models += 1
                if cell["max_score"] is not None and cell["max_score"] <= 1e-6:
                    zero_max_models += 1

            cell_out = {k: v for k, v in cell.items() if k != "_check_rates"}
            cell_out.update({
                "base_mean": base_mean,
                "base_max": base_cell["max_score"] if base_cell else None,
                "base_pass_at_k": base_cell["pass_at_k"] if base_cell else None,
                "base_pass_hat_k": base_cell["pass_hat_k"] if base_cell else None,
                "base_k": base_cell["k"] if base_cell else 0,
                "base_avg_tokens": base_cell["avg_tokens"] if base_cell else None,
                "base_avg_tool_calls": base_cell["avg_tool_calls"] if base_cell else None,
                "paired_drop": paired_drop,
                "retention": retention,
                "common_retention": common_retention,
                "added_pass_rate": added_pass_rate,
                "tool_call_ratio": tool_ratio,
                "valid_drop_k1": valid_drop_k1,
                "valid_drop_verified": valid_drop_verified,
            })
            per_model[mfam] = cell_out

        has_clean_paired = paired_models > 0
        if bmeta["single_layer_valid"] and has_clean_paired:
            funnel["evaluated_clean_paired"] += 1
            if dropping_models_k1 > 0:
                funnel["candidate_drop_k1"] += 1
            if dropping_models_verified > 0:
                funnel["verified_drop_min_k"] += 1

        # 经验 ⑤：多模型交叉验证自动划分象限。
        if not per_model:
            quadrant = "unevaluated"
        elif not has_clean_paired:
            quadrant = "unpaired_or_noisy"
        elif paired_models >= 2 and zero_max_models == paired_models:
            quadrant = "cliff_zero"
            alerts.append({
                "severity": "warning",
                "kind": "cliff_zero",
                "title": "多模型全灭疑似死题",
                "branch_id": bid,
                "task_id": tid,
                "detail": f"{paired_models} 个模型族 Max 得分均为 0%，建议抽检环境与隐式契约",
            })
        elif paired_models >= 2 and dropping_models_k1 == paired_models:
            quadrant = "universal_hard" if dropping_models_verified > 0 else "pending_recheck"
        elif dropping_models_k1 >= 1 and retained_high_models >= 1:
            quadrant = "model_specific" if dropping_models_verified > 0 else "pending_recheck"
        elif dropping_models_k1 >= 1:
            quadrant = "universal_hard" if (paired_models == 1 and dropping_models_verified > 0) else "pending_recheck"
        elif inverted_models >= 1 and dropping_models_k1 == 0:
            quadrant = "inverted_gain"
            alerts.append({
                "severity": "warning",
                "kind": "inverted_gain",
                "title": "困难分支反常高于基线",
                "branch_id": bid,
                "task_id": tid,
                "detail": "分支均分高于同模型 Clean Base 超过 5pp，请核对 Base 噪声或题面反向提示",
            })
        else:
            quadrant = "saturated_easy"

        if max_llm_spread > 0.15:
            alerts.append({
                "severity": "warning",
                "kind": "judge_volatility",
                "title": "LLM 评审跨轮波动偏高",
                "branch_id": bid,
                "task_id": tid,
                "detail": f"同一分支不同试次间 LLM Judge 得分极差达 {max_llm_spread * 100:.1f}pp，已单列监控",
            })

        drops = [m["paired_drop"] for m in per_model.values() if m.get("paired_drop") is not None]
        retentions = [m["retention"] for m in per_model.values() if m.get("retention") is not None]
        means = [m["mean_score"] for m in per_model.values() if m.get("mean_score") is not None]
        tokens_list = [m["avg_tokens"] for m in per_model.values() if m.get("avg_tokens") is not None]
        tools_list = [m["avg_tool_calls"] for m in per_model.values() if m.get("avg_tool_calls") is not None]

        branch_rows.append({
            "branch_id": bid,
            "alias": branch_aliases.get(bid),
            "task_id": tid,
            "task_title": bmeta["task_title"],
            "subset": bmeta["subset"],
            "layer": bmeta["layer"],
            "layer_label": LAYER_LABELS.get(bmeta["layer"], bmeta["layer"]),
            "changed_layers": bmeta["changed_layers"],
            "changed_dims": bmeta["changed_dims"],
            "single_layer_valid": bmeta["single_layer_valid"],
            "grading_compatibility": bmeta["grading_compatibility"],
            "comparable_to_parent": bmeta["comparable_to_parent"],
            "acceptance": {
                "status": acc["status"],
                "passed": acc["passed"],
                "positive_ok": acc["positive_ok"],
                "negative_ok": acc["negative_ok"],
                "isolation_ok": acc["isolation_ok"],
            },
            "quadrant": quadrant,
            "paired_models": paired_models,
            "dropping_models_k1": dropping_models_k1,
            "dropping_models_verified": dropping_models_verified,
            "noisy_runs": branch_noisy_runs,
            "avg_mean_score": round(sum(means) / len(means), 4) if means else None,
            "avg_paired_drop": round(sum(drops) / len(drops), 4) if drops else None,
            "avg_retention": round(sum(retentions) / len(retentions), 4) if retentions else None,
            "avg_tokens": round(sum(tokens_list) / len(tokens_list), 1) if tokens_list else None,
            "avg_tool_calls": round(sum(tools_list) / len(tools_list), 1) if tools_list else None,
            "max_llm_judge_spread": max_llm_spread,
            "web_layers": {lk: round(sum(vals) / len(vals), 4) for lk, vals in web_layer_merge.items() if vals},
            "judge_means": {jk: round(sum(vals) / len(vals), 4) for jk, vals in judge_merge.items() if vals},
            "models": per_model,
        })

    # 若全局试次噪声比例高于 15%，置顶插入一条环境噪声熔断告警。
    if total_scanned_trials > 0:
        noisy_ratio = (total_scanned_trials - clean_scanned_trials) / total_scanned_trials
        if noisy_ratio >= 0.15:
            alerts.insert(
                0,
                {
                    "severity": "error",
                    "kind": "noise_spike",
                    "title": "环境/取证噪声率超过 15% 警戒线",
                    "branch_id": None,
                    "task_id": None,
                    "detail": f"共拦截 {total_scanned_trials - clean_scanned_trials}/{total_scanned_trials} ({noisy_ratio * 100:.1f}%) 条异常或噪声试次，已自动从有效掉分中剥离",
                },
            )

    # 按模型族汇总固定六维指标账本（仅在有配对 Base 的已测分支上等权聚合，与 PASS3_SUMMARY 口径一致）。
    model_ledgers: list[dict[str, Any]] = []
    for mfam in model_families:
        paired_entries = [
            r["models"][mfam]
            for r in branch_rows
            if r["single_layer_valid"] and mfam in r["models"] and r["models"][mfam].get("base_mean") is not None
        ]
        verified_entries = [e for e in paired_entries if e["k"] >= min_k]
        target_pool = verified_entries if verified_entries else paired_entries
        if not target_pool:
            continue

        n = len(target_pool)
        base_mean_avg = sum(e["base_mean"] for e in target_pool) / n
        br_mean_avg = sum(e["mean_score"] for e in target_pool) / n
        base_max_avg = sum(e["base_max"] for e in target_pool if e.get("base_max") is not None) / max(1, sum(1 for e in target_pool if e.get("base_max") is not None))
        br_max_avg = sum(e["max_score"] for e in target_pool) / n
        pass_at_k_rate = sum(1 for e in target_pool if e["pass_at_k"]) / n
        base_pass_at_k_rate = sum(1 for e in target_pool if e.get("base_pass_at_k")) / n
        pass_hat_k_rate = sum(1 for e in target_pool if e["pass_hat_k"]) / n
        base_pass_hat_k_rate = sum(1 for e in target_pool if e.get("base_pass_hat_k")) / n

        toks = [e["avg_tokens"] for e in target_pool if e.get("avg_tokens") is not None]
        outs = [e["avg_output_tokens"] for e in target_pool if e.get("avg_output_tokens") is not None]
        costs = [e["avg_cost_usd"] for e in target_pool if e.get("avg_cost_usd") is not None]
        tools = [e["avg_tool_calls"] for e in target_pool if e.get("avg_tool_calls") is not None]
        base_tools = [e["base_avg_tool_calls"] for e in target_pool if e.get("base_avg_tool_calls")]
        channels = sorted({ch for e in target_pool for ch in e.get("channels", [])})
        harnesses = sorted({h for e in target_pool for h in e.get("harnesses", [])})

        model_ledgers.append({
            "model_family": mfam,
            "channels": channels,
            "harnesses": harnesses,
            "paired_branch_count": len(paired_entries),
            "verified_branch_count": len(verified_entries),
            "pool_mode": f"k>={min_k}" if verified_entries else "k>=1",
            "base_mean": round(base_mean_avg, 4),
            "branch_mean": round(br_mean_avg, 4),
            "paired_drop": round(br_mean_avg - base_mean_avg, 4),
            "retention": round(br_mean_avg / base_mean_avg, 4) if base_mean_avg > 1e-6 else None,
            "base_max": round(base_max_avg, 4),
            "branch_max": round(br_max_avg, 4),
            "base_pass_at_k": round(base_pass_at_k_rate, 4),
            "branch_pass_at_k": round(pass_at_k_rate, 4),
            "base_pass_hat_k": round(base_pass_hat_k_rate, 4),
            "branch_pass_hat_k": round(pass_hat_k_rate, 4),
            "avg_tokens": round(sum(toks) / len(toks), 1) if toks else None,
            "avg_output_tokens": round(sum(outs) / len(outs), 1) if outs else None,
            "avg_cost_usd": round(sum(costs) / len(costs), 5) if costs else None,
            "avg_tool_calls": round(sum(tools) / len(tools), 1) if tools else None,
            "base_avg_tool_calls": round(sum(base_tools) / len(base_tools), 1) if base_tools else None,
        })

    # 按环境层汇总掉分分布（只按实际改动层 initial_state / interaction / feedback / agent 统计）。
    layer_summary = []
    for lk in (*LAYERS, "multi_layer"):
        lrows = [r for r in branch_rows if r["layer"] == lk]
        if not lrows and lk == "multi_layer":
            continue
        evaluated = [r for r in lrows if r["paired_models"] > 0]
        drops = [r["avg_paired_drop"] for r in evaluated if r["avg_paired_drop"] is not None]
        rets = [r["avg_retention"] for r in evaluated if r["avg_retention"] is not None]
        layer_summary.append({
            "layer": lk,
            "label": LAYER_LABELS.get(lk, "跨层混改（违规）" if lk == "multi_layer" else lk),
            "total_branches": len(lrows),
            "evaluated_branches": len(evaluated),
            "verified_drops": sum(1 for r in evaluated if r["dropping_models_verified"] > 0),
            "avg_paired_drop": round(sum(drops) / len(drops), 4) if drops else None,
            "avg_retention": round(sum(rets) / len(rets), 4) if rets else None,
        })

    # 整理批次时间线（最新在前）。
    experiments = []
    for es in sorted(exp_stats.values(), key=lambda x: x["latest_ts"], reverse=True):
        sc = es["scores"]
        experiments.append({
            "experiment": es["experiment"],
            "is_replay": es["is_replay"],
            "total_trials": es["total_trials"],
            "clean_trials": es["clean_trials"],
            "noisy_trials": es["noisy_trials"],
            "mean_score": round(sum(sc) / len(sc), 4) if sc else None,
            "total_tokens": es["total_tokens"],
            "cost_usd": round(es["cost_usd"], 4),
            "models": sorted(es["models"]),
            "latest_at": datetime.fromtimestamp(es["latest_ts"], timezone.utc).isoformat(timespec="seconds") if es["latest_ts"] else None,
        })

    # 排序分支主表：优先排已测出有效复核掉分的分支，再按平均配对降幅从大到小（即负得最多排前面）。
    def _row_sort_key(row: dict[str, Any]) -> tuple[int, int, float, str]:
        has_ver = 0 if row["dropping_models_verified"] > 0 else (1 if row["dropping_models_k1"] > 0 else (2 if row["paired_models"] > 0 else 3))
        drop_val = row["avg_paired_drop"] if row["avg_paired_drop"] is not None else 9.0
        return (has_ver, -row["paired_models"], drop_val, row["branch_id"])

    branch_rows.sort(key=_row_sort_key)

    noise_breakdown = [
        {"code": code, "label": NOISE_LABELS.get(code, code), "count": cnt, "severity": "hard"}
        for code, cnt in global_noise_counter.most_common()
    ] + [
        {"code": code, "label": NOISE_LABELS.get(code, code), "count": cnt, "severity": "soft"}
        for code, cnt in global_soft_counter.most_common()
    ]

    return {
        "schema": "observatory-v1",
        "benchmark": benchmark,
        "min_k": min_k,
        "experiment_filter": experiment_filter,
        "observed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "elapsed_ms": int((time.time() - t0) * 1000),
        "totals": {
            "tasks": len(known_tasks),
            "branches": funnel["total_branches"],
            "scanned_trials": total_scanned_trials,
            "clean_trials": clean_scanned_trials,
            "noisy_trials": total_scanned_trials - clean_scanned_trials,
            "replay_trials": replay_trials_count,
        },
        "funnel": funnel,
        "noise_breakdown": noise_breakdown,
        "layer_labels": LAYER_LABELS,
        "web_layer_labels": WEB_LAYER_LABELS,
        "layer_summary": layer_summary,
        "model_families": model_families,
        "model_ledgers": model_ledgers,
        "alerts": alerts[:60],
        "experiments": experiments,
        "branches": branch_rows,
    }


def get_branch_detail(benchmark: str, branch_id: str, *, min_k: int = 3, repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """返回单个分支的完整下钻详情：参数变更、正反例验收逐项报告、同题 Clean Base 对照与每次试次明细。"""
    snap = build_evolution_snapshot(benchmark, min_k=min_k, repo_root=repo_root)
    target = next((b for b in snap["branches"] if b["branch_id"] == branch_id), None)
    if target is None:
        raise KeyError(f"未找到分支：{branch_id}")

    bdir = repo_root / "benchmarks" / benchmark / "task-packages" / "branches" / branch_id
    bdoc = _safe_json(bdir / "branch.json") or {}
    acc_full = parse_acceptance(_safe_json(bdir / "acceptance.json"))
    return {
        "benchmark": benchmark,
        "min_k": min_k,
        "branch": target,
        "params": bdoc.get("params") or {},
        "recipe": bdoc.get("recipe") or {},
        "created_at": bdoc.get("created_at"),
        "parent_branch_id": bdoc.get("parent_branch_id"),
        "acceptance_detail": acc_full,
    }
