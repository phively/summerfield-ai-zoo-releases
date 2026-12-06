"""Verify the frozen estimate panel and prepare anonymous answers for scoring."""
import hashlib
import json
from pathlib import Path
import random
import shlex
import subprocess
import sys

PACKAGES = {
    "old": ("6b87f5877af9dfb5cf6c072d0024314eb87197ef", "d752d31bd76f7967e759c49e0220b720337cc16315efcb0caeff2c886a28519d"),
    "new": ("b1c0141da43094f4153dd894c8bba00c13e69e62", "8f3e209297dd8d01e7f08ca3ca27c34919b2f57435c409b200efa2192162c3b4"),
}
PROMPTS = {
    "A": "4d7f2e29441869a3c885f9005323f631b98976c5b0ee7f7e37afc6f0653b7afd",
    "B": "18e8d55dca8da9e9757050cbb64c1f03473d8f67c67bd1e67a66cec835e3c0bd",
    "C": "b769f4963e56b8d572c698d333901c7bd992565d7f4529eabe901619879b1998",
    "D": "f92fd56ddae5b33137786299d6af61eaf9776ebf9bae342e1bcf20f7008e6bcf",
}
REQUIRED = {"SKILL.md", "references/project-costs.md"}
ALLOWED = REQUIRED | {"references/pricing-and-allocation.md"}
PREFIX = "package/skills/personal-shopper/"


def verify(run):
    _, task, arm = run.name.split("-")
    rev, digest = PACKAGES[arm]
    receipt = json.loads((run / "receipt.json").read_text())
    prompt = receipt["command"][-1]
    if (receipt["exit_code"] or receipt["rev"] != rev or receipt["package_hash"] != "sha256:" + digest
            or hashlib.sha256(prompt.encode()).hexdigest() != PROMPTS[task]
            or receipt["prompt_hash"] != PROMPTS[task]):
        raise ValueError(f"{run.name}: revision, package, prompt, or exit status differs")
    events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
    if events[-1]["type"] != "turn.completed":
        raise ValueError(f"{run.name}: incomplete turn")
    seen = set()
    messages = []
    for event in events:
        if event["type"] != "item.completed":
            continue
        item = event["item"]
        if item["type"] == "agent_message":
            messages.append(item["text"])
            continue
        if item["type"] == "error" and item["message"].startswith("Under-development features enabled: skip_host_skill_discovery."):
            continue
        if item["type"] == "reasoning":
            continue
        if item["type"] != "command_execution" or item["exit_code"] != 0:
            raise ValueError(f"{run.name}: unexpected operation")
        wrapper = shlex.split(item["command"])
        if len(wrapper) != 3 or wrapper[:2] != ["/bin/bash", "-lc"]:
            raise ValueError(f"{run.name}: unexpected shell")
        args = shlex.split(wrapper[2])
        if args[:1] != ["cat"] or not args[1:]:
            raise ValueError(f"{run.name}: unexpected read")
        contents = []
        for path in args[1:]:
            file = path.removeprefix(PREFIX)
            if path != PREFIX + file or file not in ALLOWED:
                raise ValueError(f"{run.name}: unexpected file {path}")
            git_path = f"{rev}:plugins/personal-shopper/skills/personal-shopper/{file}"
            contents.append(subprocess.check_output(["git", "show", git_path]).decode())
            seen.add(file)
        if item["aggregated_output"] != "".join(contents):
            raise ValueError(f"{run.name}: delivered bytes differ")
    answer = (run / "answer.md").read_bytes()
    if not REQUIRED <= seen or not messages or messages[-1].strip() != answer.decode().strip():
        raise ValueError(f"{run.name}: missing read or final answer mismatch")
    return answer, {"run": run.name, "answer_sha256": hashlib.sha256(answer).hexdigest(),
                    "usage": events[-1]["usage"], "elapsed": receipt["elapsed"]}


def main(source, dest):
    runs = [source / f"{repeat}-{task}-{arm}" for repeat in (1, 2) for task in PROMPTS for arm in PACKAGES]
    missing = [run.name for run in runs if not run.is_dir()]
    if missing:
        raise ValueError("Missing held-out attempts: " + ", ".join(missing))
    random.SystemRandom().shuffle(runs)
    verified = [(run.name.split("-")[1], *verify(run)) for run in runs]
    dest.mkdir(exist_ok=False)
    key = {}
    for index, (task, answer, record) in enumerate(verified):
        name = f"{index:02}-{task}"
        (dest / (name + ".md")).write_bytes(answer)
        key[name] = record
    (source / (dest.name + "-key.json")).write_text(json.dumps(key, indent=2))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
