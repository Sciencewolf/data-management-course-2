"""Change one product in PostgreSQL, then refresh only its derived copies.

The source change and the refresh are separate on purpose, so the stale state in
between can be shown (grocery/update_demo.py). In the service the refresh is called by
the same code path that changes the product; there is no change-data-capture.

Derived copies of a product:
- Neo4j: its Product node and CONTAINS edges (source_version, refreshed_at)
- pgvector and Qdrant: allergen_codes of every recipe that uses it (the embedding
  is not recomputed: the recipe text did not change)
- Redis: cached decisions decision:{customer_id}:{recipe_id} of those recipes (deleted)
"""
from datetime import datetime, timezone

from grocery.decide import cache_key
from grocery.load_vectors import point_id
from grocery.config import QDRANT_COLLECTION
from grocery.queries import allergens_for_recipes

REFRESH_NODE_CYPHER = """
MERGE (p:Product {source_id: $id})
SET p.name = $name, p.source_version = $version, p.refreshed_at = $now
WITH p
OPTIONAL MATCH (p)-[old:CONTAINS]->()
DELETE old
WITH DISTINCT p
UNWIND $ingredient_ids AS iid
MATCH (i:Ingredient {source_id: iid})
MERGE (p)-[:CONTAINS]->(i)
"""


def change_product_ingredients(pg, product_id, ingredient_ids):
    """The source change: new ingredient list, version + 1, updated_at = now(), one transaction."""
    with pg.transaction():
        pg.execute("DELETE FROM product_ingredients WHERE product_id = %s", (product_id,))
        with pg.cursor() as cur:
            cur.executemany("INSERT INTO product_ingredients VALUES (%s, %s)",
                            [(product_id, i) for i in ingredient_ids])
        return pg.execute("UPDATE products SET version = version + 1, updated_at = now() WHERE id = %s "
                          "RETURNING version, updated_at", (product_id,)).fetchone()


def refresh_product(pg, db, session, qd, r, product_id):
    """Bring every derived copy of one product up to the PostgreSQL version. Returns what was touched."""
    name, version = pg.execute("SELECT name, version FROM products WHERE id = %s", (product_id,)).fetchone()
    ingredient_ids = [i for (i,) in pg.execute("SELECT ingredient_id FROM product_ingredients WHERE product_id = %s "
                                               "ORDER BY ingredient_id", (product_id,)).fetchall()]
    now = datetime.now(timezone.utc)
    session.execute_write(lambda tx: tx.run(REFRESH_NODE_CYPHER, id=product_id, name=name, version=version,
                                            now=now.isoformat(), ingredient_ids=ingredient_ids).consume())

    recipes = list(db.recipes.find({"product_ids": product_id}, {"product_ids": 1}).sort("_id"))
    allergens = allergens_for_recipes(session, [{"id": d["_id"], "product_ids": d["product_ids"]} for d in recipes])
    with pg.transaction(), pg.cursor() as cur:
        cur.executemany("UPDATE recipe_vectors SET allergen_codes = %s, product_ids = %s, refreshed_at = %s "
                        "WHERE recipe_id = %s",
                        [(allergens[d["_id"]], d["product_ids"], now, d["_id"]) for d in recipes])
    for d in recipes:
        qd.set_payload(QDRANT_COLLECTION, wait=True, points=[point_id(d["_id"])],
                       payload={"allergen_codes": allergens[d["_id"]], "product_ids": d["product_ids"],
                                "refreshed_at": now.isoformat()})

    deleted = []
    for d in recipes:
        keys = list(r.scan_iter(cache_key("*", d["_id"]), count=1000))
        if keys:
            r.delete(*keys)
            deleted += keys
    return {"product_id": product_id, "version": version, "refreshed_at": now,
            "recipes": {d["_id"]: allergens[d["_id"]] for d in recipes}, "redis_deleted": sorted(deleted)}
