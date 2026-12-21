"""Register the project OpenCode with the official benchmark CLI applications."""
import sys

from .local_opencode import ROOT, opencode_version, use_benchflow_binary


def harbor():
    from harbor.agents.factory import AgentFactory
    from harbor.cli.main import app
    from harbor.models.agent.name import AgentName

    # Harbor continues to own its CLI, tasks, environments, and non-OpenCode agents.
    AgentFactory._AGENT_MAP[AgentName.OPENCODE] = "baseline.harbor_opencode:LocalOpenCode"
    app(prog_name="harbor")


def skillsbench():
    from benchflow.cli.main import app

    use_benchflow_binary(opencode_version())
    app(prog_name="bench")


def jobbench():
    from jobbench_harbor.evaluate import main

    # The official evaluator uses this executable for its isolated Harbor child.
    raise SystemExit(main(sys.argv[1:], harbor_executable=ROOT / "scripts/harbor-native.sh"))


if __name__ == "__main__":
    entry = sys.argv.pop(1)
    {"harbor": harbor, "skillsbench": skillsbench, "jobbench": jobbench}[entry]()

