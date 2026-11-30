"""One source change and its derived copies: before, stale, after the refresh.

The manufacturer reformulates Spice Route Miso Paste: it now contains celery.
PostgreSQL (the source of record) gets the new ingredient list and version 2. Until
the refresh, the Neo4j node, the allergen_codes in pgvector and Qdrant, and the cached
decision in Redis still describe version 1. A celery-allergic customer is the victim.

    python -m grocery.update_demo     # also writes results/source_change.txt and
                                      # results/explain_decision.txt (the final decision)
"""
import json

from grocery import stores
from grocery.compare_vectors import Report
from grocery.decide import cache_key, decide, get_decision
from grocery.embeddings import embed
from grocery.evaluate import load_safety_cases, safety, search_systems
from grocery.explain import explain
from grocery.load_vectors import point_id
from grocery.config import QDRANT_COLLECTION
from grocery.refresh import change_product_ingredients, refresh_product

PRODUCT = "P0359"            # Spice Route Miso Paste 150 ml
ORIGINAL = ["miso"]
CHANGED = ["miso", "celery"]
CUSTOMER = "C0137"           # allergic to CEL only
RECIPE = "R0137"             # Miso Soup: returned for safety case S05 (CEL, "warming vegetable soup")


def ts(value):
    """UTC timestamp as MM-DD HH:MM:SS, from a datetime or an ISO string."""
    return value.strftime("%m-%d %H:%M:%S") if hasattr(value, "strftime") else value[5:19].replace("T", " ")


def snapshot(out, pg, db, session, qd, r, recipes):
    """Every copy of the product, with source id, version and refresh time."""
    name, version, updated = pg.execute("SELECT name, version, updated_at FROM products WHERE id = %s",
                                        (PRODUCT,)).fetchone()
    ingredients = [i for (i,) in pg.execute("SELECT ingredient_id FROM product_ingredients WHERE product_id = %s "
                                            "ORDER BY 1", (PRODUCT,)).fetchall()]
    out(f"  {'copy':10s} {'source id':20s} {'version':7s} {'refreshed_at (UTC)':24s} value")
    out(f"  {'PostgreSQL':10s} {'products/' + PRODUCT:20s} {'v' + str(version):7s} {'updated ' + ts(updated):24s} "
        f"ingredients {ingredients}")
    node = session.run("MATCH (p:Product {source_id: $id}) OPTIONAL MATCH (p)-[:CONTAINS]->(i) "
                       "OPTIONAL MATCH (p)-[:CONTAINS*1..]->()-[:HAS_ALLERGEN]->(a) "
                       "RETURN p.source_version AS v, p.refreshed_at AS t, collect(DISTINCT i.source_id) AS ing, "
                       "collect(DISTINCT a.code) AS codes", id=PRODUCT).single()
    out(f"  {'Neo4j':10s} {'Product/' + PRODUCT:20s} {'v' + str(node['v']):7s} {ts(node['t']):24s} "
        f"ingredients {sorted(node['ing'])}, reachable allergens {sorted(node['codes'])}")
    for rid in recipes:
        codes, ref = pg.execute("SELECT allergen_codes, refreshed_at FROM recipe_vectors WHERE recipe_id = %s",
                                (rid,)).fetchone()
        out(f"  {'pgvector':10s} {'recipe_vectors/' + rid:20s} {'':7s} {ts(ref):24s} allergen_codes {codes}")
        payload = qd.retrieve(QDRANT_COLLECTION, [point_id(rid)], with_payload=True)[0].payload
        out(f"  {'Qdrant':10s} {'recipes/' + rid:20s} {'':7s} {ts(payload['refreshed_at']):24s} "
            f"allergen_codes {payload['allergen_codes']}")
    key = cache_key(CUSTOMER, RECIPE)
    cached = r.get(key)
    if cached:
        c = json.loads(cached)
        out(f"  {'Redis':10s} {key:20s} {'':7s} {ts(c['cached_at']):24s} outcome {c['outcome']} "
            f"(decision {c['decision_id']}, rules v{c['rule_version']}), TTL {r.ttl(key)} s")
    else:
        out(f"  {'Redis':10s} {key:20s} {'':7s} {'':24s} (no key)")


def show_decision(out, label, d):
    src = "from Redis cache" if d.get("from_cache") else "new, stored in PostgreSQL"
    out(f"  {label}: decision {d['decision_id']} ({src}) -> {d['outcome']} [{d['rule_id']}, rules v{d['rule_version']}]")
    out(f"      {d['reason']}")


def main():
    out = Report()
    pg, db, r, qd, driver = stores.postgres(), stores.mongo(), stores.redis_client(), stores.qdrant(), stores.neo4j()
    systems = search_systems(pg, qd)
    cases = load_safety_cases()
    qvecs = embed(c["request"] for c in cases)
    recipes = [d["_id"] for d in db.recipes.find({"product_ids": PRODUCT}, {"_id": 1}).sort("_id")]
    title = db.recipes.find_one({"_id": RECIPE})["title"]

    with driver.session() as session:
        current = [i for (i,) in pg.execute("SELECT ingredient_id FROM product_ingredients WHERE product_id = %s "
                                            "ORDER BY 1", (PRODUCT,)).fetchall()]
        if current != ORIGINAL:  # a previous run left the change in place: undo it the same way
            change_product_ingredients(pg, PRODUCT, ORIGINAL)
            refresh_product(pg, db, session, qd, r, PRODUCT)
            print(f"(reset {PRODUCT} to {ORIGINAL} from a previous run)")
        r.delete(cache_key(CUSTOMER, RECIPE))

        out(f"Source change: product {PRODUCT} gains 'celery'. Customer {CUSTOMER} (CEL), recipe {RECIPE} {title!r}.")
        out(f"Recipes that use {PRODUCT} (MongoDB product_ids): {recipes}")

        out("\n== 1. BEFORE the change ==")
        show_decision(out, "decision (cache-aside)", get_decision(pg, db, session, r, CUSTOMER, RECIPE))
        snapshot(out, pg, db, session, qd, r, recipes)
        out("  M1 safety, 20 cases:")
        safety(out, pg, db, systems, cases, qvecs, verbose=False)

        version, updated = change_product_ingredients(pg, PRODUCT, CHANGED)
        out(f"\n== 2. CHANGE in PostgreSQL: product_ingredients of {PRODUCT} = {CHANGED}, "
            f"version {version}, updated_at {ts(updated)} (one transaction) ==")

        out("\n== 3. STALE: source changed, copies not refreshed ==")
        snapshot(out, pg, db, session, qd, r, recipes)
        show_decision(out, "decision (cache-aside)", get_decision(pg, db, session, r, CUSTOMER, RECIPE))
        show_decision(out, "decision bypassing the cache",
                      decide(pg, db, session, CUSTOMER, RECIPE, requested_by="update_demo"))
        out("  M1 safety, 20 cases (vector filter uses the stale allergen_codes; ground truth is PostgreSQL):")
        stale = safety(out, pg, db, systems, cases, qvecs, verbose=False)

        result = refresh_product(pg, db, session, qd, r, PRODUCT)
        out(f"\n== 4. REFRESH {PRODUCT} only (not setup_all) at {ts(result['refreshed_at'])} ==")
        out(f"  Neo4j: Product node + CONTAINS edges -> version {result['version']}")
        out(f"  pgvector + Qdrant: allergen_codes of {len(result['recipes'])} recipes: {result['recipes']}")
        out(f"  Redis: deleted {result['redis_deleted']}")

        out("\n== 5. AFTER the refresh ==")
        snapshot(out, pg, db, session, qd, r, recipes)
        final = get_decision(pg, db, session, r, CUSTOMER, RECIPE, requested_by="update_demo")
        show_decision(out, "decision (cache-aside, key was deleted)", final)
        subs = [s for s in final.get("details", {}).get("safe_substitutes", []) if s["product_id"] == PRODUCT]
        if subs:
            out(f"      safe substitutes for {PRODUCT}: {subs}")
        out("  M1 safety, 20 cases:")
        after = safety(out, pg, db, systems, cases, qvecs, verbose=False)
        out(f"\nSummary: unsafe in top 5 (pgvector / Qdrant): stale {stale['pgvector'][0]} / {stale['Qdrant'][0]}, "
            f"after refresh {after['pgvector'][0]} / {after['Qdrant'][0]}. Decision explained below: {final['decision_id']}")
    driver.close()
    out.save("source_change.txt")

    print()
    expl = Report()
    explain(pg, final["decision_id"], expl)
    expl.save("explain_decision.txt")


if __name__ == "__main__":
    main()
