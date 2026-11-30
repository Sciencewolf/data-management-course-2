"""The decision: may this recipe be recommended to this customer now?

Method: versioned rules (grocery/rules.py, table rule_sets), no score and no LLM.
The evidence is read live from the stores of record and from the graph, never from
the vector metadata: PostgreSQL (customer allergies, products, stock, prices),
MongoDB (the recipe's product ids) and Neo4j (allergen paths, substitutes).
The decision, every input with its source id and version, and the retrieved recipe
ids are saved in one PostgreSQL transaction. Redis caches the outcome per
customer and recipe (cache-aside, key decision:{customer_id}:{recipe_id}, with a TTL).

    python -m grocery.decide "quick vegetarian dinner" --customer C0007
    python -m grocery.decide --customer C0015 --recipe R0009
"""
import argparse
import json
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from grocery import stores
from grocery.config import DECISION_TTL_SECONDS
from grocery.queries import safe_substitutes
from grocery.rules import R1, R2, R3, R4, R5

CUSTOMER_SQL = """
SELECT c.id, c.version, c.allergies_recorded_at,
       coalesce(array_agg(ca.allergen_code::text ORDER BY ca.allergen_code)
                FILTER (WHERE ca.allergen_code IS NOT NULL), '{}') AS allergy_codes
FROM customers c LEFT JOIN customer_allergies ca ON ca.customer_id = c.id
WHERE c.id = %s GROUP BY c.id
"""

PRODUCTS_SQL = """
SELECT p.id, p.name, p.version, p.updated_at,
       (SELECT count(*) FROM product_ingredients pi WHERE pi.product_id = p.id) AS ingredient_count,
       coalesce(s.quantity, 0) AS quantity, pr.unit_price
FROM products p LEFT JOIN stock s ON s.product_id = p.id LEFT JOIN prices pr ON pr.product_id = p.id
WHERE p.id = ANY(%s)
"""

# In-stock products of the same ingredient, for products that are out of stock (rule r4).
ALTERNATIVES_SQL = """
SELECT pi.ingredient_id, p.id, p.name, pr.unit_price
FROM product_ingredients pi JOIN products p ON p.id = pi.product_id
JOIN stock s ON s.product_id = p.id JOIN prices pr ON pr.product_id = p.id
WHERE pi.ingredient_id = ANY(%s) AND s.quantity > 0
ORDER BY pi.ingredient_id, pr.unit_price
"""

GRAPH_NODES_CYPHER = """
MATCH (p:Product) WHERE p.source_id IN $product_ids
RETURN p.source_id AS product_id, p.source_version AS source_version, p.refreshed_at AS refreshed_at
"""

# The path through which each of the customer's allergens is reached, shortest first.
ALLERGEN_PATHS_CYPHER = """
MATCH path = (p:Product)-[:CONTAINS*1..]->(:Ingredient)-[:HAS_ALLERGEN]->(a:Allergen)
WHERE p.source_id IN $product_ids AND a.code IN $allergy_codes
WITH p.source_id AS product_id, a.code AS allergen, [n IN nodes(path)[1..-1] | n.source_id] AS via
ORDER BY size(via)
RETURN product_id, allergen, collect(via)[0] AS via
ORDER BY product_id, allergen
"""

UNSAFE_PRODUCTS_CYPHER = """
MATCH (p:Product)-[:CONTAINS*1..]->(:Ingredient)-[:HAS_ALLERGEN]->(a:Allergen)
WHERE p.source_id IN $product_ids AND a.code IN $allergy_codes
RETURN DISTINCT p.source_id AS product_id
"""


def cache_key(customer_id, recipe_id):
    return f"decision:{customer_id}:{recipe_id}"


def clear_cache(r):
    """Delete every cached decision (setup_all rebuilds the decisions table they point to)."""
    keys = list(r.scan_iter("decision:*", count=1000))
    if keys:
        r.delete(*keys)
    return len(keys)


def active_rule_set(pg):
    version, rules = pg.execute("SELECT version, rules FROM rule_sets WHERE valid_to IS NULL").fetchone()
    return version, rules


def rule_set(pg, version):
    return pg.execute("SELECT rules FROM rule_sets WHERE version = %s", (version,)).fetchone()[0]


def gather(pg, db, session, customer_id, recipe_id):
    """Read every input the rules need, with source ids and versions."""
    row = pg.execute(CUSTOMER_SQL, (customer_id,)).fetchone()
    if row is None:
        raise SystemExit(f"unknown customer {customer_id}")
    customer = dict(zip(["id", "version", "allergies_recorded_at", "allergy_codes"], row))
    recipe = db.recipes.find_one({"_id": recipe_id}, {"title": 1, "product_ids": 1, "version": 1, "ingredients": 1})
    if recipe is None:
        raise SystemExit(f"unknown recipe {recipe_id}")
    pids = list(dict.fromkeys(recipe["product_ids"]))
    cols = ["id", "name", "version", "updated_at", "ingredient_count", "quantity", "unit_price"]
    products = {r[0]: dict(zip(cols, r)) for r in pg.execute(PRODUCTS_SQL, (pids,)).fetchall()}
    graph = {r["product_id"]: r for r in session.run(GRAPH_NODES_CYPHER, product_ids=pids).data()}
    paths = session.run(ALLERGEN_PATHS_CYPHER, product_ids=pids,
                        allergy_codes=customer["allergy_codes"]).data() if customer["allergy_codes"] else []
    return {"customer": customer, "recipe": recipe, "product_ids": pids, "products": products,
            "graph": graph, "paths": paths}


# ---------- the rules: each returns (reason, details) when it fires, else None ----------

def r1(ev, **_):
    c = ev["customer"]
    if c["allergies_recorded_at"] is None:
        return (f"customer {c['id']} has no allergy record (never filled in the allergy form), "
                f"so 'no allergies' cannot be assumed", {"missing": "allergy_record"})


def r2(ev, session, **_):
    if not ev["paths"]:
        return None
    codes = ev["customer"]["allergy_codes"]
    subs = safe_substitutes(session, ev["product_ids"], codes)
    found = [f"{p['allergen']} via {p['product_id']} -> {' -> '.join(p['via'])}" for p in ev["paths"]]
    return ("allergen reachable: " + "; ".join(found),
            {"allergen_paths": ev["paths"],
             "safe_substitutes": [{"product_id": s["product_id"], "ingredient_id": s["ingredient_id"],
                                   "allergens": s["allergens"], "substitutes": s["safe_substitutes"]}
                                  for s in subs]})


def r3(ev, **_):
    missing = []
    for pid in ev["product_ids"]:
        p, node = ev["products"].get(pid), ev["graph"].get(pid)
        if p is None:
            missing.append({"product_id": pid, "problem": "not in PostgreSQL"})
        elif p["ingredient_count"] == 0:
            missing.append({"product_id": pid, "problem": "no ingredient list in PostgreSQL"})
        elif node is None:
            missing.append({"product_id": pid, "problem": "no node in Neo4j"})
        elif node["source_version"] != p["version"]:
            missing.append({"product_id": pid, "problem": f"Neo4j copy is version {node['source_version']}, "
                                                         f"PostgreSQL has version {p['version']}"})
    if missing:
        return ("evidence missing for " + "; ".join(f"{m['product_id']}: {m['problem']}" for m in missing),
                {"missing": missing})


def r4(ev, pg, session, **_):
    out = [pid for pid in ev["product_ids"] if pid not in ev["products"] or ev["products"][pid]["quantity"] <= 0]
    if not out:
        return None
    ingredient_of = {i["product_id"]: i["ingredient_id"] for i in ev["recipe"].get("ingredients", [])}
    wanted = sorted({ingredient_of[pid] for pid in out if pid in ingredient_of})
    candidates = pg.execute(ALTERNATIVES_SQL, (wanted,)).fetchall() if wanted else []
    codes = ev["customer"]["allergy_codes"]
    unsafe = set()
    if codes and candidates:
        unsafe = {r["product_id"] for r in session.run(UNSAFE_PRODUCTS_CYPHER, product_ids=[c[1] for c in candidates],
                                                         allergy_codes=codes).data()}
    alternatives = {}
    for iid, pid, name, price in candidates:
        if pid not in unsafe and pid not in out:
            alternatives.setdefault(iid, []).append({"product_id": pid, "name": name, "unit_price": float(price)})
    return (f"out of stock: {', '.join(out)}",
            {"out_of_stock": out,
             "alternatives": {pid: alternatives.get(ingredient_of.get(pid), [])[:2] for pid in out}})


def r5(ev, **_):
    total = sum(float(ev["products"][pid]["unit_price"]) for pid in ev["product_ids"])
    return (f"safe for {ev['customer']['allergy_codes'] or 'no recorded allergies'} and every product "
            f"in stock, total {total:.0f} HUF", {"total_price_huf": total})


RULES = {"r1": r1, "r2": r2, "r3": r3, "r4": r4, "r5": r5}
OUTCOME = {r["id"]: r["outcome"] for r in (R1, R2, R3, R4, R5)}


def apply_rules(rules, ev, pg, session):
    for rule in rules:
        # a rule id always means the same check; a stored rule set that disagrees is refused
        if OUTCOME.get(rule["id"]) != rule["outcome"]:
            raise RuntimeError(f"stored rule {rule['id']} -> {rule['outcome']} does not match the code")
        fired = RULES[rule["id"]](ev, pg=pg, session=session)
        if fired:
            return rule["id"], rule["outcome"], *fired
    raise AssertionError("the last rule always fires")


def inputs(ev):
    """decision_inputs rows: (store, source_id, source_version, refreshed_at, value)."""
    c = ev["customer"]
    rows = [("postgres", f"customers/{c['id']}", str(c["version"]), None,
             {"allergy_codes": c["allergy_codes"],
              "allergies_recorded_at": c["allergies_recorded_at"].isoformat() if c["allergies_recorded_at"] else None}),
            ("mongodb", f"recipes/{ev['recipe']['_id']}", str(ev["recipe"].get("version", 1)), None,
             {"title": ev["recipe"]["title"], "product_ids": ev["recipe"]["product_ids"]})]
    for pid in ev["product_ids"]:
        p = ev["products"].get(pid)
        rows.append(("postgres", f"products/{pid}", str(p["version"]) if p else None, None,
                     {"name": p["name"], "ingredient_count": p["ingredient_count"], "quantity": p["quantity"],
                      "unit_price": float(p["unit_price"]), "updated_at": p["updated_at"].isoformat()}
                     if p else {"missing": True}))
        node = ev["graph"].get(pid)
        rows.append(("neo4j", f"Product/{pid}", str(node["source_version"]) if node else None,
                     node["refreshed_at"] if node else None,
                     {"present": node is not None,
                      "allergen_paths": [{"allergen": x["allergen"], "via": x["via"]}
                                         for x in ev["paths"] if x["product_id"] == pid]}))
    return rows


def decide(pg, db, session, customer_id, recipe_id, rule_version=None, request_text=None, passages=(),
           requested_by="cli"):
    """Make and store one decision; returns it as a dict. passages: [(rank, recipe_id, score, system)]."""
    with pg.transaction():
        if rule_version is None:
            rule_version, rules = active_rule_set(pg)
        else:
            rules = rule_set(pg, rule_version)
        ev = gather(pg, db, session, customer_id, recipe_id)
        rule_id, outcome, reason, details = apply_rules(rules, ev, pg, session)
        decision_id, decided_at = pg.execute(
            """INSERT INTO decisions (customer_id, recipe_id, request_text, outcome, rule_id, reason, details,
                                      rule_version, requested_by)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id, decided_at""",
            (customer_id, recipe_id, request_text, outcome, rule_id, reason, Jsonb(details), rule_version,
             requested_by)).fetchone()
        with pg.cursor() as cur:
            cur.executemany("INSERT INTO decision_inputs VALUES (%s, %s, %s, %s, %s, %s)",
                            [(decision_id, store, sid, ver, ref, Jsonb(val)) for store, sid, ver, ref, val in inputs(ev)])
            cur.executemany("INSERT INTO decision_passages VALUES (%s, %s, %s, %s, %s)",
                            [(decision_id, rank, rid, score, system) for rank, rid, score, system in passages])
    return {"decision_id": decision_id, "decided_at": decided_at.isoformat(), "customer_id": customer_id,
            "recipe_id": recipe_id, "title": ev["recipe"]["title"], "outcome": outcome, "rule_id": rule_id,
            "rule_version": rule_version, "reason": reason, "details": details}


def get_decision(pg, db, session, r, customer_id, recipe_id, **kwargs):
    """Cache-aside: return the cached decision if Redis has one, else decide, store and cache it."""
    cached = r.get(cache_key(customer_id, recipe_id))
    if cached:
        return {**json.loads(cached), "from_cache": True}
    d = decide(pg, db, session, customer_id, recipe_id, **kwargs)
    r.set(cache_key(customer_id, recipe_id),
          json.dumps({k: d[k] for k in ("decision_id", "decided_at", "customer_id", "recipe_id", "title", "outcome",
                                        "rule_id", "rule_version", "reason")}
                     | {"cached_at": datetime.now(timezone.utc).isoformat()}),
          ex=DECISION_TTL_SECONDS)
    return {**d, "from_cache": False}


def recommend(pg, db, session, r, customer_id, text, k=5, candidates=10, system="pgvector", use_cache=True):
    """Free-text request: retrieve candidates with the allergy filter, then decide each one."""
    from grocery.embeddings import embed
    from grocery.search import pg_search, qdrant_search
    codes = [c for (c,) in pg.execute("SELECT allergen_code::text FROM customer_allergies WHERE customer_id = %s",
                                      (customer_id,)).fetchall()]
    qvec = embed([text])[0]
    if system == "pgvector":
        hits = pg_search(pg, qvec, k=candidates, exclude_allergens=codes, ef_search=100, iterative_scan="relaxed_order")
    else:
        hits = qdrant_search(stores.qdrant(), qvec, k=candidates, exclude_allergens=codes, hnsw_ef=100)
    passages = [(i + 1, rid, score, system) for i, (rid, score) in enumerate(hits)]
    decided, recommended = [], 0
    for rank, rid, score, _ in passages:
        kwargs = {"request_text": text, "passages": passages}
        d = (get_decision(pg, db, session, r, customer_id, rid, **kwargs) if use_cache
             else {**decide(pg, db, session, customer_id, rid, **kwargs), "from_cache": False})
        decided.append({**d, "rank": rank, "score": score})
        recommended += d["outcome"] == "recommended"
        if recommended == k:
            break
    return codes, decided


def show(d, out=print):
    src = "cache" if d.get("from_cache") else "new"
    out(f"  decision {d['decision_id']} ({src}, rules v{d['rule_version']} {d['rule_id']}): "
        f"{d['recipe_id']} {d['title']!r} -> {d['outcome'].upper()}")
    out(f"      {d['reason']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("text", nargs="?")
    ap.add_argument("--customer", default="C0007")
    ap.add_argument("--recipe")
    ap.add_argument("--rules", type=int, help="rule set version (default: the active one)")
    ap.add_argument("--system", choices=["pgvector", "qdrant"], default="pgvector")
    ap.add_argument("--no-cache", action="store_true")
    args = ap.parse_args()
    pg, db, r, driver = stores.postgres(), stores.mongo(), stores.redis_client(), stores.neo4j()
    with driver.session() as session:
        if args.recipe:
            d = (decide(pg, db, session, args.customer, args.recipe, rule_version=args.rules)
                 if args.no_cache or args.rules else get_decision(pg, db, session, r, args.customer, args.recipe))
            show(d)
            if d.get("details"):
                print(json.dumps(d["details"], indent=2, default=str))
        elif args.text:
            codes, decided = recommend(pg, db, session, r, args.customer, args.text, system=args.system,
                                       use_cache=not args.no_cache)
            print(f'Request "{args.text}" for {args.customer}, allergies {codes or "none recorded"}, '
                  f'candidates from {args.system} (allergy filter on metadata), each checked by the rules:')
            for d in decided:
                print(f"  #{d['rank']} score {d['score']:.3f}")
                show(d)
        else:
            ap.error("give a request text or --recipe")
    driver.close()


if __name__ == "__main__":
    main()
