# LiveCodeBench 离线评分

在评测目录构建隐藏测试评分镜像。

```bash
cd benchmarks/livecodebench
../../runtime/bin/docker build --network none \
  -f lcb-evaluator.Dockerfile -t opencode-eval/lcb-evaluator:release-v6 .
```

回到项目根目录，把 `RUN_DIR` 设为本次 LiveCodeBench 的绝对运行目录。全量导出后可直接评分，子集在容器参数末尾加上 `--task-ids /exports/task-ids.json`。

```bash
./bench.sh export livecodebench "$RUN_DIR"
./runtime/bin/docker run --rm --network none --user "$(id -u):$(id -g)" \
  --mount "type=bind,src=$PWD/benchmarks/livecodebench/datasets/raw,dst=/data,readonly" \
  --mount "type=bind,src=$RUN_DIR/exports,dst=/exports" \
  opencode-eval/lcb-evaluator:release-v6 \
  --problems /data/problems.json --outputs /exports/submissions.json --output /exports/scores.json
```
