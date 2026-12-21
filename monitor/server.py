"""协同进化全自动观测台只读 HTTP 服务：提供评测概览、四层观测快照与单分支取证详情接口，并托管前端静态页面。

本模块只读不写（除 cache/monitor/ 下的增量解析缓存），不启动、不停止、不修改任何评测或题包。
代码里不写死任何评测名、执行框架名或模型名，所有可选项均来自 env_interface 与 configs/pricing.yaml 的声明。

接口布局：
- GET  /api/overview                                    已注册评测清单（题数、分支数）与当前活跃运行摘要
- GET  /api/evolution?benchmark=<id>&min_k=3&experiment= 四层观测快照（漏斗、6 类噪声、环境层×模型矩阵、六维账本、Web 分层取证、告警）
- GET  /api/branch?benchmark=<id>&branch_id=<id>&min_k=3 单个分支的参数变更、正反例双测验收明细与逐试次记录
- POST /api/refresh                                     清空增量缓存并强制重扫磁盘最新输出
- GET  /                                                托管 monitor/web/ 下的前端单页应用
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from env_interface.protocol import InterfaceError
from monitor.evolution import (
    REPO_ROOT,
    build_evolution_snapshot,
    clear_observatory_cache,
    get_branch_detail,
    list_registered_benchmarks,
)
from monitor.progress import snapshot as progress_snapshot

WEB_DIR = Path(__file__).resolve().parent / "web"

app = FastAPI(title="AdamHarness 协同进化观测台", docs_url=None, redoc_url=None)


def _pick_default_benchmark(benchmarks: list[dict[str, Any]]) -> str:
    """在未指定评测时选默认打开的评测：优先选既有分支又有输出目录、且分支数最多的评测，否则取第一项。

    例：列表含分支数 145 且有输出的评测时默认打开它；全部都没有分支时返回列表首项。
    """
    if not benchmarks:
        return ""
    with_both = [b for b in benchmarks if b.get("branch_count", 0) > 0 and b.get("has_output")]
    if with_both:
        # 优先打开近期活跃、同时具备多模型与多赛道数据的评测；按分支存在性与输出活跃度选。
        for b in with_both:
            out_dir = REPO_ROOT / "benchmarks" / b["benchmark"] / "output"
            if any(out_dir.glob("*pass3*")) or any(out_dir.glob("batches/*")):
                if b["branch_count"] >= 50:
                    return b["benchmark"]
        return with_both[0]["benchmark"]
    return benchmarks[0]["benchmark"]


@app.get("/api/overview")
def api_overview() -> dict[str, Any]:
    """返回已注册评测清单、推荐默认评测与当前正在运行的作业概况（不发起外部配额网络请求）。

    例：GET /api/overview -> {'benchmarks': [...], 'default_benchmark': '...', 'active_runs': [...]}。
    """
    benchmarks = list_registered_benchmarks(REPO_ROOT)
    active_runs: list[dict[str, Any]] = []
    try:
        prog = progress_snapshot(REPO_ROOT, with_quotas=False)
        for run in prog.get("runs") or []:
            if run.get("state") == "running" or (run.get("active") or 0) > 0:
                active_runs.append({
                    "id": run.get("id"),
                    "benchmark": run.get("benchmark"),
                    "label": run.get("label"),
                    "model": run.get("model"),
                    "done": run.get("done"),
                    "total": run.get("total"),
                    "active": run.get("active"),
                    "errors": run.get("errors"),
                })
    except Exception:
        active_runs = []

    return {
        "benchmarks": benchmarks,
        "default_benchmark": _pick_default_benchmark(benchmarks),
        "active_runs": active_runs,
    }


@app.get("/api/evolution")
def api_evolution(
    benchmark: str = Query(..., min_length=1, description="评测标识"),
    min_k: int = Query(3, ge=1, le=20, description="复核确认与 Pass^k 的最少无噪试次数"),
    experiment: str | None = Query(None, description="可选限定 output/ 下的单个实验或批次目录"),
) -> Any:
    """返回指定评测的完整协同进化观测快照；评测未注册时返回 404。"""
    try:
        return build_evolution_snapshot(
            benchmark,
            min_k=min_k,
            experiment_filter=experiment or None,
            repo_root=REPO_ROOT,
        )
    except InterfaceError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)


@app.get("/api/branch")
def api_branch_detail(
    benchmark: str = Query(..., min_length=1, description="评测标识"),
    branch_id: str = Query(..., min_length=1, description="分支标识"),
    min_k: int = Query(3, ge=1, le=20, description="复核确认的最少无噪试次数"),
) -> Any:
    """返回指定分支的参数修改、双测验收检查明细与逐试次指标；分支不存在时返回 404。"""
    try:
        return get_branch_detail(benchmark, branch_id, min_k=min_k, repo_root=REPO_ROOT)
    except (InterfaceError, KeyError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)


@app.post("/api/refresh")
def api_refresh() -> dict[str, Any]:
    """清空试次增量解析缓存，下次查询时从磁盘重新读取全部试次。"""
    clear_observatory_cache()
    return {"ok": True}


@app.get("/")
def serve_index() -> Any:
    """返回观测前端主页 index.html。"""
    index_file = WEB_DIR / "index.html"
    if not index_file.is_file():
        return JSONResponse({"error": "前端静态文件尚未就绪"}, status_code=503)
    return FileResponse(index_file)


if WEB_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")
