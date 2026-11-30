"""PostgreSQL alone vs Neo4j for "every allergen reachable from a recipe's products".

Both answer for all recipes at once; the answers are compared recipe by recipe and
each is timed (median of REPEATS runs, warm caches).

    python -m grocery.pg_vs_neo4j      # also writes results/pg_vs_neo4j.txt
"""
import statistics

from grocery import stores
from grocery.compare_vectors import Report
from grocery.queries import PRODUCT_ALLERGENS_SQL, RECIPES_ALLERGENS_CYPHER, allergens_for_recipes, allergens_for_recipes_pg
from grocery.search import timed

REPEATS = 20


def main():
    out = Report()
    pg, db, driver = stores.postgres(vector=False), stores.mongo(), stores.neo4j()
    recipes = [{"id": d["_id"], "product_ids": d["product_ids"]}
               for d in db.recipes.find({}, {"product_ids": 1}).sort("_id")]
    with driver.session() as s:
        neo, pgr = allergens_for_recipes(s, recipes), allergens_for_recipes_pg(pg, recipes)
        neo_ms = [timed(allergens_for_recipes, s, recipes)[1] for _ in range(REPEATS)]
        pg_ms = [timed(allergens_for_recipes_pg, pg, recipes)[1] for _ in range(REPEATS)]
    driver.close()
    differ = [rid for rid in neo if neo[rid] != pgr.get(rid)]
    out(f"Allergens of all {len(recipes)} recipes, PostgreSQL WITH RECURSIVE vs Neo4j variable-length path")
    out(f"  same answer for {len(recipes) - len(differ)} / {len(recipes)} recipes"
        f"{'; different: ' + str(differ) if differ else ''}")
    out(f"  PostgreSQL (recursive CTE, product_ingredients + ingredient_components): median "
        f"{statistics.median(pg_ms):.1f} ms, max {max(pg_ms):.1f} ms over {REPEATS} runs")
    out(f"  Neo4j (one Cypher pattern, CONTAINS*1..):                                median "
        f"{statistics.median(neo_ms):.1f} ms, max {max(neo_ms):.1f} ms over {REPEATS} runs")
    out(f"  query size: SQL {len(PRODUCT_ALLERGENS_SQL.split())} words + a Python union per recipe; "
        f"Cypher {len(RECIPES_ALLERGENS_CYPHER.split())} words")
    out.save("pg_vs_neo4j.txt")


if __name__ == "__main__":
    main()
