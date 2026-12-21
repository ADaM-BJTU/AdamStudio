"""准备公开的任务包输入，再由 Harbor ACP 运行题目。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from tb21_acp.agent import LocalSourceACP
from tb21_acp.deepseek_agent import DeepSeekACP
from .v2_stage import StageExchange


class PackageInputs:
    """两个 ACP 适配共用分支输入上传和环境探测。"""
    def __init__(self, *args, input_uploads, environment_probe='', v2_stage=None, **kwargs):
        """保存 source/target 上传列表及探测命令，其余参数交给现有 ACP 类。"""
        self.input_uploads = input_uploads
        self.environment_probe = environment_probe
        self.v2_stage = v2_stage
        super().__init__(*args, **kwargs)

    async def install(self, environment):
        """完成公共 ACP 安装后准备本题输入，探测输出保存为 package-inputs.txt。"""
        await super().install(environment)
        await self.prepare_inputs(environment)

    async def prepare_inputs(self, environment):
        # 此处仅按清单上传公开输入；tests/ 评分材料由 Harbor 在评分阶段上传。
        for item in self.input_uploads:
            await environment.upload_dir(Path(item['source']), item['target'])
        if self.environment_probe:
            result = await environment.exec(self.environment_probe)
            (self.logs_dir / 'package-inputs.txt').write_text((result.stdout or '') + (result.stderr or ''))
            if result.return_code:
                raise RuntimeError('任务镜像检查失败，见 package-inputs.txt')

    async def run(self, instruction, environment, context):
        """V2 交互分支保留同一个 ACP 会话，由宿主机处理阶段请求。"""
        parent = super().run
        if not self.v2_stage:
            return await parent(instruction, environment, context)
        # Harbor 向容器公开 agent 日志目录。提交快照留在宿主侧的任务目录中。
        with TemporaryDirectory(prefix=".v2-", dir=Path(self.v2_stage["private"]).parents[1]) as folder:
            exchange = StageExchange(environment, self.v2_stage, Path(folder))
            try:
                return await exchange.run(lambda: parent(instruction, environment, context))
            finally:
                # Keep host receipts outside the agent's writable log mount.
                (self.logs_dir.parent / 'stage-receipts.json').write_text(exchange.receipts_json())


class PackageACP(PackageInputs, LocalSourceACP):
    """使用 OpenCode2 继续处理切换前已经排队的任务。"""


class PackageDeepSeekACP(PackageInputs, DeepSeekACP):
    """使用 DeepSeek Harness 执行新提交的任务包。"""
