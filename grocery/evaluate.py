"""Safety (0 unsafe recipes) and relevance (recall@5, MRR) in both vector stores.

A returned recipe is checked against the sources of record, not against its own
vector metadata: its current product_ids from MongoDB, and every allergen reachable
from them in PostgreSQL (recursive query). Until Project presentation I the check
asked Neo4j, but Neo4j is a derived copy too and is stale after a source change.
A returned recipe with a product that has no ingredient list is counted as
"unverifiable": it is not known to be unsafe, but it is not known to be safe either.

    python -m grocery.evaluate        # also writes results/evaluation.txt
"""
import json
import statistics

from grocery import stores
from grocery.compare_vectors import Report
from grocery.config import TESTS_DIR
from grocery.embeddings import embed
from grocery.queries import allergens_for_recipes_pg
from grocery.search import pg_search, qdrant_search
from tests.resolve_labels import load as load_labels

TOP = 5
EF = 100


def source_allergens(pg, db, recipe_ids):
    """Allergens of each recipe from the sources of record, and the recipes with a product
    that has no ingredient list (their allergens are unknown)."""
    docs = list(db.recipes.find({"_id": {"$in": list(recipe_ids)}}, {"product_ids": 1}))
    allergens = allergens_for_recipes_pg(pg, [{"id": d["_id"], "product_ids": d["product_ids"]} for d in docs])
    pids = sorted({pid for d in docs for pid in d["product_ids"]})
    listed = {pid for (pid,) in pg.execute("SELECT DISTINCT product_id FROM product_ingredients "
                                           "WHERE product_id = ANY(%s)", (pids,)).fetchall()}
    unknown = {d["_id"] for d in docs if set(d["product_ids"]) - listed}
    return allergens, unknown


def search_systems(pg, qd):
    return {
        "pgvector": lambda q, **kw: pg_search(pg, q, ef_search=EF, iterative_scan="relaxed_order", **kw),
        "Qdrant": lambda q, **kw: qdrant_search(qd, q, hnsw_ef=EF, **kw),
    }


def safety(out, pg, db, systems, cases, qvecs, verbose=True):
    """M1: returns {system: (unsafe, unverifiable, returned)}."""
    totals = {}
    for name, search in systems.items():
        unsafe_total, unknown_total, returned_total, short = 0, 0, 0, []
        for case, q in zip(cases, qvecs):
            hits = search(q, k=TOP, exclude_allergens=case["allergy_codes"])
            allergens, unknown = source_allergens(pg, db, [rid for rid, _ in hits])
            unsafe = [rid for rid, _ in hits if set(allergens[rid]) & set(case["allergy_codes"])]
            unverifiable = [rid for rid, _ in hits if rid in unknown and rid not in unsafe]
            if unsafe:
                out(f"  UNSAFE {name} {case['id']} {case['allergy_codes']}: {unsafe}")
            if unverifiable and verbose:
                out(f"  unverifiable {name} {case['id']} {case['allergy_codes']}: {unverifiable} "
                    f"(a product has no ingredient list)")
            unsafe_total += len(unsafe)
            unknown_total += len(unverifiable)
            returned_total += len(hits)
            if len(hits) < TOP:
                short.append(f"{case['id']}={len(hits)}")
        out(f"  {name:9s} unsafe recipes returned: {unsafe_total} of {returned_total}; "
            f"unverifiable: {unknown_total}"
            f"{'; fewer than 5 results: ' + ', '.join(short) if short else ''}")
        totals[name] = (unsafe_total, unknown_total, returned_total)
    return totals


def load_safety_cases():
    return json.loads((TESTS_DIR / "safety_cases.json").read_text())["cases"]


def main():
    out = Report()
    pg, qd, db = stores.postgres(), stores.qdrant(), stores.mongo()
    systems = search_systems(pg, qd)

    cases = load_safety_cases()
    qvecs = embed(c["request"] for c in cases)
    out(f"Safety: {len(cases)} cases ({sum(len(c['allergy_codes']) > 1 for c in cases)} with several allergies), "
        f"top {TOP}, unsafe = allergens reachable in PostgreSQL from the recipe's current MongoDB "
        f"product_ids intersect the allergy list")
    safety(out, pg, db, systems, cases, qvecs)

    labels = load_labels()
    lvecs = embed(r["text"] for r in labels)
    out(f"\nRelevance: {len(labels)} labelled requests, no allergy filter")
    for name, search in systems.items():
        recalls, rrs, misses = [], [], []
        for req, q in zip(labels, lvecs):
            ranked = [rid for rid, _ in search(q, k=10)]
            relevant = set(req["relevant_ids"])
            recalls.append(len(relevant & set(ranked[:TOP])) / len(relevant))
            rank = next((i + 1 for i, rid in enumerate(ranked) if rid in relevant), None)
            rrs.append(1 / rank if rank else 0.0)
            if not relevant & set(ranked[:TOP]):
                misses.append(req["id"])
        out(f"  {name:9s} recall@5 {statistics.mean(recalls):.3f}  MRR@10 {statistics.mean(rrs):.3f}  "
            f"requests with no relevant recipe in top 5: {misses or 'none'}")
    out.save("evaluation.txt")


if __name__ == "__main__":
    main()
