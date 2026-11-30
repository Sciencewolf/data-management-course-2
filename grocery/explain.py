"""Explain one stored decision later, from its PostgreSQL rows only.

Reads decisions + rule_sets + decision_inputs + decision_passages; no other store
is asked. The stored rule set is then replayed on the stored inputs, which shows
that the rows are enough to reach the same outcome.

    python -m grocery.explain 42      # also writes results/explain_decision.txt
"""
import argparse
import json

from grocery import stores
from grocery.compare_vectors import Report

DECISION_SQL = """
SELECT d.id, d.decided_at, d.customer_id, d.recipe_id, d.request_text, d.outcome, d.rule_id, d.reason,
       d.rule_version, rs.description, rs.valid_from, rs.valid_to, rs.rules
FROM decisions d JOIN rule_sets rs ON rs.version = d.rule_version
WHERE d.id = %(id)s
"""
INPUTS_SQL = """
SELECT store, source_id, source_version, refreshed_at, value
FROM decision_inputs WHERE decision_id = %(id)s ORDER BY store, source_id
"""
PASSAGES_SQL = "SELECT system, rank, recipe_id, score FROM decision_passages WHERE decision_id = %(id)s ORDER BY rank"


def replay(rules, inputs):
    """Apply the stored rules to the stored input values. Returns [(rule_id, fired, why)]."""
    customer = next(v for s, sid, *_, v in inputs if sid.startswith("customers/"))
    products = {sid.split("/")[1]: (ver, v) for s, sid, ver, _, v in inputs if s == "postgres" and sid.startswith("products/")}
    graph = {sid.split("/")[1]: (ver, v) for s, sid, ver, _, v in inputs if s == "neo4j"}
    codes = set(customer["allergy_codes"])
    steps = []
    for rule in rules:
        rid = rule["id"]
        if rid == "r1":
            fired = customer["allergies_recorded_at"] is None
            why = ("no allergy record" if fired else
                   f"allergy record of {customer['allergies_recorded_at'][:10]}: {sorted(codes) or 'none'}")
        elif rid == "r2":
            hits = [f"{p['allergen']} via {pid} -> {' -> '.join(p['via'])}"
                    for pid, (_, v) in graph.items() for p in v["allergen_paths"] if p["allergen"] in codes]
            fired, why = bool(hits), ("; ".join(hits) if hits else
                                      f"no path from the {len(graph)} product nodes reaches {sorted(codes) or 'any allergy'}")
        elif rid == "r3":
            gaps = [f"{pid}: no ingredient list" for pid, (_, v) in products.items() if v.get("ingredient_count") == 0]
            gaps += [f"{pid}: graph v{graph.get(pid, (None,))[0]} vs source v{ver}" for pid, (ver, _) in products.items()
                     if graph.get(pid, (None,))[0] != ver]
            fired, why = bool(gaps), ("; ".join(gaps) if gaps else
                                      f"all {len(products)} products have an ingredient list and a current graph copy")
        elif rid == "r4":
            out = [pid for pid, (_, v) in products.items() if v.get("quantity", 0) <= 0]
            fired, why = bool(out), (f"out of stock: {out}" if out else "every product in stock")
        else:
            fired = True
            why = f"total {sum(v['unit_price'] for _, v in products.values()):.0f} HUF"
        steps.append((rid, rule["outcome"], fired, why))
        if fired:
            break
    return steps


def explain(pg, decision_id, out=print):
    row = pg.execute(DECISION_SQL, {"id": decision_id}).fetchone()
    if row is None:
        raise SystemExit(f"no decision {decision_id}")
    (did, decided_at, customer_id, recipe_id, request_text, outcome, rule_id, reason, version,
     description, valid_from, valid_to, rules) = row
    inputs = pg.execute(INPUTS_SQL, {"id": decision_id}).fetchall()
    passages = pg.execute(PASSAGES_SQL, {"id": decision_id}).fetchall()

    out(f"Stored rows of decision {did} (queries: decisions JOIN rule_sets, decision_inputs, decision_passages)")
    out(f"  decisions: decided_at={decided_at:%Y-%m-%d %H:%M:%S %Z} customer={customer_id} recipe={recipe_id} "
        f"outcome={outcome} rule={rule_id} rule_version={version}")
    out(f"             reason: {reason}")
    if request_text:
        out(f"             request: {request_text!r}")
    out(f"  rule_sets v{version}: valid {valid_from:%Y-%m-%d} .. {f'{valid_to:%Y-%m-%d}' if valid_to else 'now (active)'}"
        f" - {description}")
    out(f"             order: {' -> '.join(r['id'] + ':' + r['outcome'] for r in rules)}")
    out("  decision_inputs:")
    for store, source_id, source_version, refreshed_at, value in inputs:
        ref = f" refreshed_at={refreshed_at:%Y-%m-%d %H:%M:%S}" if refreshed_at else ""
        out(f"    {store:8s} {source_id:18s} v{source_version}{ref}  {json.dumps(value, ensure_ascii=False)}")
    if passages:
        out(f"  decision_passages ({passages[0][0]}): " +
            ", ".join(f"#{rank} {rid} {score:.3f}" for _, rank, rid, score in passages))

    out("\nReplaying the stored rule set on the stored inputs:")
    steps = replay(rules, inputs)
    for rid, rule_outcome, fired, why in steps:
        out(f"  {rid} ({rule_outcome}): {'FIRES' if fired else 'does not fire'} - {why}")
    replayed = steps[-1]
    match = replayed[0] == rule_id and replayed[1] == outcome
    out(f"  replayed outcome {replayed[1]} by {replayed[0]}; stored outcome {outcome} by {rule_id}: "
        f"{'same' if match else 'DIFFERENT'}")

    customer = next(v | {"ver": ver} for s, sid, ver, _, v in inputs if sid.startswith("customers/"))
    recipe = next(v | {"ver": ver} for s, sid, ver, _, v in inputs if sid.startswith("recipes/"))
    out(f"\nIn one sentence: decision {did} used customer {customer_id} (version {customer['ver']}, allergies "
        f"{customer['allergy_codes'] or 'none'}) and recipe {recipe_id} {recipe['title']!r} (version {recipe['ver']}, "
        f"{len(recipe['product_ids'])} products); with rule set v{version}, rule {rule_id} returned {outcome}: "
        f"{replayed[3]}.")
    return match


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("decision_id", type=int)
    args = ap.parse_args()
    out = Report()
    explain(stores.postgres(), args.decision_id, out)
    out.save("explain_decision.txt")


if __name__ == "__main__":
    main()
