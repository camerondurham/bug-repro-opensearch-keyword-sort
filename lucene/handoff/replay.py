"""Validate saved JVM pairs and regenerate their Markdown report with Python 3.10+."""
import csv
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import fmean, median
import sys

CASES = ("plain", "source", "ordered", "shuffled", "exact", "switch")
ARMS = ("pr", "fallback")
ROUNDS, WARM, BATCHES, SESSIONS = 8, 128, 96, 4
CHECKED = (WARM + BATCHES) * SESSIONS * (5 * 3 + 1) * 250
PINS = {"base": "10c5ea05efd9292b41f92b7acbdc6c27da43c167",
        "pr": "a4c88f2210c5109ef4b1a47b17e61737c9cb115f"}
INPUTS = {"TermOrdValComparator.java": "b7deef597d48926f553359f9c09cab521b12cf0474000006b5ddcfd8bb89c443",
          "geonames-IE.txt": "45fd69ef3ccf687e7a6be33d0ded7e0b5e17abc0a358fbd8f877b9886055a4d3"}
HASH = re.compile("[0-9a-f]{64}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def environment(folder):
    manifest = folder / "SHA256SUMS"
    require(manifest.is_file(), "Missing SHA256SUMS")
    files = {p.relative_to(folder).as_posix(): p for p in folder.rglob("*") if p.is_file()
             and p not in (manifest, folder / "summary.md")}
    require({"environment.json", "forks.csv", "samples.csv.gz", "probes.csv"} <= files.keys(),
            "Incomplete evidence directory")
    expected = [f"{sha256(p.read_bytes()).hexdigest()}  {name}" for name, p in files.items()]
    require(sorted(manifest.read_text().splitlines()) == sorted(expected),
            "Evidence checksum or file list changed")

    env = json.loads(files["environment.json"].read_text())
    require(env.get("smoke") is False, "Full benchmark required")
    require(isinstance(env.get("throttle_available"), bool), "Missing throttle status")
    require(PINS.items() <= env.items(), "Unexpected Lucene revisions")
    states, sources = env["state_class_sha256"], env["source_sha256"]
    require(states.keys() == {"pr", "fallback", "probe-pr", "probe-fallback"}
            and len(set(states.values())) == 4 and all(map(HASH.fullmatch, states.values())),
            "Invalid comparator hashes")
    require(INPUTS.items() <= sources.items(), "Unexpected comparator or corpus")
    require(HASH.fullmatch(sources.get("plain.tsv", ""))
            and sources["plain.tsv"] == sources.get("shuffled.tsv"), "Unmatched shuffled input")
    return env


def rows(path, header):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        require(next(reader, None) == header.split(","), f"Invalid header in {path.name}")
        yield from reader


def probes(folder):
    result = {}
    for row in rows(folder / "probes.csv",
                    "arm,case,starts,updates,jumps,handoffs,opens,comparisons,digest"):
        arm, case, *counts, digest = row
        key = (arm, case)
        require(key not in result and HASH.fullmatch(digest), f"Bad probe {key}")
        values = tuple(map(int, counts))
        starts, updates, jumps, switches, opens, compares = values
        require(min(values) >= 0 and max(switches, jumps) <= starts <= updates
                and (starts > 0 or updates == 0), f"Impossible counters {key}")
        if arm == "pr" or case in ("plain", "exact"):
            require(starts == 0, f"Unexpected skipper {key}")
        if case == "exact":
            require(opens == 0, "Unexpected postings for exact counts")
        if case == "switch":
            require(opens == 2000 and compares == (98304 if arm == "pr" else 49152)
                    and (arm == "pr" or starts == jumps == switches == 4),
                    "Missing positive control")
        result[key] = values, digest
    require(result.keys() == {(a, c) for a in ARMS for c in CASES}, "Missing probes")
    for case in CASES:
        require(result["pr", case][1] == result["fallback", case][1], f"Oracle differs for {case}")
    require(len({result["pr", c][1] for c in ("plain", "shuffled", "exact")}) == 1,
            "Unmatched shuffled oracles")
    return {key: values for key, (values, _) in result.items()}


def measurements(folder):
    # Each sample aggregates four sessions. Keep each fork intact when pairing arms.
    forks = rows(folder / "forks.csv", "round,position,arm,checked,gcs,gc_ms,jit_ms,steal_pct,throttled_us")
    samples = rows(folder / "samples.csv.gz", "round,position,arm,case,batch,wall_ns,cpu_ns,bytes")
    data = {(a, c): [] for a in ARMS for c in CASES}
    diagnostics = []
    for r in range(1, ROUNDS + 1):
        for position, arm in enumerate(ARMS if r % 2 else ARMS[::-1], 1):
            prefix = [str(r), str(position), arm]
            fork = next(forks, [])
            require(len(fork) == 9 and fork[:3] == prefix, f"Expected fork {prefix}")
            checked, gcs, gc_ms, jit_ms = map(int, fork[3:7])
            steal, throttled = float(fork[7]), int(fork[8])
            require(checked == CHECKED and min(gcs, gc_ms, jit_ms, throttled) >= 0
                    and 0 <= steal <= 100, f"Invalid check count or diagnostics {prefix}")
            diagnostics.append((steal, throttled, gcs, gc_ms, jit_ms))
            for case in CASES:
                data[arm, case].append([])
            for batch in range(BATCHES):
                shift = (r - 1 + batch) % len(CASES)
                for case in CASES[shift:] + CASES[:shift]:
                    label = prefix + [case, str(batch)]
                    row = next(samples, [])
                    require(len(row) == 8 and row[:5] == label, f"Expected sample {label}")
                    wall, cpu, allocated = map(int, row[5:])
                    require(min(wall, cpu, allocated) > 0, f"Invalid measurement {label}")
                    data[arm, case][-1].append((wall / 1000 / SESSIONS, cpu / 1000 / SESSIONS,
                                               allocated / 1024 / SESSIONS))
    require(next(forks, None) is None and next(samples, None) is None, "Extra forks or samples")
    return data, diagnostics


def timing_table(out, data, column, title):
    out.extend([f"## {title}", "",
                "| Case | PR | Fallback | Paired ratio | Min–max | Fallback lower |",
                "|---|---:|---:|---:|---:|---:|"])
    for case in CASES:
        pr, fallback = ([fmean(x[column] for x in fork) for fork in data[arm, case]]
                        for arm in ARMS)
        ratios = [b / a for a, b in zip(pr, fallback, strict=True)]
        out.append(f"| {case} | {median(pr):,.1f} | {median(fallback):,.1f} | {median(ratios):.3f} "
                   f"| {min(ratios):.3f}–{max(ratios):.3f} | {sum(r < 1 for r in ratios)}/{ROUNDS} |")
    out.append("")


def sensitivity(out, data):
    out.extend(["<details>", "<summary>Elapsed ratios by launch order and sensitivity to stalls</summary>", "",
                "Each list shows paired elapsed ratios in round order, split by which arm ran first. "
                "The last column recomputes the median paired ratio using the median batch time "
                "in each JVM instead of its mean. No batch was discarded.", "",
                "| Case | PR first | Fallback first | Batch median check |",
                "|---|---|---|---:|"])
    for case in CASES:
        means, medians = [], []
        for pr, fallback in zip(data["pr", case], data["fallback", case], strict=True):
            a, b = ([row[0] for row in fork] for fork in (pr, fallback))
            means.append(f"{fmean(b) / fmean(a):.3f}")
            medians.append(median(b) / median(a))
        out.append(f"| {case} | {', '.join(means[::2])} | {', '.join(means[1::2])} "
                   f"| {median(medians):.3f} |")
    out.extend(["", "</details>", ""])


def report(folder):
    env = environment(folder)
    counters = probes(folder)
    data, diagnostics = measurements(folder)
    out = ["# Temporary skipper vs Lucene #17069", "",
           "Both versions run the Apache patch. Fallback can use a doc-values skip index "
           "while opening postings would cost too much. The first five rows use GeoNames. "
           "Plain uses shuffled records without a skip index. Source, ordered and shuffled "
           "use a skip index in file order, name order within each segment and shuffled order. "
           "Exact uses the shuffled index with a 10,000-hit counting threshold.", "",
           "One session reads three pages of 250 hits. The synthetic switch control reads one page. "
           "Compare within a row. PR and fallback are medians of fresh JVM means. "
           "The paired ratio divides the fallback mean by the PR mean within each round, "
           "then takes the median. **Below 1 favors fallback.** The range covers every pair.", "",
           f"{ROUNDS} pairs, alternating which JVM ran first. Each JVM ran {WARM} warmup and "
           f"{BATCHES} measured batches of {SESSIONS} sessions per case. "
           f"The runner checked {CHECKED * len(diagnostics):,} ranked positions including warmups. "
           "All timed batches count. The rounds are the units of comparison.", ""]
    timing_table(out, data, 0, "Elapsed µs per session")
    sensitivity(out, data)
    timing_table(out, data, 1, "Search thread CPU µs per session")
    timing_table(out, data, 2, "Search thread allocations in KiB per session")
    out.extend(["## Untimed checks", "",
                "Each row covers four sessions per arm in separate instrumented JVMs. "
                "Both arms checked every hit against the same expected results. "
                "Starts, updates, jumps and handoffs count only fallback. "
                "Jumps count the first effective skip per activation. An update need not skip anything.", "",
                "| Case | Starts | Updates | Jumps | Handoffs | Lists PR → fallback | Comparisons PR → fallback |",
                "|---|---:|---:|---:|---:|---:|---:|"])
    for case in CASES:
        opens, compares = counters["pr", case][-2:]
        a, b, c, d, e, f = counters["fallback", case]
        out.append(f"| {case} | {a} | {b:,} | {c} | {d} | {opens:,} → {e:,} | {compares:,} → {f:,} |")
    steal, throttled, gcs, gc_ms, jit_ms = zip(*diagnostics)
    throttle = (f"Reported cgroup throttling totaled {sum(throttled) / 1000:,.1f} ms."
                if env["throttle_available"] else "Cgroup throttling was unavailable.")
    out.extend(["", "## Noise and drift", "",
                f"Reported CPU steal ranged from {min(steal):.1f}% to {max(steal):.1f}%. "
                f"{throttle} "
                f"JVMs recorded {sum(gcs)} collections ({sum(gc_ms):,} ms) and {sum(jit_ms):,} ms "
                "of compilation. Scheduling and compilation can distort elapsed time. "
                "Thread CPU excludes work on other threads. These figures describe local Lucene "
                "searches and cannot predict production latency.", "",
                "Last half / first half mean elapsed time within a JVM. Above 1 means a slower "
                "second half. Each cell gives the median and range across JVMs.", "",
                "| Case | PR | Fallback |", "|---|---:|---:|"])
    for case in CASES:
        cells = []
        for arm in ARMS:
            ratios = []
            for fork in data[arm, case]:
                wall = [x[0] for x in fork]
                ratios.append(fmean(wall[BATCHES // 2:]) / fmean(wall[:BATCHES // 2]))
            cells.append(f"{median(ratios):.2f} ({min(ratios):.2f}–{max(ratios):.2f})")
        out.append(f"| {case} | {cells[0]} | {cells[1]} |")
    text = "\n".join(out) + "\n"
    saved = folder / "summary.md"
    if saved.exists():
        require(saved.read_bytes() == text.encode(), "Saved summary differs from replay")
    return text


if __name__ == "__main__":
    print(report(Path(sys.argv[1])), end="")
