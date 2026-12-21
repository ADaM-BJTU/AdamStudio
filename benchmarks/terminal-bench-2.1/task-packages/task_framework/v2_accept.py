"""容器验收专用，按两轮输入运行参考实现并保存快照。"""
import json
from pathlib import Path
import shutil
import subprocess


def main():
    private = Path("/tests/v2-private")
    config = json.loads((private / "stage.json").read_text())
    reference = private / "reference.sh"
    history = Path("/app/.v2-submitted")
    subprocess.run(["bash", "-e", reference, "1"], check=True)
    if not config["interactive"]:
        return
    for number in (1, 2):
        destination = history / str(number)
        destination.mkdir(parents=True, exist_ok=True)
        if number == 2:
            for update in config["updates"]:
                shutil.copytree(private / "updates" / update["source"], update["target"], dirs_exist_ok=True)
            subprocess.run(["bash", "-e", reference, "2"], check=True)
        for path in map(Path, config["outputs"]):
            source = config.get("stage_two_inputs", {}).get(str(path), path) if number == 2 else path
            shutil.copyfile(source, destination / path.name)
    (history / "completed").write_text("2")


if __name__ == "__main__":
    main()
