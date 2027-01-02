"""Cross-check the Python expected results in a completed work directory using SQLite."""
from csv import DictReader
from hashlib import sha256
from pathlib import Path
import sqlite3
import sys

if __package__:
    from . import replay
else:
    import replay


def verify(work):
    output = work / "output"
    replay.report(output)
    with (output / "probes.csv").open() as f:
        digests = {row["case"]: row["digest"] for row in DictReader(f)}
    source = work / "base/lucene/spatial-extras/src/test-files/data/geonames-IE.txt"
    replay.require(sha256(source.read_bytes()).hexdigest() == replay.INPUTS[source.name], "Source changed")
    original = [b"\t".join((r[6], r[1], r[0])) for r in
                (line.split(b"\t") for line in source.read_bytes().splitlines())]
    for layout in ("plain", "source", "ordered", "shuffled"):
        data = (work / (layout + ".tsv")).read_bytes().splitlines()
        for segment in (slice(0, 11464), slice(11464, None)):
            replay.require(sorted(data[segment]) == sorted(original[segment]), "Segment population changed")
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE places (category BLOB, name BLOB, uid BLOB UNIQUE)")
        db.executemany("INSERT INTO places VALUES (?, ?, ?)", (line.split(b"\t") for line in data))
        digest = sha256()
        for category in (b"P", b"S", b"H", b"T"):
            count, = db.execute("SELECT count(*) FROM places WHERE category=?", (category,)).fetchone()
            digest.update(b"%s\t%d\n" % (category, count))
            for offset in (0, 250, 500):
                for row in db.execute("SELECT rowid-1, name, uid FROM places WHERE category=? "
                                      "ORDER BY name, uid LIMIT 250 OFFSET ?", (category, offset)):
                    digest.update(b"%d\t%s\t%s\n" % row)
        db.close()
        replay.require(digest.hexdigest() == digests[layout], f"Ranking mismatch for {layout}")
        print(layout, "matched all three pages for each filter")


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
