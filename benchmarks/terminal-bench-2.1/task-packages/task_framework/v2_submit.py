"""交阶段产物并等待评测进程发回回执。"""

from pathlib import Path
import json
import time
from uuid import uuid4


def main():
    exchange = Path("/logs/agent/v2-exchange")
    request = uuid4().hex
    pending = exchange / "pending.json"
    draft = exchange / f"{request}.tmp"
    draft.write_text(json.dumps({"request": request}))
    draft.replace(pending)
    reply = exchange / f"{request}.json"
    expires = time.monotonic() + 240
    while not reply.is_file():
        if time.monotonic() >= expires:
            print("No stage receipt within 240 seconds. Check the submission status.")
            return 1
        time.sleep(0.25)
    result = json.loads(reply.read_text())
    print(result["message"])
    return 0 if result["accepted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
