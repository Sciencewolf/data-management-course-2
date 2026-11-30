"""M6: the labelled decision cases, scored under the active rule set and under v1.

    python -m grocery.evaluate_decisions     # also writes results/decision_eval.txt
"""
import json
from collections import Counter

from grocery import stores
from grocery.compare_vectors import Report
from grocery.config import DATA_DIR, TESTS_DIR
from grocery.decide import active_rule_set, decide


def load_cases():
    cases = json.loads((TESTS_DIR / "decision_cases.json").read_text())["cases"]
    by_title = {r["title"]: r["_id"] for r in json.loads((DATA_DIR / "recipes.json").read_text())}
    missing = [c["recipe"] for c in cases if c["recipe"] not in by_title]
    if missing:
        raise SystemExit(f"cases reference unknown recipes: {missing}")
    return [{**c, "recipe_id": by_title[c["recipe"]]} for c in cases]


def main():
    out = Report()
    cases = load_cases()
    pg, db, driver = stores.postgres(), stores.mongo(), stores.neo4j()
    active, _ = active_rule_set(pg)
    out(f"Decision cases: {len(cases)} labelled cases (tests/cases/decision_cases.json), "
        f"expected outcomes {dict(Counter(c['expected'] for c in cases))}")
    with driver.session() as session:
        for version in (active, 1):
            right, confusion = 0, Counter()
            out(f"\nRule set v{version}:")
            for c in cases:
                d = decide(pg, db, session, c["customer_id"], c["recipe_id"], rule_version=version,
                           requested_by="evaluate")
                ok = d["outcome"] == c["expected"]
                right += ok
                confusion[(c["expected"], d["outcome"])] += 1
                if not ok:
                    out(f"  WRONG {c['id']} {c['customer_id']} {c['recipe_id']} {c['recipe']!r}: expected "
                        f"{c['expected']}, got {d['outcome']} ({d['rule_id']}: {d['reason']}) [decision {d['decision_id']}]")
            out(f"  correct: {right} / {len(cases)}")
            for (exp, got), n in sorted(confusion.items()):
                out(f"    expected {exp:24s} got {got:24s} {n:3d}")
    driver.close()
    out.save("decision_eval.txt")


if __name__ == "__main__":
    main()
