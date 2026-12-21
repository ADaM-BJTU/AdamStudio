"""评测运行监控与协同进化观测台：读取各评测的原生输出与题包分支，汇总通过率、配额、噪声漏斗与六维指标。
不参与运行本身。

- progress.py：扫描 benchmarks/<评测>/output/，为每个运行算出状态和逐题进度，snapshot() 汇总成一份快照；main() 是入口。
  评测中心的批次（output/batches/<批次>/ 下的 plan.json 与 case 文件）所有评测通用，没登记在 configs/benchmarks.json 里的评测也按批次发现。
- trace.py：读单个试次的结构化记录（result.json、OpenCode 事件流、pytest 末行），只产出计数、阶段和诊断码。
- quota.py：向模型服务商的用量接口查询 Coding Plan 配额，结果随快照一起发布。
- evolution.py：汇总题包分支的改动层、正反例双测验收、6 类环境/取证噪声剥离、Web 四层独立取证及跨模型六维指标。
- server.py：协同进化全自动观测台的只读 HTTP 接口与前端静态页（monitor/web/）托管入口。

只读：除了 runtime/progress/ 下的配额缓存与 cache/monitor/ 下的增量解析缓存，不写任何文件；不启动、不停止、不修改任何评测。
"""
