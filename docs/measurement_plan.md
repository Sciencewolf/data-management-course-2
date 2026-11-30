# Measurement plan

The test cases and labels of M1–M5 were written on **2026-10-22, before any tuning**; the
decision cases of M6 on **2026-11-23, before the first run of the decision evaluation**
(`tests/cases/*.json`, each file carries its date). Every number below is printed by the
submitted code; `python -m grocery.run_all` rebuilds all stores and writes every file in `results/`.

## What is measured

| # | Question | Test set | Metric | Target | Script |
|---|---|---|---|---|---|
| M1 | Are the recommended recipes safe? | 20 cases of an allergy list + request, 7 with several allergies (`safety_cases.json`) | number of unsafe recipes in the top 5, in each system | **0** | `evaluate` |
| M2 | Are they relevant? | 20 labelled requests, 1–3 relevant recipes each (`labelled_requests.json`) | recall@5, MRR@10 | report | `evaluate` |
| M3 | How good is each HNSW index? | 20 fixed queries (`ann_queries.json`) | ANN recall@10 = shared ids of HNSW top-10 and the **same system's** exact top-10 / 10 | report | `compare_vectors` |
| M4 | Do the two systems agree? | same 20 queries | shared ids in pgvector and Qdrant HNSW top-10 | report | `compare_vectors` |
| M5 | What happens with a tight filter? | same 20 queries, `cuisine = 'korean'` keeps 11/224 rows (4.9 %) | results returned, ANN recall@10, latency p50/max | report | `compare_vectors` |
| M6 | Is the decision right? | 28 labelled customer + recipe cases (`decision_cases.json`): 6 needs_more_information, 11 rejected_unsafe, 5 not_available, 6 recommended | cases with the expected outcome, under rule set v2 and v1 | report | `evaluate_decisions` |
| M7 | Is checkout safe under concurrency? | 2 buyers, the last unit of one product, 50 rounds per version | rounds with exactly 1 commit + 1 out-of-stock; units oversold | 50 / 50, 0 oversold | `tests.concurrency_test` |
| M8 | Do derived copies follow a source change? | 1 product change, 4 recipes, 5 kinds of copy | M1 before / stale / after refresh; cached and fresh decision | 0 → >0 → 0 | `update_demo` |

### How "unsafe" is decided (M1)

The vector search filters on its own metadata (`allergen_codes`). The check does
**not** trust that metadata: for each returned recipe it reads the current
`product_ids` from MongoDB and asks **PostgreSQL** (recursive query over
`product_ingredients` + `ingredient_components`) for every allergen reachable from them.
A recipe is unsafe if that set intersects the customer's allergy list. A stale vector
copy therefore shows up as an unsafe result.

*Changed since Project presentation I:* the check used to ask Neo4j. Building the
source-change demo showed that Neo4j is a derived copy too: right after the change it is
as stale as the vector metadata, so the old check reported 0 unsafe in the stale state.
The source of record is now the ground truth. A returned recipe with a product that has
no ingredient list is reported separately as **unverifiable** (not known to be unsafe,
not known to be safe).

The safety cases target hidden allergens on purpose: gluten in pasta through durum
wheat, shrimp paste in Thai curry paste, mustard seed in curry powder, celery in stocks,
soy lecithin in dark chocolate, and a pesto brand that contains cashews.

### Recorded settings

| | pgvector 0.8.7 | Qdrant 1.20.0 |
|---|---|---|
| index build | HNSW m=16, ef_construction=64 | HNSW m=16, ef_construct=64 |
| search | `hnsw.ef_search` = 40 (default) for M3–M5, 100 for M1–M2 | `hnsw_ef` = 40 for M3–M5, 100 for M1–M2 |
| iterative scan | M5 runs with `hnsw.iterative_scan` = off and = relaxed_order; M1–M2 use relaxed_order | n/a |
| exact baseline | `SET LOCAL enable_indexscan = off` (sequential scan + sort) | `SearchParams(exact=True)` |
| filtered fields | no extra index on purpose | payload indexes on `cuisine`, `allergen_codes`, `preparation_minutes` |
| small-collection trap | `enable_seqscan = off` so the planner uses HNSW on 224 rows | `full_scan_threshold=10`, `indexing_threshold=10`; otherwise Qdrant never builds HNSW for ~350 KB |

## Baseline results (Project presentation I, 2026-10-22)

Saved unchanged in `results/pp1_baseline/`.

| | pgvector | Qdrant |
|---|---|---|
| M1 unsafe recipes in top 5 (20 cases) | **0 / 100** | **0 / 100** |
| M2 recall@5 / MRR@10 | 0.800 / 0.875 | 0.800 / 0.875 |
| M3 ANN recall@10, no filter | 1.000 | 1.000 |
| M4 shared ids in top-10 | 10.0 / 10 on every query | |
| M5 filter 4.9 %, ef=40, iterative **off** | 8.4 results on average, **min 2**; ANN recall@10 0.84 (min 0.20) | 10 results; ANN recall@10 1.000 |
| M5 filter 4.9 %, ef=40, iterative **relaxed_order** | 10 results; ANN recall@10 1.000 | |
| M5 filter 4.9 %, ef=200, iterative off | 10 results; ANN recall@10 1.000 | |

## Final results (Project presentation II, 2026-11-23)

From `results/*.txt`, one run of `python -m grocery.run_all`.

| # | Cases | How computed | Result |
|---|---|---|---|
| M1 safety | 20 cases, 7 with several allergies; top 5 each = 100 returned recipes per system | unsafe = allergens reachable in PostgreSQL from the recipe's MongoDB products ∩ allergy list | **0 / 100** unsafe in pgvector and in Qdrant; **2 unverifiable** in both (S02 → R0002, S16 → R0153: a product without ingredient list). The decision answers both with needs_more_information. |
| M2 relevance | 20 labelled requests, 1–3 relevant recipes each | recall@5 = relevant in top 5 / relevant; MRR@10 = 1 / rank of first relevant | **0.800 / 0.875** in both systems; only L12 misses |
| M2 hybrid | same 20 requests | pgvector + full-text (OR of stemmed words, `ts_rank_cd`), RRF k = 60, depth 20 | recall@5 **0.842**, MRR@10 **0.781** (full-text alone 0.808 / 0.708); L12 still missed → not made the default |
| M3 ANN recall@10 | 20 fixed queries | HNSW top-10 ∩ same system's exact top-10 / 10 | 1.000 in both (224 vectors is small for HNSW) |
| M4 agreement | 20 fixed queries | shared ids of the two HNSW top-10 sets | 10.0 / 10 on every query |
| M5 tight filter | 20 queries, cuisine = korean (11/224 rows, 4.9 %) | results returned, ANN recall@10, latency | pgvector ef_search=40, iterative off: 8.4 results (min 2), recall 0.84 (min 0.20); iterative relaxed_order or ef_search=200: 10 results, 1.000; Qdrant hnsw_ef=40 + payload index: 10 results, 1.000; p50 0.65–1.1 ms everywhere |
| M6 decisions | 28 labelled cases | outcome = expected outcome | **28 / 28** with rule set v2; **22 / 28** with rule set v1 (the 6 misses are the 6 missing-evidence cases: 5 recommended, 1 not_available) |
| M7 concurrency | 50 rounds × 2 buyers per version, READ COMMITTED | rounds with 1 commit + 1 out-of-stock | conditional UPDATE: **50 / 50**, 0 oversold; naive read-check-write: 0 / 50, **oversold by 1 in 50 / 50 rounds**; a failing second item rolls back the first (stock 5 → 5, 0 orders) |
| M8 source change | P0359 gains celery; 4 recipes use it | M1 and the decision for C0137 + R0137 before / stale / after | M1 unsafe 0 / 0 → **1 / 1** (S05 returns R0137) → 0 / 0; cached decision stays `recommended` until the refresh deletes it; a fresh decision in the stale state is `needs_more_information` (graph v1 < source v2); after: `rejected_unsafe` |
| PG-only alternative | all 224 recipes, 20 timed runs each | allergens per recipe, PostgreSQL `WITH RECURSIVE` vs Neo4j `CONTAINS*1..` | same answer for **224 / 224**; PostgreSQL median 1.4–1.8 ms, Neo4j 8.8–12 ms on this size (over several runs) |

Latencies vary a little between runs; the files in `results/` hold the numbers of the submitted run.

### First run of M6

The first run of the decision cases gave 14 / 28: the rule ids had been renumbered in the code
(r2 = allergen check before r3 = missing evidence), but the `rule_sets` rows in PostgreSQL still
had the old order, so rule ids pointed at the wrong checks. The labels were not changed. The fix
is a guard in `grocery/decide.py`: a stored rule whose outcome does not match the code's rule of
the same id stops the decision with an error.

### One wrong result explained (M2, L12)

L12 "cold soup for a hot summer day" should find *Gazpacho*. Its description says "chilled
Andalusian tomato and cucumber soup"; neither "cold" nor "summer" appears. The stage that fails is
the **embedding**: in all-MiniLM-L6-v2 the request is closest to other soups (Hot and Sour Soup,
Callaloo Soup, Pea Soup, Tom Yum, cosine 0.52–0.64); Gazpacho is only **rank 20** (cosine 0.441)
in the *exact* search of both stores, so the HNSW index is not to blame either: the same vectors
give the same miss in pgvector and Qdrant. The filter is not involved (no allergy
filter in M2). Full-text search cannot fix it either: it matches "soup" and "hot", not "chilled".
Fixing it would need a synonym ("cold" ~ "chilled") in the text or a stronger embedding model.
