"""标准库专用验证入口。只允许同一提交在本物理库创建的首轮工件。"""
import json
import os
from pathlib import Path
import re
import urllib.request

env = os.environ
platform = env["PLATFORM"]
policy = json.loads(Path("cm/xtask/src/ci/storage-policy.json").read_bytes())
workers = policy["workers"][platform]
repository = "DS-Dev-Org/CM-build-" + platform
prefix = env["PREFIX"]


def allowed(repo, repo_id, lane):
    return (lane == "standard" and repo == repository and repo_id == workers["standard"]
            and repo_id != workers["mbx"])


def api(path):
    request = urllib.request.Request("https://api.github.com/repos/" + repository + "/actions/" + path,
        headers={"Authorization": "Bearer " + env["READ_TOKEN"], "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=45) as response:
        return json.load(response)


if (env["GITHUB_RUN_ATTEMPT"] != "1" or env["GITHUB_EVENT_NAME"] != "push"
        or int(env["GITHUB_REPOSITORY_OWNER_ID"]) != policy["owner_id"]
        or not allowed(env["GITHUB_REPOSITORY"], int(env["GITHUB_REPOSITORY_ID"]), "standard")
        or env["CM_WORKFLOW_SHA"] != env["GITHUB_SHA"]):
    raise SystemExit("验证入口不符")
if (allowed(repository + "-mbx", workers["mbx"], "standard")
        or allowed(repository, workers["mbx"], "standard")
        or allowed(repository, workers["standard"], "mbx")):
    raise SystemExit("mbx 隔离失败")

name = env["GITHUB_REF_NAME"]
meta = dict(phase="seed", standard_id=workers["standard"], excluded_mbx_id=workers["mbx"])
if name != prefix + "-seed":
    match = re.fullmatch(re.escape(prefix) + r"-restore-([1-9]\d*)-([1-9]\d*)-([0-9a-f]{64})", name)
    if not match:
        raise SystemExit("来源引用格式错误")
    run, artifact, expected = match.groups()
    r = api("runs/" + run)
    a = api("artifacts/" + artifact)
    if (run == env["GITHUB_RUN_ID"] or r["id"] != int(run) or r["run_attempt"] != 1
            or r["repository"]["id"] != workers["standard"] or r["event"] != "push"
            or r["head_branch"] != prefix + "-seed" or r["head_sha"] != env["GITHUB_SHA"]
            or r["path"] != ".github/workflows/m1-13-author-53.yml" or r["conclusion"] != "success"
            or a["workflow_run"]["id"] != int(run) or a["workflow_run"]["head_sha"] != r["head_sha"]
            or a["id"] != int(artifact) or a["name"] != "author-seed" or a["expired"]
            or not 0 < a["size_in_bytes"] < 256_000_000):
        raise SystemExit("来源或工件不符")
    meta.update(phase="restore", run=int(run), artifact=int(artifact), expected=expected,
                archive_digest=a["digest"], archive_bytes=a["size_in_bytes"])
Path("origin.json").write_text(json.dumps(meta))
with open(env["GITHUB_OUTPUT"], "a") as f:
    for key in ("phase", "run", "artifact"):
        if key in meta:
            print(key, "=", meta[key], sep="", file=f)
