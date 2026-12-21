# Native evaluator runs generated programs inside an isolated container.
FROM python:3.12-slim-bookworm
# 复用 setup-linux.sh 安装的 Linux Python 3.12 评分依赖，避免在构建容器内重新下载。
COPY .venv-score/lib/python3.12/site-packages/ /opt/lcb-deps/
WORKDIR /suite
COPY upstream/ /suite/upstream/
COPY score_lcb.py /suite/score_lcb.py
ENV PYTHONPATH=/opt/lcb-deps HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1
ENTRYPOINT ["python", "/suite/score_lcb.py"]

