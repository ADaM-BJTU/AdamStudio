"""Create a benchmark-local copy of Harbor's native ACP client runner."""
import os
from pathlib import Path


def build_runner(source_path, destination, limit=16 * 1024 * 1024, *, model_via_env=False, model_env="DSH_MODEL"):
    """Set only asyncio's per-line reader limit in the uploaded runner copy."""
    source_path = Path(source_path)
    destination = Path(destination)
    source = source_path.read_text()
    needle = 'transport_kwargs={"stderr": None},'
    replacement = (
        'transport_kwargs={"stderr": None, "limit": int('
        'os.environ.get("TB21_ACP_MESSAGE_LIMIT", str(' + str(int(limit)) + ')))},'
    )
    if source.count(needle) != 1:
        raise RuntimeError("Harbor ACP runner call site changed; review this local patch")
    source = source.replace(needle, replacement, 1)
    if model_via_env:
        # 适配器在启动时配置模型，保留 requested_model 供轨迹记录。
        switch = "            if requested_model:\n"
        if source.count(switch) != 1:
            raise RuntimeError("无法定位 Harbor ACP 模型切换代码")
        source = source.replace(
            switch, f"            if requested_model and not os.environ.get({model_env!r}):\n", 1,
        )
    # Keep the copied runner executable as a standalone Harbor CLI script.
    destination.write_text(source)
    return destination
