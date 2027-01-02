"""Called from lucene/run.sh after the pinned build. Linux, JDK 25, Python 3.10+."""
import csv
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

HERE = Path(__file__).resolve().parent
OUT = Path("output")
CORE = Path("classes/core")
ARMS = ("pr", "fallback")
GEO = Path("base/lucene/spatial-extras/src/test-files/data/geonames-IE.txt")
GEO_SHA = "45fd69ef3ccf687e7a6be33d0ded7e0b5e17abc0a358fbd8f877b9886055a4d3"
FLAGS = ["-Xms512m", "-Xmx512m", "-XX:ActiveProcessorCount=1", "-XX:+UseSerialGC",
         "-Xbatch", "-XX:CompileThresholdScaling=0.2", "--enable-native-access=ALL-UNNAMED"]
CPU = str(min(os.sched_getaffinity(0)))
THROTTLE = Path("/sys/fs/cgroup/cpu.stat")
CASES = ("plain", "source", "ordered", "shuffled", "exact", "switch")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixtures():
    check(sha(GEO) == GEO_SHA, "Unexpected GeoNames input")
    rows = [line.split(b"\t") for line in GEO.read_bytes().splitlines()]
    data = [(r[6], r[1], r[0]) for r in rows]  # feature class, place name, unique GeoNames ID
    check(len(data) == len({d[2] for d in data}) == 22929, "Duplicate or missing places")
    check(len({d[1] for d in data}) == 19705, "Unexpected name distribution")
    mid = len(data) // 2
    # Keep the same documents in each segment. Change only insertion order.
    def shuffle(row):
        return hashlib.sha256(b"17069/" + row[2]).digest()

    for shape in CASES:
        if shape == "exact":
            continue  # opens the same files as shuffled
        if shape == "switch":
            # Place the four best bands at different offsets. The last winners are far away.
            ids = [*range(32768, 33018), *range(16384, 16634), *range(45056, 45306), *range(250)]
            ids.extend(sorted(set(range(49152)).difference(ids)))
            docs = [None] * len(ids)
            for rank, doc in enumerate(ids):
                docs[doc] = (b"P", b"item-%09d" % rank, str(doc).encode())
        elif shape == "source":
            docs = data
        else:
            key = (lambda d: d[1:]) if shape == "ordered" else shuffle
            docs = sorted(data[:mid], key=key) + sorted(data[mid:], key=key)
        Path(shape + ".tsv").write_bytes(b"".join(b"\t".join(d) + b"\n" for d in docs))
        with Path(shape + ".expected").open("wb") as f:
            for category in (b"PPPP" if shape == "switch" else b"PSHT"):
                matches = sorted((name, uid, i) for i, (c, name, uid) in enumerate(docs)
                                 if c == bytes([category]))
                if shape != "switch" and category in b"PS":
                    check(matches[499][0] == matches[500][0], "Missing page boundary tie")
                f.write(b"%c\t%d\n" % (category, len(matches)))
                for name, uid, i in matches[:250 if shape == "switch" else 750]:
                    f.write(b"%d\t%s\t%s\n" % (i, name, uid))


def instrument(code, fallback):
    def after(token, statement):
        nonlocal code
        check(code.count(token) == 1, "Unexpected hook " + token)
        code = code.replace(token, token + "\n" + statement)

    after("public class TermOrdValComparator extends FieldComparator<BytesRef> {", """
    static long starts, updates, jumps, handoffs, opens, comparisons;
    public static String counts() {
      String row = starts+","+updates+","+jumps+","+handoffs+","+opens+","+comparisons;
      starts = updates = jumps = handoffs = opens = comparisons = 0;
      return row;
    }
    private static PostingsEnum opened(PostingsEnum p) {
      opens++;
      return p;
    }""")
    token = "terms.postings(null, PostingsEnum.NONE)"
    check(code.count(token) == 2, "Missing opens")
    code = code.replace(token, "opened(" + token + ")")
    after("public int compareBottom(int doc) throws IOException {",
          'if (field.equals("name")) comparisons++;')
    after("if (result > target) {", "jumps++;")
    if fallback:
        after("iterator.update(fallback.iterator);", "starts++;")
        after("fallback.update(minOrd, maxOrd, nextDoc);", "updates++;")
        after("init(minOrd, maxOrd);", "if (fallback != null) handoffs++;")
    return code


def build():
    javac = ["javac", "-encoding", "UTF-8", "-cp", CORE, "-d"]
    subprocess.run([*javac, "classes/pages", HERE / "Pages.java"], check=True)
    subprocess.run(["java", *FLAGS, "-cp", "classes/pages:classes/core", "Pages", "build"], check=True)
    name = "TermOrdValComparator.java"
    source = Path("tmp") / name
    fallback = Path("tmp/fallback.java")
    subprocess.run(["patch", "--batch", "--fuzz=0", "-o", fallback, source,
                    HERE / "fallback.patch"], check=True)
    hashes = {}
    for arm, path in zip(ARMS, [source, fallback], strict=True):
        for probe in (False, True):
            variant = ("probe-" if probe else "") + arm
            dest = Path("classes") / variant
            dest.mkdir()
            code = path.read_text()
            (dest / name).write_text(instrument(code, arm == "fallback") if probe else code)
            subprocess.run([*javac, dest, dest / name], check=True)
            state, = dest.rglob("TermOrdValComparator$PostingsBasedCompetitiveState.class")
            hashes[variant] = sha(state)
    check(len(set(hashes.values())) == 4, "Unexpected comparator bytecode")
    return hashes


def launch(hashes, variant, *args):
    dest = f"classes/{variant}"
    cmd = ["taskset", "-c", CPU, "java", *FLAGS, "-ea" if variant.startswith("probe-") else "-da",
           "-DstateHash=" + hashes[variant], "-cp", f"{dest}:classes/pages:classes/core",
           "Pages", dest, *map(str, args)]
    return list(csv.reader(subprocess.check_output(cmd, text=True).splitlines()))


def host():
    key = "cpu" + CPU
    row, = [r.split() for r in Path("/proc/stat").read_text().splitlines() if r.split()[0] == key]
    throttle = 0
    if THROTTLE.exists():
        throttle = int(dict(r.split() for r in THROTTLE.read_text().splitlines())["throttled_usec"])
    return sum(map(int, row[1:9])), int(row[8]), throttle


def indexes():
    files = [p for name in CASES if name != "exact" for p in Path(name).iterdir()]
    return {str(p): sha(p) for p in sorted(files)}


def measure(hashes, smoke):
    rounds, warm, batches = (2, 2, 2) if smoke else (8, 128, 96)
    with gzip.open(OUT / "samples.csv.gz", "xt") as samples, (OUT / "forks.csv").open("x") as forks:
        samples.write("round,position,arm,case,batch,wall_ns,cpu_ns,bytes\n")
        forks.write("round,position,arm,checked,gcs,gc_ms,jit_ms,steal_pct,throttled_us\n")
        for r in range(1, rounds + 1):
            for pos, arm in enumerate(ARMS if r % 2 else ARMS[::-1], 1):
                before, stolen, throttle = host()
                totals, *rows = launch(hashes, arm, r, warm, batches)
                end, lost, now = host()
                check(totals[:2] == ["fork", str((warm + batches) * 16000)], "Incomplete checks")
                steal = 100 * (lost - stolen) / (end - before)
                prefix = f"{r},{pos},{arm},"
                forks.write(prefix + ",".join(totals[1:]) + f",{steal:.2f},{now-throttle}\n")
                check(len(rows) == len(CASES) * batches, "Missing samples")
                for row in rows:
                    samples.write(prefix + ",".join(row) + "\n")
                print(f"Round {r}/{rounds} {arm} verified, steal {steal:.1f}%", flush=True)


def main(smoke):
    for key in ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH"):
        check(not os.environ.get(key), f"Unset {key} before running")
    fixtures()
    hashes = build()
    frozen = indexes()
    env = {
        "base": "10c5ea05efd9292b41f92b7acbdc6c27da43c167",
        "pr": "a4c88f2210c5109ef4b1a47b17e61737c9cb115f",
        "smoke": smoke, "flags": FLAGS, "pinned_cpu": CPU, "kernel": platform.release(),
        "started_utc": datetime.now(timezone.utc).isoformat(), "throttle_available": THROTTLE.exists(),
        "model": next(r.split(":")[1].strip() for r in Path("/proc/cpuinfo").read_text().splitlines()
                      if r.startswith("model name")),
        "jdk": subprocess.check_output(["java", "--version"], text=True).splitlines(),
        "python": platform.python_version(), "state_class_sha256": hashes,
        "source_sha256": {p.name: sha(p) for p in (HERE / "Pages.java", HERE / "run.py",
                          HERE / "fallback.patch", HERE.parent / "run.sh", Path("tmp/TermOrdValComparator.java"),
                          Path("tmp/fallback.java"), GEO, *sorted(Path(".").glob("*.tsv")))},
        "indexes_sha256": frozen,
    }
    (OUT / "environment.json").write_text(json.dumps(env, indent=2) + "\n")
    with (OUT / "probes.csv").open("x") as out:
        out.write("arm,case,starts,updates,jumps,handoffs,opens,comparisons,digest\n")
        for arm in ARMS:
            rows = launch(hashes, "probe-" + arm, "probe")
            for shape, row in zip(CASES, rows, strict=True):
                expected = ("shuffled" if shape == "exact" else shape) + ".expected"
                check(row[0] == shape and row[-1] == sha(Path(expected)), "Probe or oracle mismatch")
                out.write(arm + "," + ",".join(row) + "\n")
                print(arm, *row[:-1], flush=True)
    if not smoke:
        from replay import probes
        probes(OUT)
    measure(hashes, smoke)
    check(frozen == indexes(), "Index changed during benchmark")
    if smoke:
        print("Smoke only. Discard timings.")
        return
    files = sorted(OUT.iterdir())
    (OUT / "SHA256SUMS").write_text("".join(f"{sha(p)}  {p.name}\n" for p in files))
    report = subprocess.check_output([sys.executable, HERE / "replay.py", OUT], text=True)
    (OUT / "summary.md").write_text(report)
    print(report)


if __name__ == "__main__":
    main(sys.argv[1] == "--handoff-smoke")
