"""Build comparator variants, probe them once, then time uninstrumented JVMs."""
import csv
import gzip
import os
from pathlib import Path
import subprocess
import sys

CORE = Path("base/lucene/core/src/java/org/apache/lucene/search/comparators")
OUTPUT = Path("output")
JAVA = ["java", "-Xms2g", "-Xmx2g", "-XX:ActiveProcessorCount=2", "--enable-native-access=ALL-UNNAMED"]
ARMS = {"base": ("base", 1024), "cap": ("base", 128), "pr": ("pr", 1024), "select": ("select", 1024)}
CASES = ("repro", "late", "dv", "dvOrdered", "large")
ORDERS = ("base cap select pr", "pr select cap base", "cap pr base select", "select base pr cap")
FOLLOWUP = ("pr select cap base", "base cap select pr")
HEADER = "round,position,arm,case,iteration,ns,collected"
PROBES = "arm,case,inits,lists,rebuilds,lazy_pops,skipper_leaves,postings_leaves,collected"


def replace_once(text, token, replacement):
    if text.count(token) != 1:
        raise ValueError(f"Expected one occurrence of {token!r} in pinned comparator")
    return text.replace(token, replacement)


def instrument(code, is_pr):
    # A probe JVM executes a single search per shard per case on one thread.
    marker = "public class TermOrdValComparator extends FieldComparator<BytesRef> {"
    code = replace_once(code, marker, marker + """
  static long inits, lists, rebuilds, removed, skippers, postingsLeaves;
  public static String report() {
    String s = inits+","+lists+","+rebuilds+","+removed+","+skippers+","+postingsLeaves;
    inits = lists = rebuilds = removed = skippers = postingsLeaves = 0;
    return s;
  }
""")
    counters = {
        "init(minOrd, maxOrd);": "inits++; lists += size;",
        "competitiveState = new SkipperBasedCompetitiveState": "skippers++;",
        "terms = context.reader().terms(field);": "postingsLeaves++;",
    }
    if is_pr:
        counters["disjunction.pop();"] = "removed++;"
    else:
        counters["disjunction.clear();"] = "rebuilds++;"
    for token, prefix in counters.items():
        code = replace_once(code, token, prefix + " " + token)
    return code


def compile_variants():
    name = "TermOrdValComparator.java"
    base = (CORE / name).read_text()
    pr = (Path("tmp") / name).read_text()
    # One interpretation of the Dec 8 suggestion. All indexed values also have doc values.
    indexed = "fieldInfo.getIndexOptions() != IndexOptions.NONE"
    select = replace_once(base, indexed, indexed + " && termsIndex.getValueCount() <= 128")
    for variant, source in (("base", base), ("pr", pr), ("select", select)):
        for probe in (False, True):
            dest = Path("classes", ("probe-" if probe else "") + variant)
            dest.mkdir()
            path = dest / name
            path.write_text(instrument(source, variant == "pr") if probe else source)
            subprocess.run(["javac", "-encoding", "UTF-8", "-cp", "classes/core",
                            "-d", dest, path], check=True)


def search(arm, cases, warmups, samples, probe=False):
    variant, limit = ARMS[arm]
    overlay = ("probe-" if probe else "") + variant
    cp = f"classes/{overlay}{os.pathsep}classes/core"
    flags = ["-Dprobe=true", "-ea"] if probe else []
    command = JAVA + flags + ["-cp", cp, "Trial", "indexes", str(limit), str(warmups),
                              str(samples), ",".join(cases)]
    with (OUTPUT / "jvm.log").open("a") as log:
        raw = subprocess.check_output(command, text=True, stderr=log)
    return list(csv.reader(raw.splitlines()))


def probe_counts():
    counts = {}
    with (OUTPUT / "probes.csv").open("x", newline="") as f:
        f.write(PROBES + "\n")
        writer = csv.writer(f, lineterminator="\n")
        for arm in ARMS:
            rows = search(arm, CASES, 0, 1, probe=True)
            if len(rows) != 2 * len(CASES):
                raise ValueError("Incomplete probe run")
            for case, hit, metrics in zip(CASES, rows[::2], rows[1::2], strict=True):
                if hit[0] != case or metrics[0] != case or len(metrics) != 7:
                    raise ValueError(f"Unexpected probe output for {arm} {case}")
                counts[arm, case] = hit[-1]
                writer.writerow([arm, *metrics, hit[-1]])
    return counts


def measure(filename, counts, orders, cases, warmups, samples):
    with gzip.open(OUTPUT / filename, "xt", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(HEADER.split(","))
        for repeat, order in enumerate(orders, 1):
            for pos, arm in enumerate(order.split(), 1):
                rows = search(arm, cases, warmups, samples)
                expected = ((case, str(i)) for case in cases for i in range(-warmups, samples))
                for row, (case, iteration) in zip(rows, expected, strict=True):
                    if row[:2] != [case, iteration] or row[-1] != counts[arm, case]:
                        raise ValueError(f"Unexpected timing or hit count for {arm} {case}")
                    writer.writerow([repeat, pos, arm, *row])
                print(filename, repeat, arm, flush=True)


if __name__ == "__main__":
    compile_variants()
    counts = probe_counts()
    if sys.argv[1:] == ["--smoke"]:
        measure("smoke.csv.gz", counts, ORDERS[:1], CASES, 1, 1)
    else:
        measure("samples.csv.gz", counts, ORDERS, CASES, 100, 100)
        measure("ordered.csv.gz", counts, FOLLOWUP, ("dvOrdered",), 500, 100)
