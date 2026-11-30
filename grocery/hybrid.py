"""Hybrid search in PostgreSQL: pgvector + full-text search, fused with reciprocal rank fusion.

The full-text query ORs the request's stemmed words, ranked by ts_rank_cd over
title + description. RRF score = sum over both lists of 1 / (60 + rank).
Measured on the same 20 labelled requests as M2; vector-only numbers are printed
next to it from the same run. Qdrant is not part of this experiment.

    python -m grocery.hybrid      # also writes results/hybrid_search.txt
"""
import statistics

from grocery import stores
from grocery.compare_vectors import Report
from grocery.embeddings import embed
from grocery.search import pg_search
from tests.resolve_labels import load as load_labels

DEPTH, RRF_K, TOP = 20, 60, 5

FTS_SQL = """
SELECT recipe_id FROM recipe_vectors, to_tsquery('english', %(tsq)s) q
WHERE fts @@ q ORDER BY ts_rank_cd(fts, q) DESC, recipe_id LIMIT %(k)s
"""


def fts_search(pg, text, k=DEPTH):
    (tsq,) = pg.execute("SELECT replace(plainto_tsquery('english', %s)::text, ' & ', ' | ')", (text,)).fetchone()
    return [rid for (rid,) in pg.execute(FTS_SQL, {"tsq": tsq, "k": k}).fetchall()] if tsq else []


def hybrid_search(pg, qvec, text, k=10):
    scores = {}
    for ranked in ([rid for rid, _ in pg_search(pg, qvec, k=DEPTH, ef_search=100, iterative_scan="relaxed_order")],
                   fts_search(pg, text)):
        for rank, rid in enumerate(ranked, 1):
            scores[rid] = scores.get(rid, 0) + 1 / (RRF_K + rank)
    return sorted(scores, key=lambda rid: (-scores[rid], rid))[:k]


def score(labels, ranked_lists):
    recalls, rrs, misses = [], [], []
    for req, ranked in zip(labels, ranked_lists):
        relevant = set(req["relevant_ids"])
        recalls.append(len(relevant & set(ranked[:TOP])) / len(relevant))
        rank = next((i + 1 for i, rid in enumerate(ranked) if rid in relevant), None)
        rrs.append(1 / rank if rank else 0.0)
        if not relevant & set(ranked[:TOP]):
            misses.append(req["id"])
    return statistics.mean(recalls), statistics.mean(rrs), misses


def main():
    out = Report()
    pg = stores.postgres()
    labels = load_labels()
    qvecs = embed(r["text"] for r in labels)
    vector = [[rid for rid, _ in pg_search(pg, q, k=10, ef_search=100, iterative_scan="relaxed_order")] for q in qvecs]
    fts = [fts_search(pg, r["text"], k=10) for r in labels]
    hybrid = [hybrid_search(pg, q, r["text"]) for q, r in zip(qvecs, labels)]
    out(f"Hybrid search: {len(labels)} labelled requests, top {TOP}, RRF k={RRF_K}, depth {DEPTH} per list")
    for name, lists in [("pgvector only", vector), ("full-text only", fts), ("hybrid (RRF)", hybrid)]:
        recall, mrr, misses = score(labels, lists)
        out(f"  {name:15s} recall@5 {recall:.3f}  MRR@10 {mrr:.3f}  no relevant recipe in top 5: {misses or 'none'}")
    l12 = next(i for i, r in enumerate(labels) if r["id"] == "L12")
    titles = dict(pg.execute("SELECT recipe_id, title FROM recipe_vectors").fetchall())
    out(f"\nL12 {labels[l12]['text']!r}, relevant {labels[l12]['relevant']}:")
    for name, lists in [("pgvector", vector), ("full-text", fts), ("hybrid", hybrid)]:
        out(f"  {name:9s} top 5: {[titles[rid] for rid in lists[l12][:TOP]]}")
    out.save("hybrid_search.txt")


if __name__ == "__main__":
    main()
