# Should keyword sort skip postings on high-cardinality segments?

**[Follow-up with two keyword sorts and three pages](handoff/README.md)** · Test a temporary doc-values skipper against the Apache PR using GeoNames records, OpenSearch-style cursors and a separate control that forces a switch to postings. [Paired timings and counters](handoff/evidence/summary.md)

[Lucene #17069](https://github.com/apache/lucene/pull/17069) avoided all 22,794 postings list opens on the [198k fixture](../repro.py). With one million unique keys in one segment, it opened 1,024 lists and the collector reported 287,115 hits versus 1,000,000 with a fixed cutoff.

Median milliseconds per search, **[original run](evidence/run-1/summary.md) / [repeat with this runner](evidence/run-2/summary.md)**. Compare columns within each run.

| Case | Base | Limit 128 | PR | Select at 128 |
|---|---:|---:|---:|---:|
| 198k shuffled, 18 shards | 44.85 / 65.26 | 17.22 / 30.47 | 14.48 / 21.73 | 14.46 / 21.03 |
| Same index, 10k threshold | 15.36 / 20.56 | 14.58 / 18.39 | 15.24 / 24.29 | 14.93 / 23.09 |
| 1M shuffled, 1 segment | 5.27 / 7.25 | 7.22 / 9.64 | 4.00 / 6.15 | 7.32 / 9.60 |

The PR was about 3× faster than base on the 198k fixture with early pruning. At 10k it was slower in the repeat. It beat Select on the 1M case in 7 of 8 rounds. The exception was 16.61 ms vs 9.41 ms.

**Limit 128** allows postings when the competitive range shrinks to 128 terms or fewer. It still opened 1,790 lists across 14 segments on the 198k fixture. **Select at 128** is my interpretation of [the Dec 8 suggestion](https://github.com/apache/lucene/pull/17069#issuecomment-7522352704). It checks total distinct values once per segment and, above 128, uses a doc-values skipper if available. Base, PR and Select retain the default limit of 1024.

## Reproduce from the repo root

Replay needs Python 3.10+. Fresh runs need Linux, Bash, JDK 25, curl, tar, sha256sum, room for a 2 GiB heap and a new work directory.

```bash
python3 lucene/replay.py lucene/evidence/run-1
python3 lucene/replay.py lucene/evidence/run-2
bash lucene/run.sh artifacts/lucene-smoke --smoke
bash lucene/run.sh artifacts/lucene-full
```

[run.sh](run.sh) verifies downloads and builds [base 10c5ea0](https://github.com/apache/lucene/tree/10c5ea05efd9292b41f92b7acbdc6c27da43c167). [bench.py](bench.py) swaps in the [PR comparator at a4c88f2](https://github.com/apache/lucene/blob/a4c88f2210c5109ef4b1a47b17e61737c9cb115f/lucene/core/src/java/org/apache/lucene/search/comparators/TermOrdValComparator.java#L625-L646), the only production change. See `output/` under the work directory for samples and separate untimed probes.

## What was timed

- [Trial.java](Trial.java) searches shards serially for the first 250 hits per shard, filtering by tenant and sorting by keyword then long. All 36 segment sizes match the stock fixture. Each search checks local doc IDs and both sort keys outside the timer. No HTTP, fetch, cross-shard merge or `search_after`.
- Collector threshold 1 (effectively 250) models [OpenSearch counting a term separately](https://github.com/opensearch-project/OpenSearch/blob/3.8.0/server/src/main/java/org/opensearch/search/query/TopDocsCollectorContext.java#L471-L482). The 10k row delays pruning on the same files. The original runs didn't record which applied.
- Four fresh JVMs per variant, balanced variant order, fixed case order, 100 warmups and 100 samples per case. Each cell uses the median of JVM medians. The reports include skip-index cases. Ordered timings drifted even after 500 warmups in the first run.
