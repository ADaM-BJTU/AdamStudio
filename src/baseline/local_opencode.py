"""Install the project-pinned OpenCode binary in each native trial."""
import shlex
from pathlib import Path
from .core import read_json

ROOT = Path(__file__).resolve().parents[2]
BIN = ROOT / "runtime/opencode"


def opencode_version():
    return read_json(ROOT / "configs/sources.lock.json")["runtimes"]["opencode"]


async def install_opencode(environment, version, *, writable_bin="/usr/local/bin"):
    # Alpine images need the musl build. Both binaries come from runtime/opencode.
    libc = await environment.exec("test -f /etc/alpine-release || ldd --version 2>&1 | grep -qi musl")
    use_musl = libc.return_code == 0
    binary = BIN / ("opencode-x64-musl" if use_musl else "opencode-x64")
    target = "/tmp/ocbench-opencode"
    await environment.upload_file(binary, target)
    if use_musl and (await environment.exec(f"ldd {target} >/dev/null 2>&1")).return_code:
        # Minimal Alpine images omit the C++ runtime needed by the v2 musl build.
        for library in ("libgcc_s.so.1", "libstdc++.so.6"):
            await environment.upload_file(BIN / "musl-lib" / library, f"/tmp/{library}")
            result = await environment.exec(f"install -Dm 755 /tmp/{library} /usr/local/lib/{library}")
            if result.return_code:
                raise RuntimeError(f"Could not install OpenCode dependency: {library}")
    result = await environment.exec(
        f"install -m 755 {target} {writable_bin}/opencode && "
        f"test \"$({writable_bin}/opencode --version)\" = {shlex.quote('opencode v' + version)}"
    )
    if result.return_code:
        raise RuntimeError("Could not install project OpenCode: " + (result.stderr or result.stdout or ""))


def use_benchflow_binary(version):
    from dataclasses import replace
    from benchflow import rollout_planes
    from benchflow.agents.registry import AGENTS

    # 仅在当前 SkillsBench 进程替换 OpenCode 的安装。BenchFlow 负责 ACP 会话和 Skill 部署。
    native_install = rollout_planes.install_agent
    # BenchFlow uses this entry for ACP launch and runtime setup.
    local_config = replace(AGENTS["opencode"], install_cmd="", launch_cmd="/usr/local/bin/opencode acp")
    AGENTS["opencode"] = local_config

    async def install(env, agent, rollout_dir, *, sandbox_setup_timeout=120):
        if agent.split()[0] == "opencode":
            await install_opencode(env, version)
            return local_config
        return await native_install(env, agent, rollout_dir, sandbox_setup_timeout=sandbox_setup_timeout)

    rollout_planes.install_agent = install
