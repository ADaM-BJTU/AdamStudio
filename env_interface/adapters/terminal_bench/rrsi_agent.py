"""RRSI · Terminus-2 在 Terminal-Bench 上的宿主机智能体：在 Terminus-2 之上加一步，会话开始前把公开输入送进容器。

运行位置：Harbor 在宿主机上导入本类（job-config.json 的 agents[0].import_path，由 harnesses/rrsi/launch.py 的 agent_config() 生成）。
解题逻辑来自 harnesses/rrsi/profile.py 登记过的快照里的 harbor_terminus2.AgentHarness：
快照按 commit 存放，运行记录的 snapshot 字段记下用的是哪一个；没有登记过的版本不参与运行。

Harbor 只调用智能体的 setup()。
ACP 智能体（codex_acp.py）走 Harbor 的 InstalledAgent.setup()，它再去调 install()，
  PackageInputs 于是在 install() 里上传公开输入；Terminus-2 直接继承 Harbor 的 BaseAgent，没有 install 阶段，
  所以本类把上传公开输入挂在自己的 setup() 里。
"""
from harbor_terminus2 import AgentHarness
from task_framework.acp_agent import PackageInputs


class PackageRRSI(PackageInputs, AgentHarness):
    """任务包的 RRSI 智能体：PackageInputs 提供公开输入的上传与环境探测，AgentHarness（快照里的包）负责解题。"""
    async def setup(self, environment):
        """会话开始前的准备：先做 Terminus-2 自己的 setup，再把公开输入上传进容器并运行环境探测。

        PackageInputs.prepare_inputs() 按 job-config.json 里的 input_uploads 上传，
          探测命令的输出写进 agent/package-inputs.txt；探测命令失败时抛 RuntimeError，这次试次以错误结束。
        """
        # Terminus-2 的 setup() 只启动容器里的 tmux 会话和终端录制；与 ACP 智能体不同，它没有 install 阶段。
        await super().setup(environment)
        await self.prepare_inputs(environment)
