# Temporary skipper vs Lucene #17069

Both versions run the Apache patch. Fallback can use a doc-values skip index while opening postings would cost too much. The first five rows use GeoNames. Plain uses shuffled records without a skip index. Source, ordered and shuffled use a skip index in file order, name order within each segment and shuffled order. Exact uses the shuffled index with a 10,000-hit counting threshold.

One session reads three pages of 250 hits. The synthetic switch control reads one page. Compare within a row. PR and fallback are medians of fresh JVM means. The paired ratio divides the fallback mean by the PR mean within each round, then takes the median. **Below 1 favors fallback.** The range covers every pair.

8 pairs, alternating which JVM ran first. Each JVM ran 128 warmup and 96 measured batches of 4 sessions per case. The runner checked 57,344,000 ranked positions including warmups. All timed batches count. The rounds are the units of comparison.

## Elapsed µs per session

| Case | PR | Fallback | Paired ratio | Min–max | Fallback lower |
|---|---:|---:|---:|---:|---:|
| plain | 7,043.1 | 7,195.9 | 1.032 | 0.767–1.510 | 4/8 |
| source | 6,977.5 | 6,931.4 | 1.026 | 0.751–1.465 | 4/8 |
| ordered | 2,856.3 | 2,797.2 | 1.018 | 0.747–1.395 | 4/8 |
| shuffled | 7,195.3 | 7,131.6 | 1.014 | 0.843–1.658 | 4/8 |
| exact | 7,154.9 | 7,019.3 | 0.991 | 0.892–1.512 | 4/8 |
| switch | 1,316.9 | 1,289.4 | 1.031 | 0.722–1.429 | 4/8 |

<details>
<summary>Elapsed ratios by launch order and sensitivity to stalls</summary>

Each list shows paired elapsed ratios in round order, split by which arm ran first. The last column recomputes the median paired ratio using the median batch time in each JVM instead of its mean. No batch was discarded.

| Case | PR first | Fallback first | Batch median check |
|---|---|---|---:|
| plain | 0.767, 0.960, 1.510, 0.850 | 1.098, 0.971, 1.094, 1.109 | 1.029 |
| source | 0.751, 0.966, 1.465, 0.986 | 1.085, 0.898, 1.067, 1.077 | 1.023 |
| ordered | 0.747, 0.876, 1.395, 0.863 | 1.093, 0.960, 1.077, 1.096 | 1.008 |
| shuffled | 0.843, 0.963, 1.658, 0.904 | 1.065, 0.962, 1.105, 1.112 | 1.053 |
| exact | 0.916, 0.911, 1.512, 0.892 | 1.051, 0.931, 1.063, 1.281 | 1.009 |
| switch | 0.722, 0.883, 1.429, 0.739 | 1.260, 0.949, 1.112, 1.165 | 1.023 |

</details>

## Search thread CPU µs per session

| Case | PR | Fallback | Paired ratio | Min–max | Fallback lower |
|---|---:|---:|---:|---:|---:|
| plain | 7,006.4 | 7,149.3 | 1.022 | 0.789–1.514 | 4/8 |
| source | 6,948.9 | 6,771.9 | 1.018 | 0.780–1.468 | 4/8 |
| ordered | 2,835.3 | 2,787.6 | 1.025 | 0.767–1.372 | 4/8 |
| shuffled | 7,186.7 | 7,101.2 | 1.017 | 0.851–1.669 | 4/8 |
| exact | 7,145.7 | 6,996.0 | 0.991 | 0.892–1.510 | 4/8 |
| switch | 1,196.9 | 1,164.4 | 0.966 | 0.724–1.394 | 5/8 |

## Search thread allocations in KiB per session

| Case | PR | Fallback | Paired ratio | Min–max | Fallback lower |
|---|---:|---:|---:|---:|---:|
| plain | 330.9 | 330.9 | 1.000 | 1.000–1.000 | 0/8 |
| source | 333.1 | 357.2 | 1.073 | 1.073–1.073 | 0/8 |
| ordered | 326.3 | 337.8 | 1.035 | 1.035–1.035 | 0/8 |
| shuffled | 331.6 | 355.5 | 1.072 | 1.072–1.072 | 0/8 |
| exact | 331.6 | 331.6 | 1.000 | 1.000–1.000 | 0/8 |
| switch | 1,814.2 | 1,832.5 | 1.010 | 1.010–1.010 | 0/8 |

## Untimed checks

Each row covers four sessions per arm in separate instrumented JVMs. Both arms checked every hit against the same expected results. Starts, updates, jumps and handoffs count only fallback. Jumps count the first effective skip per activation. An update need not skip anything.

| Case | Starts | Updates | Jumps | Handoffs | Lists PR → fallback | Comparisons PR → fallback |
|---|---:|---:|---:|---:|---:|---:|
| plain | 0 | 0 | 0 | 0 | 0 → 0 | 55,237 → 55,237 |
| source | 11 | 1,662 | 0 | 0 | 0 → 0 | 55,426 → 55,426 |
| ordered | 11 | 792 | 11 | 0 | 0 → 0 | 53,896 → 30,878 |
| shuffled | 11 | 1,644 | 0 | 0 | 0 → 0 | 55,237 → 55,237 |
| exact | 0 | 0 | 0 | 0 | 0 → 0 | 55,237 → 55,237 |
| switch | 4 | 1,000 | 4 | 4 | 2,000 → 2,000 | 98,304 → 49,152 |

## Noise and drift

Reported CPU steal ranged from 33.2% to 43.8%. Reported cgroup throttling totaled 317.0 ms. JVMs recorded 152 collections (1,400 ms) and 213 ms of compilation. Scheduling and compilation can distort elapsed time. Thread CPU excludes work on other threads. These figures describe local Lucene searches and cannot predict production latency.

Last half / first half mean elapsed time within a JVM. Above 1 means a slower second half. Each cell gives the median and range across JVMs.

| Case | PR | Fallback |
|---|---:|---:|
| plain | 1.02 (0.98–1.33) | 1.02 (0.66–1.24) |
| source | 1.06 (0.80–1.28) | 0.96 (0.73–1.23) |
| ordered | 1.04 (0.92–1.29) | 1.00 (0.66–1.15) |
| shuffled | 1.03 (0.86–1.25) | 1.00 (0.66–1.15) |
| exact | 1.12 (0.97–1.25) | 1.02 (0.63–1.22) |
| switch | 1.04 (0.86–1.30) | 0.90 (0.60–1.06) |
