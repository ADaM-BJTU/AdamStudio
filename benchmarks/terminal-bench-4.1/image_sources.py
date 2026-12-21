"""为 4.1 的任务镜像和评分镜像复用同一组仓库替换规则。"""

import argparse
import json
import functools
import time
from pathlib import Path
import subprocess

from filelock import FileLock
from harbor.environments.docker.docker import DockerEnvironment


BENCH = Path(__file__).resolve().parent


def ensure_image(image):
    """例：缺少 ghcr.io 镜像时，从配置中的镜像站拉取同一版本。"""
    settings = json.loads((BENCH / "configs/image-sources.json").read_text())
    cache = BENCH / "output/image-pull"
    cache.mkdir(parents=True, exist_ok=True)
    # 多个评测同时缺镜像时，按镜像串行补拉，避免重复占用带宽。
    with FileLock(str(cache / "runtime-pull.lock")):
        inspect = subprocess.run(
            ["docker", "image", "inspect", image],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            timeout=30,
        )
        if inspect.returncode == 0:
            return image
        if "No such image" not in inspect.stderr:
            raise RuntimeError(inspect.stderr.strip())

        registry, separator, name = image.partition("/")
        if not separator or not ("." in registry or ":" in registry):
            registry = "docker.io"
            name = image if "/" in image else f"library/{image}"
        candidates = [
            f"{mirror.rstrip('/')}/{name}"
            for mirror in settings["registries"].get(registry, [])
        ]
        # Docker Hub 的原地址同样经过专用引擎的 registry-mirrors。
        candidates.append(image)
        errors = []
        with (cache / "runtime-pull.log").open("a") as log:
            for candidate in candidates:
                print(f"PULL image={image} source={candidate}", file=log, flush=True)
                try:
                    result = subprocess.run(
                        ["docker", "pull", candidate], stdout=log,
                        stderr=subprocess.STDOUT,
                        timeout=settings["pull_timeout_seconds"],
                    )
                except subprocess.TimeoutExpired:
                    errors.append(f"{candidate}: timeout")
                    continue
                if result.returncode == 0:
                    print(f"READY image={image} source={candidate}", file=log, flush=True)
                    return candidate
                errors.append(f"{candidate}: exit={result.returncode}")
        raise RuntimeError("镜像下载失败 " + "; ".join(errors))


class MirrorDockerEnvironment(DockerEnvironment):
    """沿用 Harbor Docker 环境，仅在缺少镜像时选择下载仓库。"""

    @staticmethod
    @functools.cache
    def _egress_control_kernel_support():
        """离线评分前复查 Docker 探针，运行失败与内核缺少能力分别报告。"""
        ensure_image(DockerEnvironment._EGRESS_CONTROL_KERNEL_PROBE_IMAGE)
        command = [
            "docker", "run", "--rm",
            DockerEnvironment._EGRESS_CONTROL_KERNEL_PROBE_IMAGE,
            "sh", "-c", DockerEnvironment._EGRESS_CONTROL_KERNEL_PROBE_SCRIPT,
        ]
        failure = ""
        for attempt in range(3):
            try:
                result = subprocess.run(
                    command, capture_output=True, text=True, timeout=30,
                )
            except subprocess.TimeoutExpired:
                failure = "Docker network probe timed out"
            else:
                if result.returncode in (0, 1):
                    return result.returncode == 0
                failure = result.stderr.strip()
            if attempt < 2:
                time.sleep(2)
        raise RuntimeError(f"Docker 网络能力探测运行失败: {failure}")

    def __init__(self, *args, task_env_config, **kwargs):
        if task_env_config.docker_image:
            resolved = ensure_image(task_env_config.docker_image)
            task_env_config = task_env_config.model_copy(update={"docker_image": resolved})
        super().__init__(*args, task_env_config=task_env_config, **kwargs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", nargs="+")
    args = parser.parse_args()
    for reference in args.images:
        print(ensure_image(reference), flush=True)
