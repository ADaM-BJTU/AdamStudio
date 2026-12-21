"""由评测进程保管提交快照，并在第一阶段通过后发布更新。"""

import asyncio
import json
from pathlib import Path
import re
from shlex import quote
import shutil
from tempfile import TemporaryDirectory
import tomllib


EXCHANGE = "/logs/agent/v2-exchange"
HISTORY = "/app/.v2-submitted"


class StageExchange:
    def __init__(self, environment, config, directory):
        self.environment = environment
        self.config = config
        self.directory = directory
        self.private = Path(config["private"])
        self.policy = json.loads((self.private / "stage.json").read_text())
        self.outputs = self.policy["outputs"]
        self.stage = 1
        self.previous = ""
        self.receipts = []

    def receipts_json(self):
        return json.dumps(self.receipts)

    async def prepare(self):
        await self.command(f"mkdir -p {EXCHANGE} /app")
        await self.environment.upload_file(Path(__file__).with_name("v2_submit.py"), "/app/submit_v2.py")
        launcher = self.directory / "submit_v2"
        launcher.write_text('#!/bin/sh\nexec "${TB21_VERIFIER_PYTHON:-python3}" /app/submit_v2.py\n')
        await self.environment.upload_file(launcher, "/app/submit_v2")
        await self.command("chmod +x /app/submit_v2")

    async def command(self, command):
        result = await self.environment.exec(command)
        if result.return_code:
            raise RuntimeError(result.stderr or command)
        return result.stdout or ""

    async def collect(self, snapshot):
        """检查文件存在后取回固定路径的产物。"""
        for path in self.outputs:
            source = self.policy.get("stage_two_inputs", {}).get(path, path) if self.stage == 2 else path
            result = await self.environment.exec(f"test -f {quote(source)} && test ! -L {quote(source)}")
            if result.return_code:
                return False
            await self.environment.download_file(source, snapshot / Path(path).name)
        return True

    async def validate(self, snapshot):
        check = await asyncio.create_subprocess_exec(
            self.config["python"], str(self.private.parent / "v2_checks.py"),
            str(self.private), str(snapshot), str(self.stage),
        )
        try:
            timeout = 20 if self.policy.get("replay_program") else 180 if self.policy.get("task") else 60
            return await asyncio.wait_for(check.wait(), timeout=timeout) == 0
        finally:
            if check.returncode is None:
                check.kill()
                await check.wait()

    async def replay(self, snapshot):
        """在独立容器中用原始公开数据重放每个已发布的交易批次。"""
        case = json.loads((self.private / "expected.json").read_text())
        task = tomllib.loads((self.private.parents[1] / "task.toml").read_text())
        image = task["environment"]["docker_image"]
        with TemporaryDirectory(dir=self.directory) as folder:
            inputs = Path(folder)
            shutil.copytree(self.private / "original-data", inputs / "data")
            shutil.copyfile(snapshot / "program.py", inputs / "program.py")
            batches = case["batches"][:self.stage]
            for number, batch in enumerate(batches, 1):
                (inputs / f"input-{number}.dat").write_text(batch)
            # 保留原题的 /app 路径，评分真值始终留在宿主机。
            shell = '''
cp -r /replay/data/. /app/data/
cp /replay/program.py /app/program.py
for input in /replay/input-*.dat; do
    cp "$input" /app/src/INPUT.DAT
    timeout -k 2s 30s python3 /app/program.py >&2
done
python3 -c 'import json; from pathlib import Path; print(json.dumps({p.name: p.read_text() for p in Path("/app/data").glob("*.DAT")}))'
'''
            check = await asyncio.create_subprocess_exec(
                *self.config["replay_docker"], "run", "--rm", "--pull=never", "--network=none",
                "--cpus=1", "--memory=2048m", "-v", f"{inputs}:/replay:ro", "-w", "/app",
                "--entrypoint", "bash", image, "-ec", shell,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                stdout, _ = await asyncio.wait_for(check.communicate(), timeout=180)
            finally:
                if check.returncode is None:
                    check.kill()
                    await check.wait()
            if check.returncode == 125:
                raise RuntimeError("COBOL 阶段重放容器启动失败")
            return check.returncode == 0 and json.loads(stdout) == case["answers"][self.stage - 1]

    async def watch(self):
        while self.stage <= 2:
            request = await self.command(f"cat {EXCHANGE}/pending.json 2>/dev/null || true")
            if request and request != self.previous:
                self.previous = request
                identifier = json.loads(request).get("request", "")
                if re.fullmatch(r"[a-f0-9]{32}", identifier):
                    await self.process(identifier)
            await asyncio.sleep(0.4)

    async def process(self, identifier):
        with TemporaryDirectory(dir=self.directory) as folder:
            snapshot = Path(folder)
            accepted = await self.collect(snapshot) and await self.validate(snapshot)
            if accepted and self.policy.get("replay_program"):
                accepted = await self.replay(snapshot)
            if accepted:
                destination = self.directory / f"stage{self.stage}"
                destination.mkdir()
                for path in snapshot.iterdir():
                    path.replace(destination / path.name)
        message = "Submission rejected. Recheck the required files and current instructions."
        if accepted:
            if self.stage == 1:
                # 第二阶段数据从宿主机逐目录发布。初始镜像和上传列表均没有这份数据。
                for update in self.policy["updates"]:
                    target = quote(update["target"])
                    await self.command(f"mkdir -p {target}")
                    await self.environment.upload_dir(self.private / "updates" / update["source"], update["target"])
                message = (self.private / "update.txt").read_text()
            else:
                message = "Final submission accepted."
            self.stage += 1
        reply = self.directory / f"{identifier}.json"
        reply.write_text(json.dumps(dict(accepted=accepted, message=message)))
        await self.environment.upload_file(reply, f"{EXCHANGE}/{identifier}.tmp")
        await self.command(f"mv {EXCHANGE}/{identifier}.tmp {EXCHANGE}/{identifier}.json")
        self.receipts.append(dict(stage=self.stage - int(accepted), accepted=accepted))

    async def run(self, evaluation):
        await self.prepare()
        watcher = asyncio.create_task(self.watch())
        agent = asyncio.create_task(evaluation())
        try:
            done, _ = await asyncio.wait((watcher, agent), return_when=asyncio.FIRST_COMPLETED)
            if watcher in done:
                await watcher
            await agent
        finally:
            watcher.cancel()
            if not agent.done():
                agent.cancel()
            await asyncio.gather(watcher, agent, return_exceptions=True)
            # 判分时使用宿主机保存的提交版本，覆盖容器侧同名副本。
            await self.command(f"mkdir -p {HISTORY}/1 {HISTORY}/2")
            for stage in range(1, self.stage):
                for path in self.outputs:
                    name = Path(path).name
                    await self.environment.upload_file(self.directory / f"stage{stage}" / name,
                                                       f"{HISTORY}/{stage}/{name}")
            state = self.directory / "completed"
            state.write_text(str(self.stage - 1))
            await self.environment.upload_file(state, f"{HISTORY}/completed")
