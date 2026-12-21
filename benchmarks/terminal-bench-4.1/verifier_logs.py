"""让 Harbor 的独立 Docker 评分器安全处理 root 目录评分脚本。"""

from pathlib import Path, PurePosixPath
from shlex import quote
from stat import S_IMODE
from unittest.mock import patch

from harbor.environments.docker.docker import DockerEnvironment
from harbor.models.trial.paths import EnvironmentPaths
from harbor.utils.scripts import build_execution_command
from harbor.verifier.verifier import Verifier


class RootOwnedLogsVerifier(Verifier):
    """在评分脚本运行期间允许 root 管理日志目录，结束后恢复宿主机可读权限。"""

    def __init__(self, *, separate, **kwargs):
        super().__init__(skip_tests_upload=separate, **kwargs)

    async def verify(self):
        env = self.environment
        if not self._skip_tests_upload or not isinstance(env, DockerEnvironment):
            return await super().verify()

        env_paths = EnvironmentPaths.for_os(env.os)
        directory = env_paths.verifier_dir
        if not isinstance(directory, PurePosixPath):
            return await super().verify()

        _, tests_dir, test_path = self._resolve_tests()
        stdout = directory / self.trial_paths.test_stdout_path.relative_to(
            self.trial_paths.verifier_dir
        ).as_posix()
        test_command = build_execution_command(
            str(env_paths.tests_dir / test_path.relative_to(tests_dir).as_posix()),
            stdout_path=str(stdout),
            task_os=env.os,
        )
        host_stat = self.trial_paths.verifier_dir.stat()
        logs = quote(str(directory))
        exec_in_container = env.exec

        async def exec_with_log_owner(command, **kwargs):
            if command != test_command:
                return await exec_in_container(command, **kwargs)

            # 评分脚本可能在运行中把目录改成 root:root 700，
            # 评分文件写完后 Harbor 仍需从宿主机读取它。
            changed = await exec_in_container(f"chown 0:0 {logs}", user="root")
            if changed.return_code:
                raise RuntimeError(f"无法设置评分日志目录属主: {changed.stderr}")
            try:
                return await exec_in_container(command, **kwargs)
            finally:
                restored = await exec_in_container(
                    f"chown {host_stat.st_uid}:{host_stat.st_gid} {logs}"
                    f" && chmod {S_IMODE(host_stat.st_mode):o} {logs}"
                    f" && find {logs} -maxdepth 1 -type f -exec chmod a+rw {{}} +",
                    user="root",
                )
                if restored.return_code:
                    raise RuntimeError(f"无法恢复评分日志目录权限: {restored.stderr}")

        with patch.object(env, "exec", exec_with_log_owner):
            return await super().verify()
