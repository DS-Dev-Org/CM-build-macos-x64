"""只读取标准 macOS x64 构建库的指定作业，各组按派发顺序锁定。"""
import hashlib
import io
import json
import zipfile
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path("cm/xtask/src/ci").resolve()))
from environment import execution_inputs
from monitor import api
from nextest import digest, parse, passed
from performance import document, emit, paired, rust_intervals, service_times
from proof import decode, exact
from retention import summary
from review import require
from timeline import intervals, job_times, timestamp

MAIN = "271b476b9fd194f3cf88adf6024bb7ce9abd0c80"
BASE = "c0bfb513e79b67b7d0adba2f5682222846787eb2"
CANDIDATE = "9dbf816c14e39a1d3239dee5675da6e5b816a1b9"
WORKER = "d57655babc587569f29aa30753e77d5f67fc5b3c"
REPO = "DS-Dev-Org/CM-build-macos-x64"
URL = f"repos/{REPO}/actions"
PAIRS = [
    [[{"id":53183661924,"created_at":"2027-01-01T18:53:13Z","jobs":[[164692879371,"2027-01-01T18:53:16Z","2027-01-01T18:53:49Z"],[164693090197,"2027-01-01T18:53:50Z","2027-01-01T18:54:23Z"]],"dispatch":[18418633732,"sha256:21b64f65f12c3a8574ac3f9a6f1d09d4865fed198cd41043402ae93e457a1a03"],"worker_attempt":1},53183791259],[{"id":53183662019,"created_at":"2027-01-01T18:53:13Z","jobs":[[164692879335,"2027-01-01T18:53:16Z","2027-01-01T18:53:46Z"],[164693075973,"2027-01-01T18:53:48Z","2027-01-01T18:54:22Z"]],"dispatch":[18419625581,"sha256:8645e6f1941c2f87dd0265a4cd6dbc53b5d2585b055c2d771c0fddfec19de670"],"worker_attempt":3},53183790376]],
    [[{"id":53183689722,"created_at":"2027-01-01T18:53:27Z","jobs":[[164692972134,"2027-01-01T18:53:31Z","2027-01-01T18:53:56Z"],[164693135438,"2027-01-01T18:53:58Z","2027-01-01T18:54:30Z"]],"dispatch":[18419132210,"sha256:f8fb21b007a8866d5f5be1e7d3e13a5046ba3e6318cec36dc415c751f006668e"],"worker_attempt":2},53183805710],[{"id":53183706073,"created_at":"2027-01-01T18:53:36Z","jobs":[[164693019655,"2027-01-01T18:53:39Z","2027-01-01T18:54:08Z"],[164693206617,"2027-01-01T18:54:09Z","2027-01-01T18:54:39Z"]],"dispatch":[18419516280,"sha256:36d682853f15a38842a1f23ea19fcc1e6b92ac78f4a65204ef042df70ee612de"],"worker_attempt":1},53183824692]],
    [[{"id":53200797392,"created_at":"2027-01-01T21:15:36Z","jobs":[[164747261408,"2027-01-01T21:15:40Z","2027-01-01T21:16:15Z"],[164747502107,"2027-01-01T21:16:17Z","2027-01-01T21:16:51Z"]],"dispatch":[18426245774,"sha256:bb78dedeb72e001766872d7ea3d44b89129426e1444c14bd74d2367e2be8fb0b"],"worker_attempt":1},53200940123],[{"id":53200797667,"created_at":"2027-01-01T21:15:36Z","jobs":[[164747261021,"2027-01-01T21:15:40Z","2027-01-01T21:16:15Z"],[164747499106,"2027-01-01T21:16:28Z","2027-01-01T21:17:05Z"]],"dispatch":[18426395584,"sha256:8dd4e36d228d92c0bf671dd0bf83f3277a00f626a0ca99cc419877f0e4fb6c3f"],"worker_attempt":2},53200963779]],
    [[{"id":53214220377,"created_at":"2027-01-01T23:09:53Z","jobs":[[164789832815,"2027-01-01T23:09:57Z","2027-01-01T23:10:28Z"],[164790049278,"2027-01-01T23:10:30Z","2027-01-01T23:11:04Z"]],"dispatch":[18430827516,"sha256:6645909152919ad00a686e8bdf59ebaa8403445154c8de0f4ec3939fa211a02f"],"worker_attempt":2},53214357307],[{"id":53214201933,"created_at":"2027-01-01T23:09:44Z","jobs":[[164789774838,"2027-01-01T23:09:47Z","2027-01-01T23:10:18Z"],[164789982046,"2027-01-01T23:10:20Z","2027-01-01T23:10:57Z"]],"dispatch":[18431501966,"sha256:994482d3734cca568fc8854a93ef2ae2652c21c513da94dbe19e1c699aa0ed55"],"worker_attempt":1},53214345098]],
    [[{"id":53223502816,"created_at":"2027-01-02T00:32:59Z","jobs":[[164819553645,"2027-01-02T00:33:05Z","2027-01-02T00:33:32Z"],[164819722429,"2027-01-02T00:33:34Z","2027-01-02T00:34:05Z"]],"dispatch":[18434148389,"sha256:acd3a524c83be1ca5d805f6abe5bacf7a4651c7cedcf57c002566896a356199c"],"worker_attempt":1},53223614936],[{"id":53223494104,"created_at":"2027-01-02T00:32:54Z","jobs":[[164819524208,"2027-01-02T00:33:00Z","2027-01-02T00:33:35Z"],[164819737557,"2027-01-02T00:33:37Z","2027-01-02T00:34:18Z"]],"dispatch":[18434544731,"sha256:ccd4add09ccd49eee8045ee9be868ea3e69f283c3e4a6b940ad9b0e5289b7343"],"worker_attempt":1},53223638508]],
]


def receipt(items, run, label, name):
    key = f"cm-{label}-{run['id']}-{run['run_attempt']}"
    item, = [i for i in items if i["name"] == key]
    source = item["workflow_run"]
    require(not item["expired"] and source["id"] == run["id"] and source["head_sha"] == WORKER
            and source["head_branch"] == "ci-test" and 0 < item["size_in_bytes"] <= 8 << 20, key)
    raw = api(f"{URL}/artifacts/{item['id']}/zip", binary=True)
    return [item["id"], item["digest"]], decode(raw, item, name)


def check_units(items, run, raw, plan):
    name = f"cm-units-{run['id']}-{run['run_attempt']}"
    item, = [i for i in items if i["name"] == name]
    require(not item["expired"] and item["workflow_run"]["id"] == run["id"]
            and item["workflow_run"]["head_sha"] == WORKER and item["id"] == raw["artifact"]["id"]
            and 0 < item["size_in_bytes"] <= 512 << 20, "程序来源")
    data = api(f"{URL}/artifacts/{item['id']}/zip", binary=True)
    require(len(data) == item["size_in_bytes"] and
            "sha256:" + hashlib.sha256(data).hexdigest() == item["digest"] == "sha256:" + raw["artifact"]["sha256"],
            "程序归档摘要")
    files = raw["programs"]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = {f"{key}.bin" for key in files} | {"programs.json"}
        require(set(z.namelist()) == names and len(z.namelist()) == len(names)
                and z.getinfo("programs.json").file_size <= 10 << 20, "程序清单")
        index = json.loads(z.read("programs.json"), object_pairs_hook=exact)
        require(index["run_id"] == run["id"] and index["attempt"] == run["run_attempt"]
                and index["plan"] == plan and index["programs"].keys() == files.keys(), "清单来源")
        for key, entry in files.items():
            record = index["programs"][key]
            member = z.getinfo(f"{key}.bin")
            require(8 < member.file_size == record["size"] == entry["size"] <= 1 << 30 and
                    record["fingerprint"]["digest"] == entry["fingerprint"], "程序身份")
            with z.open(member) as f:
                head = f.read(8)
                require(head.hex() == "cffaedfe07000001", "程序切片 " + key)
                digest = hashlib.sha256(head)
                for part in iter(lambda: f.read(1 << 20), b""):
                    digest.update(part)
                require(digest.hexdigest() == record["sha256"] == entry["sha256"], "程序摘要 " + key)
    return dict(id=item["id"], digest=item["digest"], count=len(files), header=head.hex())


def stored_value(value):
    return json.loads(subprocess.check_output(["cm/target/debug/report_roundtrip"],
                      input=json.dumps(value, ensure_ascii=False, allow_nan=False).encode()))


def check_run(run_id, controller, sha):
    path = f"{URL}/runs/{run_id}"
    run = api(path)
    require(run["id"] == run_id and run["repository"]["full_name"] == REPO and run["run_attempt"] == controller["worker_attempt"]
            and run["event"] == "workflow_dispatch" and run["head_sha"] == WORKER
            and run["head_branch"] == "ci-test" and run["path"] == ".github/workflows/build.yml"
            and run["conclusion"] == "success", "运行归属")
    jobs = api(path + f"/attempts/{run['run_attempt']}/jobs")["jobs"]
    unassigned = []
    for n in range(1, run["run_attempt"]):
        previous = api(path + f"/attempts/{n}/jobs")["jobs"]
        failed, = [j for j in previous if j["name"] == "verify"]
        require(failed["run_id"] == run_id and failed["run_attempt"] == n and failed["runner_id"] == 0
                and not failed["steps"] and failed["conclusion"] in ("failure", "cancelled")
                and all(j["name"] == "verify" or j["conclusion"] == "skipped" for j in previous),
                "只继承未分配运行器的前次尝试")
        attempt = api(path + f"/attempts/{n}")
        require(attempt["id"] == run_id and attempt["head_sha"] == WORKER and attempt["run_attempt"] == n
                and attempt["conclusion"] == "failure" and failed["head_sha"] == WORKER, "历史尝试归属")
        times = job_times(dict(attempt, queued_at=attempt["created_at"]), [failed])["jobs"][0]
        require(times["runner"] is None and times["queue"] >= 0 and times["gaps"] == ["unassigned"],
                "缺运行器尝试")
        unassigned.append(dict(attempt=n, job=failed["id"], ready=times["ready"], end=times["end"]))
    job, = [j for j in jobs if j["conclusion"] != "skipped"]
    require(job["name"] == "verify" and job["conclusion"] == "success" and job["labels"] == ["macos-26"]
            and job["head_sha"] == WORKER and all(j["name"] in ("verify", "native-smoke") for j in jobs), "作业")
    items = api(path + "/artifacts")["artifacts"]
    route, route_data = receipt(items, run, "route", "route.json")
    artifact, raw = receipt(items, run, "test-report", "cache-report.json")
    metrics, compact = receipt(items, run, "performance-worker", "summary.json")
    plan = route_data["plan"]
    require(plan["source"]["sha"] == raw["sha"] == sha and plan["source"] == raw["source"]
            and plan["dispatch"] == raw["dispatch"] == dict(sha=MAIN, run_id=controller["id"], attempt=1)
            and plan["worker"] == raw["worker"] and raw["worker"]["sha"] == WORKER
            and plan["reuse"] == raw["reuse"] == "rebuild" and plan["pipeline"] == "standard"
            and plan["stages"] == ["setup","compile","test","report"] and not plan["suites"]
            and raw["run_id"] == run_id and raw["attempt"] == run["run_attempt"] and plan["cache"]["write"] is False
            and raw["cache_write"] is False and all(v["status"] == "not_allowed" for v in raw["save"].values()),
            "派发和缓存边界")
    # 汇总由 Python 直接写出，worker 的完整报告由 Rust 解析后再写出。
    measured = document(raw, "worker")
    require(compact == summary(measured), "Python 汇总原件")
    stored = stored_value(measured)
    require(raw["performance"] == stored, "Rust 持久化原件")
    rate = measured["caches"]["sccache"]
    require(rate["requests"] > 0 and rate["rate"] == rate["hits"] / rate["requests"], "原始命中率")
    print("cache evidence", run_id, rate["hits"], rate["requests"], rate["rate"], stored["caches"]["sccache"]["rate"])
    test, = raw["rust_tests"]
    ev = test["evidence"]
    programs = raw["programs"]
    inputs = test["inputs"]
    require(raw["tests"] == "passed" and raw["required_stages_passed"] and test["starts"] == 1
            and test["retries"] == 0 and passed(test) and test["counts"]["passed"] == 250
            and test["counts"]["ignored"] == 9 and test["counts"]["unrun"] == 0
            and ev["junit"] == test["sha256"] and ev["workflow"] == WORKER and ev["repository"] == REPO
            and ev["run"] == str(run_id) and ev["attempt"] == str(run["run_attempt"]) and ev["passed"] and ev["uuid"] == test["uuid"]
            and digest(test["selection"]) == inputs["selection"] and digest(inputs) == test["fingerprint"] == ev["execution"]
            and digest(ev) == test["evidence_sha256"], "测试执行及清单")
    require(len(programs) == 26 and raw["compile_counts"] == dict.fromkeys(programs, 1)
            and all(p["action"] == "compiled" and not p["unknown"] for p in programs.values())
            and sorted(p["sha256"] for k,p in programs.items() if k != "host")
            == sorted([*inputs["binaries"].values(), *inputs["mods"].values()]), "程序与实际执行")
    info = raw["environments"]["worker"]
    identity = info["identity"]
    require(identity["runner"] == "macos-26" and identity["host_arch"] == "aarch64" and
            identity["execution"] == "rosetta2" and identity["arch"] == "x86_64" and
            identity["target"] == "x86_64-apple-darwin", "架构")
    require(raw["artifact"]["reusable"] and plan["worker"]["sha256"] == "85442377c455ad4f0e945fb54726c3cad2417f8df02b73f984a4f5da09124c38", "生产任务")
    units = check_units(items, run, raw, plan)
    selection = {(k,n):status for k,n,status in test["selection"]}
    parsed = stored_value(parse(test["junit"].encode(), selection, False))
    require(all(test[k] == v for k,v in parsed.items()) and len(selection) == len(test["selection"]), "JUnit 原件")
    last = api(path + f"/attempts/{run['run_attempt']}") if unassigned else run
    require(last["id"] == run_id and last["head_sha"] == WORKER and last["conclusion"] == "success"
            and last["run_attempt"] == job["run_attempt"] == run["run_attempt"], "最终尝试归属")
    step_data = job_times(dict(last, queued_at=last["created_at"]), [job])
    step_data["unassigned"] = unassigned
    row = document(raw, "worker", job["steps"])
    hosts = row["observations"]["host"]
    (a,b), = hosts["intervals_us"]
    named = {s["name"]: (timestamp(s["started_at"]), timestamp(s["completed_at"]))
             for s in job["steps"] if s["conclusion"] == "success"}
    service = service_times(job["steps"])
    early, finish = named["准备并编译"]
    require(early <= a/1e6 < b/1e6 <= finish, "独立 Host 编译区间")
    # 先扣除独立 Host，合并缓存、引导、Rust 步骤和进程内实测区间。
    service.setdefault("prepare", []).extend([ (early,a/1e6), (b/1e6,finish)])
    service["rust"] = [named["工作区测试"]]
    full = rust_intervals(raw["measurements"], raw["compiler_runs"], service)
    require(full["host"] == hosts and not any(left < b and right > a for left,right in full["rust"]["intervals_us"]),
            "重复计入 Host")
    return run, job, step_data, raw, test, row, full, dict(route=route, raw=artifact, summary=metrics, units=units)


def sample(item, sha):
    controller, run_id = item
    run, job, timing, raw, test, row, full, receipts = check_run(run_id, controller, sha)
    url = f"{URL}/jobs/{job['id']}/logs"
    try:
        data = api(url, binary=True)
    except subprocess.CalledProcessError as exc:
        if b"--allow-escape-sequences" not in exc.stderr:
            raise
        data = subprocess.check_output(["gh", "api", url, "--allow-escape-sequences"])
    env = test["inputs"]["environment"]
    image = [env["ImageOS"],env["ImageVersion"]]
    require(all(image) and all(env[k] == raw["environments"]["worker"]["audit"][k]
                               for k in ("ImageOS","ImageVersion")), "构建镜像")
    clocks = {}
    require(b"CM test architecture runner=aarch64-apple-darwin tests=x86_64-apple-darwin rosetta=true" in data,
            "实际执行工具链")
    for name in ("sccache", "deps"):
        entry = raw["restore"][name]
        require(entry["status"] == "miss" and entry["key"] is None and
                f"Cache not found for input keys: cm-g1-{name}-macos-x64-".encode() in data, "缓存起点")
    issues = row["gaps"] + timing["jobs"][0]["gaps"] + [g for s in timing["steps"] for g in s["gaps"]]
    for key in ("setup","compile","test","report"):
        m = raw["measurements"][key]
        if not (m["logical_cpu"] == m["cargo_build_jobs"] == m["bootstrap_jobs"] == 3):
            issues.append(key+"-jobs")
        usage = m["resources"]
        clock = clocks[key] = usage.get("family_clock_ns")
        if (usage.get("samples", 0) < 2 or usage.get("cpu_seconds") is None or usage.get("gaps")
                or not clock or len(clock) != 2 or clock[1] < clock[0]
                or not usage["peak"].get("tree_rss_bytes") or usage["peak"].get("cpu_cores", -1) < 0
                or usage["family_cpu_seconds"] != stored_value((clock[1] - clock[0]) / 1e9)
                or usage["cpu_seconds"] != max(usage["family_cpu_seconds"], usage["sampled_cpu_seconds"])
                or (key in ("compile", "test") and not usage["family_cpu_seconds"] > 0)):
            issues.append(key + "-clock")
    slots = test["trace"]["jobs"]
    if slots["unknown"] or slots["observed"] != [3] or slots["slots"] != [3] or not 0 < slots["peak"] <= 3:
        issues.append("author-slots")
    inputs = execution_inputs(test["inputs"], "rust")
    require(digest(inputs) == test["effective"], "执行指纹")
    files = inputs.pop("binaries")
    require(len(files) == 24 and len(inputs["mods"]) == 1, "测试程序和辅助程序范围")
    files = files | inputs["mods"] | {"host": raw["programs"]["host"]["sha256"]}
    require(len(files) == 26 and all("upload_error" not in p for p in raw["programs"].values()), "程序暂存")
    transfers = raw["transfers"]
    require(transfers["recovered_bytes"] == 0 and transfers["stage_and_verify_us"] > 0 and
            transfers["staged_bytes"] == sum(p["size"] for p in raw["programs"].values()), "程序字节数")
    measures = {k: raw["measurements"][k]["duration_us"] for k in ("setup","compile","test")}
    times = {s["number"]: timestamp(s["completed_at"])-timestamp(s["started_at"])
             for s in job["steps"] if s["number"] in (6,7,8,19,20) and s["conclusion"] == "success"}
    require(len(times) == 5, "服务端步骤")
    expected = {"new_test_pack_update_and_rejections", "template_without_nextest"}
    cases = {n:[t,ms] for k,n,t,ms in test["cases_ms"] if k == "cargo-cm::author" and n in expected}
    require(cases.keys() == expected and all(ms > 0 for t,ms in cases.values()), "作者用例")
    overlap = max(0, min(t+ms for t,ms in cases.values()) - max(t for t,ms in cases.values()))
    author = test["author_dependencies"]
    require(author["status"] == "prepared", "作者依赖模式")
    if author["status"] == "prepared":
        require(author["units"] > 0 and author["bytes"] > 0 and author["copied_bytes"] == 2 * author["bytes"]
                and author["verify_seconds"] > 0, "作者依赖复制及核对")
    commands = {}
    for kind in ("cargo", "nextest"):
        commands[kind] = [(c["action"], c["success"]) for c in test["trace"]["commands"][kind]]
        require([ok for action,ok in commands[kind] if action == "test"] == [True,False]
                and ("new",True) in commands[kind] and ("pack",True) in commands[kind], "作者命令")
    if overlap <= 0:
        issues.append("author-overlap")
    worker = timing["jobs"][0]
    trigger = timestamp(controller["created_at"])
    end = worker["end"]
    # 分开计算托管排队和两次尝试之间的等待。
    attempts = timing["unassigned"]
    waits = [(r["ready"], r["end"]) for r in attempts] + [(worker["ready"], worker["start"])]
    require(all(a[1] <= b[0] for a,b in zip(waits, waits[1:])), "尝试次序")
    retry_wait = sum(b[0] - a[1] for a,b in zip(waits, waits[1:]))
    ready = trigger
    cost = worker["runner"]
    for ident, start, finish in controller["jobs"]:
        start, finish = timestamp(start), timestamp(finish)
        require(ready <= start <= finish <= end, "主仓时间线")
        cost += finish - start
        waits.append((ready, start))
        ready = finish
    require(trigger <= waits[0][0] <= ready, "派发时间")
    details = dict(controller=controller, worker=worker, artifact=receipts,
                   unassigned=attempts, retry_wait_s=retry_wait, phase=row["service"],
                   host=full["host"], rust=full["rust"], resources=row["resources"],
                   fixture=test["trace"]["fixture"], slots=slots, junit=test["sha256"], uuid=test["uuid"],
                   requests=row["compilation"]["workspace"], compiles=raw["compile_counts"],
                   selection=test["counts"], execution=test["effective"], host_sha=files["host"],
                   kernel=raw["environments"]["worker"]["audit"]["release"],
                   clocks=clocks, cases_ms=cases, peaks=test["peaks"], identity=raw["environments"]["worker"]["identity"],
                   author=author, author_overlap_ms=overlap, author_calls=commands, run_attempt=run["run_attempt"], files=files, transfers=transfers, measures_us=measures, steps_s=times,
                   restore=raw["restore"], caches=row["caches"])
    return dict(entry="worker", platform="macos-x64", pipeline="standard", scenario="cold", mode="rebuild",
                experiment="xtask.dev.sha2.opt-level=3", source=BASE, revision=sha, baseline=MAIN,
                assertions=digest([inputs,commands]), selection=inputs["selection"], case_inventory=digest(test["selection"]),
                resources=["macos-26",3,*image], toolchain=digest(raw["environments"]["worker"]["tools"]),
                artifacts=digest(files), cache=digest(raw["restore"]), result=digest(test["counts"]),
                executed=row["executed"], status=run["conclusion"], issues=issues, origin=f"{REPO}/{run_id}/{run['run_attempt']}/{job['id']}",
                rust=full["rust"]["seconds"], rust_us=full["rust"]["duration_us"], runner=cost, wall=end-trigger,
                queue=intervals(waits)["seconds"], evidence=details)


pairs = [[sample(a, BASE), sample(b, CANDIDATE)] for a,b in PAIRS]
for side in zip(*pairs):
    if len({s["artifacts"] for s in side}) != 1:
        for s in side:
            s["issues"].append("unstable-programs")
for left, right in pairs:
    if left["evidence"]["files"] != right["evidence"]["files"]:
        left["issues"].append("different-programs")
result = paired(pairs)
print(result["summary"])
with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
    emit([result], f)
    print("\n| 基线作业 | 候选作业 | Rust 秒 | 夹具归档秒 | 加载秒 | 降幅或排除原因 |\n|---|---|---|---|---|---|", file=f)
    for pair in result["pairs"]:
        left, right = pair["baseline"], pair["candidate"]
        sides = left, right
        jobs = [s["evidence"]["worker"]["id"] for s in sides]
        times = " → ".join(f"{s['rust']:.3f}" for s in sides)
        archive, load = [" → ".join(f"{s['evidence']['fixture'][key]['seconds']:.3f}" for s in sides)
                         for key in ("archive","load")]
        status = ", ".join(pair["excluded"]) or f"{pair['reduction']:.3f}%"
        print(f"| {jobs[0]} | {jobs[1]} | {times} | {archive} | {load} | {status} |", file=f)
Path("worker-pairs.json").write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
