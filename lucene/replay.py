"""Validate a saved comparison and print its Markdown summary without starting Java."""
import csv
import gzip
import json
from pathlib import Path
from statistics import median
import sys

from bench import ARMS, CASES, FOLLOWUP, HEADER, ORDERS, PROBES

HERE = Path(__file__).resolve().parent


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_fixture(folder):
    environment = (folder / "environment.txt").read_text().splitlines()
    require(environment[:2] == [
        "Base 10c5ea05efd9292b41f92b7acbdc6c27da43c167",
        "Head a4c88f2210c5109ef4b1a47b17e61737c9cb115f",
    ], "Unexpected Lucene revisions")
    rows = list(csv.reader((folder / "layout.csv").read_text().splitlines()))
    require(len(rows) == 55 and rows[-1] == ["large", "0", "1000000", "1000000", "0"],
            "Unexpected index layout")
    for index, shape in enumerate(("repro", "dv", "dvOrdered")):
        group = rows[18 * index:18 * (index + 1)]
        for i, (case, shard, total, a, b) in enumerate(group):
            require((case, int(shard)) == (shape, i) and int(total) == int(a) + int(b)
                    and min(int(a), int(b)) > 128, f"Unexpected layout for {shape} shard {i}")
        require(sum(int(r[2]) for r in group) == 198000 and sum(int(r[3]) for r in group) == 100000,
                f"Unexpected document split for {shape}")
    require([r[1:] for r in rows[:18]] == [r[1:] for r in rows[18:36]], "DV layout differs")

    # Compare both segment counts per shard with the original stock OpenSearch evidence.
    for version in ("2.19.0", "3.8.0"):
        saved = json.loads((HERE.parent / "results" / "raw" / f"{version}.json").read_text())
        require(len(saved["cells"]) == 4, f"Missing reference cells for {version}")
        for cell in saved["cells"]:
            for snapshot in ("layout_before", "layout_after"):
                segments = cell[snapshot]["segments"]
                for _, shard, _, a, b in rows[:18]:
                    expected = {"_" + str(i): {"num_docs": int(n), "deleted_docs": 0}
                                for i, n in enumerate((a, b))}
                    require(segments[shard] == expected, f"Layout mismatch for {version} shard {shard}")


def read_probes(folder):
    with (folder / "probes.csv").open() as f:
        reader = csv.DictReader(f)
        require(reader.fieldnames == PROBES.split(","), "Unexpected probe columns")
        probes = {}
        for row in reader:
            key = row.pop("arm"), row.pop("case")
            values = {k: int(v) for k, v in row.items()}
            require(key not in probes and min(values.values()) >= 0, f"Invalid probe {key}")
            probes[key] = values
    require(probes.keys() == {(a, c) for a in ARMS for c in CASES}, "Incomplete probe matrix")
    return probes


def read_samples(path, probes, orders, cases, warmups):
    """Enforce the exact process order and complete sequence, including all warmups."""
    runs = {(a, c): [] for a in ARMS for c in cases}
    with gzip.open(path, "rt", newline="") as f:
        rows = csv.reader(f)
        require(next(rows, None) == HEADER.split(","), f"Unexpected header in {path}")
        for repeat, order in enumerate(orders, 1):
            for pos, arm in enumerate(order.split(), 1):
                for case in cases:
                    block = []
                    for i in range(-warmups, 100):
                        row = next(rows, [])
                        label = [str(repeat), str(pos), arm, case, str(i)]
                        require(len(row) == 7 and row[:5] == label, f"Expected {label} in {path}")
                        require(int(row[5]) > 0 and int(row[6]) == probes[arm, case]["collected"],
                                f"Invalid time or hit count at {label}")
                        if i >= 0:
                            block.append(int(row[5]) / 1e6)
                    runs[arm, case].append(block)
        require(next(rows, None) is None, f"Extra rows in {path}")
    return runs


def timings(runs, cases):
    for case in cases:
        base = list(map(median, runs["base", case]))
        for arm in ARMS:
            blocks = runs[arm, case]
            times = list(map(median, blocks))
            paired = [a / b for a, b in zip(base, times, strict=True)]
            values = ", ".join(f"{v:.3f}" for v in times)
            ratios = ", ".join(f"{v:.2f}" for v in paired)
            halves = ", ".join(f"{median(b[:50]):.2f} / {median(b[50:]):.2f}" for b in blocks)
            print(f"| {case} | {arm} | {median(times):.3f} | {values} | {ratios} | {halves} |")


def report(folder):
    check_fixture(folder)
    probes = read_probes(folder)
    main = read_samples(folder / "samples.csv.gz", probes, ORDERS, CASES, 100)
    followup = read_samples(folder / "ordered.csv.gz", probes, FOLLOWUP, ("dvOrdered",), 500)
    print("# Lucene keyword sort\n")
    print("Milliseconds per serial search across all shards. Each JVM contributes one median of 100")
    print("measurements. Ratios pair JVMs by round. Values above 1 favor the tested variant.\n")
    for title, runs, cases in [("Main run", main, CASES),
                               ("Isolated ordered follow-up", followup, ("dvOrdered",))]:
        print(f"## {title}\n")
        print("| Case | Variant | Median (ms) | JVM medians | Base / variant | First / last 50 by JVM |")
        print("|---|---|---:|---|---|---|")
        timings(runs, cases)
        print()
    print("## Untimed probes per search\n")
    print("Reported hits may be lower bounds. Each probe runs once in a separate instrumented JVM.\n")
    print("| Case | Variant | Lists opened | Rebuilds | Lazy removals | Skipper leaves | Reported hits |")
    print("|---|---|---:|---:|---:|---:|---:|")
    for case in CASES:
        for arm in ARMS:
            p = probes[arm, case]
            print(f"| {case} | {arm} | {p['lists']:,} | {p['rebuilds']:,} | {p['lazy_pops']:,} |"
                  f" {p['skipper_leaves']} | {p['collected']:,} |")


if __name__ == "__main__":
    report(Path(sys.argv[1]))
