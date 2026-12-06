"""Run one paired-study attempt from a pinned package and preserve native events."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "plugins/dev-tools/skills/superb-skills/scripts"))
from compare_candidates import content_hash

REVISIONS = {"old": "6b87f58", "new": "b1c0141"}
parser = argparse.ArgumentParser()
parser.add_argument("arm", choices=REVISIONS)
parser.add_argument("task", choices="PABCD")
parser.add_argument("destination", type=Path)
args = parser.parse_args()
out = args.destination.resolve()
out.mkdir(parents=True, exist_ok=False)
tasks = json.loads(Path(__file__).with_name("tasks.json").read_text())
rev = subprocess.check_output(["git", "rev-parse", REVISIONS[args.arm]], cwd=ROOT, text=True).strip()
prefix = "plugins/personal-shopper"
files = subprocess.check_output(["git", "ls-tree", "-r", "--name-only", rev, "--",
    prefix + "/shared", prefix + "/skills/personal-shopper"], cwd=ROOT, text=True).splitlines()
with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as config:
    work = Path(tmp)
    package = work / "package"
    for name in files:
        target = package / Path(name).relative_to(prefix)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(subprocess.check_output(["git", "show", rev + ":" + name], cwd=ROOT))
    auth = Path(os.environ.get("CODEX_HOME", Path.home()/".codex")) / "auth.json"
    if auth.exists():
        shutil.copyfile(auth, Path(config)/"auth.json")
    prompt = ("Use the supplied Personal Shopper skill. Read package/skills/personal-shopper/SKILL.md "
              "and package/skills/personal-shopper/references/project-costs.md using cat. "
              "Use only the supplied project facts. " + tasks[args.task])
    command = ["codex","exec","--ignore-user-config","--ephemeral","--skip-git-repo-check",
               "--disable","plugins","--disable","remote_plugin","--disable","apps","--enable","skip_host_skill_discovery","--sandbox","read-only","--model","gpt-6.2-sol","-c",'model_reasoning_effort="low"',
               "--json","--output-last-message",str(out/"answer.md"),prompt]
    start = time.monotonic()
    with (out/"events.jsonl").open("w") as events, (out/"stderr.txt").open("w") as err:
        run = subprocess.run(command,cwd=work,env={**os.environ,"CODEX_HOME":config},
                             stdout=events,stderr=err,timeout=180)
    (out/"receipt.json").write_text(json.dumps(dict(command=command,rev=rev,workspace=tmp,
        package_hash=content_hash(package),prompt_hash=hashlib.sha256(prompt.encode()).hexdigest(),
        elapsed=time.monotonic()-start,exit_code=run.returncode),indent=2))
    sys.exit(run.returncode)
