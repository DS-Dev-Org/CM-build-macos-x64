"""用主线的作者预热函数生成与复核快照。每项实验重新创建私有目录。"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import zipfile

root = Path.cwd().resolve()
sys.path.insert(0, str(root / "xtask/src/ci"))
from author_deps import fingerprint, generate
from author_warmup import counts, prepare
from storage_inventory import check
from storage_worker import bound

env = os.environ
base = root.parent
origin = json.loads((base / "origin.json").read_bytes())
seed = origin["phase"] == "seed"
cache = root / "target/ci-sccache"
target = root / "target/ci-author-warmup"
cli = root / "target/ci-workspace/debug/cargo-cm"
exe = Path(env["CM_AUTHOR_SCCACHE"])
sdk = root / "crates/codex-modloader"
triple = env["TRIPLE"]
limit = 1536 * 1024**2
payload = base / ("snapshot.bin" if seed else "incoming/snapshot.bin")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def size(path):
    total = 0
    for folder, _, files in os.walk(path):
        for name in files:
            try:
                total += (Path(folder) / name).stat().st_size
            except FileNotFoundError:
                pass
    return total


@contextmanager
def watch(row):
    start = time.monotonic()
    done = threading.Event()
    row.update(disk_start=shutil.disk_usage(root).used, disk_peak=0, target_peak=0, cache_peak=0, samples=0)

    def sample():
        row["samples"] += 1
        row["disk_peak"] = max(row["disk_peak"], shutil.disk_usage(root).used)
        row["target_peak"] = max(row["target_peak"], size(target))
        row["cache_peak"] = max(row["cache_peak"], size(cache))

    def observe():
        while not done.wait(0.15):
            sample()

    thread = threading.Thread(target=observe)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()
        sample()
        row["seconds"] = time.monotonic() - start


def rustc(child):
    return subprocess.check_output(["rustc", "-vV"], env=child, text=True).strip()


def changed(case, tmp):
    child = {k:env[k] for k in ("PATH", "HOME", "TMPDIR", "CARGO_HOME", "CARGO_BUILD_JOBS",
              "RUSTUP_HOME", "RUSTUP_TOOLCHAIN", "SDKROOT", "MACOSX_DEPLOYMENT_TARGET") if k in env}
    project = generate(tmp, cli, child, sdk)
    manifest = project / "Cargo.toml"
    lock = project / "Cargo.lock"
    if case == "feature":
        text = manifest.read_text()
        key = "codex-modloader = { path"
        regular, section, dev = text.partition("[dev-dependencies]")
        check(section and regular.count(key) == 1, "缺生成项目的普通依赖")
        updated = regular.replace(key, 'codex-modloader = { features = ["testing"], path') + section + dev
        expected = tomllib.loads(text)
        expected["dependencies"]["codex-modloader"]["features"] = ["testing"]
        check(tomllib.loads(updated) == expected, "只允许更改普通依赖的 feature")
        manifest.write_text(updated)
    subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=project, env=child, check=True)
    check(digest(lock) == reference["lock"], "未改动的锁文件与种子不同")
    if case == "lock":
        online = dict(child, CARGO_NET_OFFLINE="false")
        before = tomllib.loads(lock.read_text())["package"]
        subprocess.run(["cargo", "update", "-p", "itoa", "--precise", "1.0.18"],
                       cwd=project, env=online, check=True)
        subprocess.run(["cargo", "fetch", "--locked", "--target", triple],
                       cwd=project, env=online, check=True)
        after = tomllib.loads(lock.read_text())["package"]
        other = lambda pkgs: [p for p in pkgs if p["name"] != "itoa"]
        check(other(before) == other(after) and digest(lock) != reference["lock"], "锁文件非单项变化")
    args = ["cargo", "build", "--offline", "--locked", "--package", "codex-modloader",
            "--message-format=json-render-diagnostics"]
    actual = triple
    if case == "arch":
        actual = triple.replace("x86_64", "aarch64")
        args += ["--target", actual]
    if case == "toolchain":
        child["RUSTUP_TOOLCHAIN"] = "1.96.0-" + triple
    compiler = rustc(child)
    check("host: " + triple in compiler.splitlines() and compiler.startswith(
        "rustc 1.96.0 " if case == "toolchain" else "rustc 1.95.0 "), "工具链错误")
    child.update(CARGO_TARGET_DIR=str(target), CARGO_INCREMENTAL="0", RUSTC_WRAPPER=str(exe),
                 SCCACHE_DIR=str(cache), SCCACHE_CACHE_SIZE="1536M", SCCACHE_IDLE_TIMEOUT="0")
    target.mkdir()
    subprocess.run([exe, "--start-server"], cwd=tmp, env=child, check=True)
    try:
        output = subprocess.check_output(args, cwd=project, env=child)
        stats = subprocess.check_output([exe, "--show-stats", "--stats-format", "json"], env=child)
    finally:
        subprocess.run([exe, "--stop-server"], env=child, check=True)
    units = [u for u in map(json.loads, output.splitlines()) if u["reason"] == "compiler-artifact"]
    unit, = [u for u in units if u["target"]["name"] == "codex_modloader"]
    check(not any(u["fresh"] for u in units) and ("testing" in unit["features"]) == (case == "feature"),
          "Cargo 复用了旧目标或 feature 不符")
    if case == "arch":
        check(all(actual in Path(f).parts for f in unit["filenames"]), "目标架构未切换")
    version, = [p["version"] for p in tomllib.loads(lock.read_text())["package"] if p["name"] == "itoa"]
    check(version == ("1.0.18" if case == "lock" else "1.0.19"), "锁定版本不符")
    return dict(counts(json.loads(stats)["stats"]), lock=digest(lock), itoa=version, units=len(units),
                features=unit["features"], compiler=compiler.splitlines()[0], target=actual)


def execute(case):
    # 未通过架构或工具链选择的记录不进入缓存目录。
    restore = not seed and case not in ("arch", "toolchain")
    check(not target.exists() and not cache.exists(), "目录未隔离")
    row = dict(case=case, restored=restore)
    names = {"sdk":"codex-modloader", "macro":"codex-modloader-macros", "dependency":"codex-modloader-abi"}
    source = root / "crates" / names[case] / "src/lib.rs" if case in names else None
    if source:
        saved = source.read_bytes()
    try:
        with watch(row):
            if restore:
                shutil.copytree(pristine, cache)
                check(fingerprint(cache) == files, "恢复内容不符")
            else:
                cache.mkdir()
            if source:
                source.write_bytes(saved + b'\nconst _: &str = "author-invalidation";\n')
                row.update(modified=source.relative_to(root).as_posix(), changed_sha=digest(source))
            if case in ("seed", "same", "after"):
                row.update(prepare(root, proof, env, "1536M"))
            else:
                with tempfile.TemporaryDirectory() as tmp:
                    row.update(changed(case, Path(tmp).resolve()))
        row["cache_bytes"] = size(cache)
        row["upper"] = bound("cm/target/ci-sccache", root)
        check(0 < row["cache_bytes"] <= row["upper"] and row["cache_peak"] <= limit, "缓存大小异常")
        print("CM 5.3", json.dumps(row), flush=True)
        result["cases"].append(row)
        (base / "result.json").write_text(json.dumps(result))
    finally:
        if source:
            source.write_bytes(saved)
        if target.exists():
            shutil.rmtree(target)
    if seed:
        check(row["hits"] == 0 and row["misses"] > 0, "首轮非空")
        cache.rename(pristine)
    else:
        shutil.rmtree(cache)
        check(fingerprint(pristine) == files, "复用污染了原始快照")
        if case in ("same", "after"):
            check(row["lock"] == reference["lock"] and row["units"] == reference["units"]
                  and row["hits"] == reference["misses"] and row["misses"] == 0, "同输入未全部命中")
        elif restore:
            check(row["hits"] > 0 and row["misses"] > 0, "未发生局部失效")
        else:
            check(row["hits"] == 0 and row["misses"] > 0, "架构或工具链未隔离")
    return row

check(env["PHASE"] == origin["phase"] and not payload.is_symlink(), "阶段不符")
compiler = rustc(env)
check("host: " + triple in compiler.splitlines() and compiler.startswith("rustc 1.95.0 "), "默认编译器不符")
proof = {"programs":{"aux-cargo-cm":{"size":cli.stat().st_size, "sha256":digest(cli)}}}
identity = dict(repo=env["GITHUB_REPOSITORY"], workflow=env["GITHUB_SHA"], source=env["SOURCE"],
                platform=env["PLATFORM"], lane="standard", compiler=compiler, sccache=digest(exe),
                tool_archive=env["ARCHIVE_DIGEST"], helper=digest(root / "xtask/src/ci/author_warmup.py"),
                jobs=int(env["CARGO_BUILD_JOBS"]), triple=triple)
result = dict(origin=origin, identity=identity, run=int(env["GITHUB_RUN_ID"]), attempt=1,
              cache_write=False, cases=[], passed=False)
pristine = base / "immutable"
if seed:
    reference = execute("seed")
    files = fingerprint(pristine)
    with zipfile.ZipFile(payload, "x") as z:
        z.writestr("origin.json", json.dumps(dict(identity=identity, run=result["run"], reference=reference)))
        for name in sorted(files):
            z.write(pristine / name, "cache/" + name)
else:
    check(payload.stat().st_size < 256_000_000 and digest(payload) == origin["expected"], "工件摘要不符")
    with zipfile.ZipFile(payload) as z:
        info = json.loads(z.read("origin.json"))
        check(info["identity"] == identity and info["run"] == origin["run"], "工具、平台或来源不一致")
        reference = info["reference"]
        check(reference["case"] == "seed" and reference["misses"] > 0 and not reference["hits"],
              "首轮证据错误")
        check(sum(m.file_size for m in z.infolist()) < 256_000_000, "工件展开超界")
        pristine.mkdir()
        for entry in z.infolist():
            if entry.filename == "origin.json":
                continue
            parts = entry.filename.split("/")
            check(parts[0] == "cache" and len(parts) > 1 and not {"", ".", ".."}.intersection(parts)
                  and not entry.is_dir(), "工件路径错误")
            path = pristine.joinpath(*parts[1:])
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as f:
                f.write(z.read(entry))
    files = fingerprint(pristine, seal=True)
    check(size(pristine) == reference["cache_bytes"], "快照大小不符")
    for case in ("same", "sdk", "macro", "lock", "dependency", "feature", "arch", "toolchain", "after"):
        execute(case)
    check(digest(payload) == origin["expected"], "原工件被改写")
result.update(passed=True, snapshot_sha256=digest(payload), snapshot_bytes=payload.stat().st_size,
              seed_bytes=size(pristine), seed_files=len(files), seed_run=origin.get("run", result["run"]),
              disk_peak=max(t["disk_peak"] for t in result["cases"]),
              cache_peak=max(t["cache_peak"] for t in result["cases"]),
              target_peak=max(t["target_peak"] for t in result["cases"]))
(base / "result.json").write_text(json.dumps(result))
