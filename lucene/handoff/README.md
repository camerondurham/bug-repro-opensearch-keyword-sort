# Should Lucene use a skipper while postings are too expensive?

**These results don’t justify enabling the fallback by default.** The ordinary keyword field has no skip index. With one enabled, the prototype made 1,644 skipper updates on shuffled records without saving a comparison. It allocated 7.2% more per three-page session.

| GeoNames input | Primary comparisons saved across four sessions | Extra search-thread allocation per session |
|---|---:|---:|
| Ordinary keyword, shuffled | 0 | 0 |
| Skip index, file order | 0 | 24.2 KiB (+7.3%) |
| Skip index, ordered | 23,018 (42.7%) | 11.5 KiB (+3.5%) |
| Skip index, shuffled | 0 | 23.9 KiB (+7.2%) |
| Skip index, exact count | 0 | 0 |

No GeoNames query switched to postings. Only the synthetic control did. There it halved comparisons and allocated 1.0% more. Allocation means bytes allocated by the search thread, independent of how much memory remained live.

[Replayable report](evidence/summary.md) · [Experiment](fallback.patch) · [Counters](evidence/probes.csv) · [Source and input hashes](evidence/environment.json)

![Difference in elapsed time between the temporary skipper and Apache patch in all eight paired rounds](pairs.svg)

**Timing is inconclusive.** In each row the fallback was faster in four pairs and slower in four. Even the no-skip control ranged from 23% faster to 51% slower. The shared VM reported 33–44% CPU steal. The median changes are too small relative to that variation to support a latency claim.

## What changed from the first benchmark?

The [original OpenSearch report](https://github.com/opensearch-project/OpenSearch/issues/23162) describes routed `search_after` with two keyword sorts. The [198k reproduction](../README.md) intentionally reduced this to the first page of a keyword and a number. This follow-up models the search **after routing has picked a shard**. Each session requests 250 hits, then uses the last hit’s two sort values to fetch pages two and three.

[OpenSearch 3.8's standard keyword mapper](https://github.com/opensearch-project/OpenSearch/blob/3.8.0/server/src/main/java/org/opensearch/index/mapper/KeywordFieldMapper.java#L919-L932) uses the [ordinary doc-values constructor](https://github.com/apache/lucene/blob/releases/lucene/10.5.0/lucene/core/src/java/org/apache/lucene/document/SortedSetDocValuesField.java#L48-L78). The `plain` control follows that choice. Other rows explicitly add a range skip index to the very same field as the postings. This distinction matters when interpreting the [maintainer's question](https://github.com/apache/lucene/pull/17069#issuecomment-7522352704).

Both versions start with [Apache a4c88f2](https://github.com/apache/lucene/blob/a4c88f2210c5109ef4b1a47b17e61737c9cb115f/lucene/core/src/java/org/apache/lucene/search/comparators/TermOrdValComparator.java#L625-L646). The [experimental change](fallback.patch) reuses Lucene’s block skipper only when the remaining-document check rejects an otherwise eligible range. It requires a dense, single-valued field and a skip index. It leaves the 1,024-term cap intact, checks affordability on each update and switches to postings once eligible. This differs from choosing a strategy permanently at 128 total values per segment.

## Data and controls

The input is the [GeoNames Ireland sample](https://github.com/apache/lucene/blob/10c5ea05efd9292b41f92b7acbdc6c27da43c167/lucene/spatial-extras/src/test-files/data/geonames-IE.txt) from Lucene's pinned source archive, credited to [GeoNames](https://www.geonames.org/). All 22,929 rows are indexed. There are 19,705 distinct names and two unmerged segments of 11,464 and 11,465 documents. Names and IDs are keywords ordered by UTF-8 bytes. IDs are unique. Both Ballingarry and Ballymore House span positions 500 and 501 in their respective queries, so the second sort key matters across pages.

Each batch runs four feature-class filters, one session each. They match 8,374 populated places, 5,147 sites, 2,876 water features and 3,080 terrain features. These are real place names with a simulated request mix. A feature class stands in for a tenant filter.

| Case | Physical order within each segment | Purpose |
|---|---|---|
| plain | Deterministic shuffle, no skip index | Check the field layout used by default in OpenSearch 3.8 |
| source | Original file order | Test the records as supplied |
| ordered | Name then ID | Favor skipping without enabling Lucene index-sort early termination |
| shuffled | Same rows and order as plain | Expose unsuccessful skipper work |
| exact | Same index files as shuffled | A 10,000-hit threshold exceeds every filter count |
| switch | Synthetic, 49,152 unique names | Force a real handoff and check the late winners |

The first five rows preserve segment membership. Shuffle order uses SHA-256 of `17069/` followed by the GeoNames ID. The initial hit threshold is 1 except in `exact`. Lucene accounts for at least the page size before pruning. Each next page uses [OpenSearch's sort-value cursor convention](https://github.com/opensearch-project/OpenSearch/blob/3.8.0/server/src/main/java/org/opensearch/search/searchafter/SearchAfterBuilder.java#L124-L149). Query caching is off.

The switch control runs four copies of a single-page query. Its first 250 hits span 1,000 possible terms, requiring 64,000 documents under the PR's cost rule. Only 48,902 remain. Better hits narrow the range to 500 terms with 32,518 documents left, enough to open postings. All winners are later, at document IDs 32,768 through 33,017. This is a mechanism check, separate from the public-data workload.

## Reproduce from the repository root

```bash
# Offline with Python 3.10+
python3 lucene/handoff/replay.py lucene/handoff/evidence
python3 lucene/handoff/plot.py lucene/handoff/evidence | cmp - lucene/handoff/pairs.svg
python3 -m unittest -v test_handoff

# Fresh Linux runs in new directories with JDK 25, curl, tar, sha256sum, patch and taskset
bash lucene/run.sh artifacts/pages-smoke --handoff-smoke
bash lucene/run.sh artifacts/pages --handoff
python3 lucene/handoff/replay.py artifacts/pages/output
python3 lucene/handoff/check_order.py artifacts/pages
```

Run on an idle machine. The smoke run checks execution only. The full command verifies the upstream archive and comparator hashes, builds core once and uses separate JVMs for counters and timing. The same physical indexes serve both variants and are hashed before and after. Each JVM verifies the nested postings class it loaded. The two implementations share the same outer class hash.

The final command independently cross-checks all 12,000 GeoNames positions across four physical layouts with SQLite. It checks each segment against the source file, then pages by SQL offset and compares the resulting ordered IDs and both sort values with the recorded digest.

[Pages.java](Pages.java) times collector construction, search and cursor creation. All skipper setup and updates are inside the clock. After each batch the harness checks every document ID, both sort values and the hit-count relation against [Python's independent ordering](run.py). It also rejects an intentionally corrupted document ID. The saved digest identifies the expected rows. Ranking checks happen during the live run. Offline replay verifies the captured evidence and regenerates the tables.

Eight pairs of serial JVMs alternate which variant runs first. Each uses one pinned logical CPU, a fixed 512 MiB heap, serial GC and synchronous compilation. Each case has 128 warmup batches, then 96 measured batches. The six cases rotate their starting order. Reported ratios pair whole JVM means, with no exclusions. Compare the [raw samples](evidence/samples.csv.gz), [JVM diagnostics](evidence/forks.csv), [untimed counters](evidence/probes.csv) and [environment](evidence/environment.json). CPU steal measures time the hypervisor withheld from the pinned CPU over each entire process. GC and compiler deltas cover the measurement phase, including checks between batches.

This is a single-reader, warm Lucene test. It excludes routing, network, fetch, concurrent load and the cost of building the extra index. [Lucene recommends luceneutil](https://github.com/apache/lucene/blob/a4c88f2210c5109ef4b1a47b17e61737c9cb115f/CONTRIBUTING.md#benchmarking). Its [stock title setup](https://github.com/mikemccand/luceneutil/blob/0ab8cb6223a63e2165a79fc5da1ddbea7bb9981f/src/main/perf/BenchDoc.java#L73-L104) uses separate fields for the indexed title and the skipper. This targeted test puts both on one field. A quiet-host repeat and standard benchmark coverage are still needed before recommending a Lucene change.
