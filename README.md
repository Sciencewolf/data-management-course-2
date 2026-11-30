# data-management-course
Data Management Course project: **Recipe and grocery service with allergens** (project 5).

The service decides, for a customer and a recipe, whether the recipe can be **recommended**
(safe for the customer's allergies, every product in stock), is **rejected as unsafe**, is
**not available**, or **needs more information** (missing allergy record, missing ingredient
list, stale graph copy). It uses PostgreSQL, MongoDB, Redis and Neo4j, and runs the vector
search twice, in pgvector and in Qdrant.

- Data model of all five stores: [docs/data_model.md](docs/data_model.md)
- Measurement plan and measured results: [docs/measurement_plan.md](docs/measurement_plan.md)
- Report (3–4 pages): [docs/report.pdf](docs/report.pdf)
- Slides of Project presentation II (Hungarian): [docs/presentation_pp2.pdf](docs/presentation_pp2.pdf)

**Reproduce every result file in `results/` with one command** (rebuilds all stores first, ~20 s
after the first model download):

```bash
.venv/bin/python -m grocery.run_all
```

## First-time setup

Needs Docker Desktop and Python 3.12+. Run every command from the project folder.

```bash
docker compose up -d
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m grocery.setup_all          # generate data, load all five stores (~1 min)
```

MongoDB is pinned to 8.2.12 because 8.0 does not start on Linux kernels 6.19 and newer
(SERVER-121912), which recent Docker Desktop versions use.

## Every time you start

1. Open **Docker Desktop**, then start the databases:

   ```bash
   docker compose up -d
   ```

2. Shopping carts in Redis expire after 30 minutes on purpose. Refill them before a demo:

   ```bash
   .venv/bin/python -m grocery.cart
   ```

3. If anything looks wrong, rebuild everything from scratch with `.venv/bin/python -m grocery.setup_all`.
   Running `load_postgres` on its own also empties the pgvector table, so prefer `setup_all`.

## Using it

### The decision (new since Project presentation I)

```bash
.venv/bin/python -m grocery.decide "quick vegetarian dinner" --customer C0007   # retrieve, then decide each
.venv/bin/python -m grocery.decide --customer C0003 --recipe R0002             # needs_more_information (r3)
.venv/bin/python -m grocery.decide --customer C0003 --recipe R0002 --rules 1   # same case under the old rules
.venv/bin/python -m grocery.explain 70      # explain a stored decision (70 = the one update_demo makes after run_all)
```

Rules r1–r5 are versioned in table `rule_sets` (`grocery/rules.py`). Every decision is stored in
`decisions` with its inputs (`decision_inputs`: store, source id, source version, refresh time)
and the retrieved recipe ids (`decision_passages`); Redis caches it as `decision:{customer}:{recipe}`.

| Command | What it shows | Saved to |
|---|---|---|
| `python -m grocery.evaluate_decisions` | M6: 28 labelled decision cases under rule sets v2 and v1 | `results/decision_eval.txt` |
| `python -m tests.concurrency_test` | M7: two buyers, the last unit, 50 rounds; naive vs safe checkout; rollback test | `results/concurrency_test.txt` |
| `python -m grocery.update_demo` | one source change: before / stale / after refresh, and the explained decision | `results/source_change.txt`, `results/explain_decision.txt` |
| `python -m grocery.pg_vs_neo4j` | PostgreSQL `WITH RECURSIVE` vs Neo4j on all recipes | `results/pg_vs_neo4j.txt` |
| `python -m grocery.hybrid` | pgvector + full-text search with RRF on the 20 labelled requests | `results/hybrid_search.txt` |
| `python -m grocery.cart --expiry-demo` | a cart expiring after its TTL | `results/cart_expiry.txt` |

### Recommend safe recipes (vector search only, Project presentation I)

```bash
.venv/bin/python -m grocery.search "quick vegetarian dinner" --customer C0007
```

C0007 is allergic to EGG, GLU, MLK and NUT. The output shows the top 5 recipes from
**pgvector** (one SQL statement) and from **Qdrant** (three steps), with prices.
Try other requests and customers, e.g. C0002 (CRU, GLU, PNT, SOY):

```bash
.venv/bin/python -m grocery.search "spicy Thai curry" --customer C0002
```

### Required queries and measurements

| Command | What it shows |
|---|---|
| `.venv/bin/python -m grocery.queries` | PostgreSQL: can the recipe be bought now, total price; Neo4j: its allergens and safe substitutes; MongoDB: recipes under 30 min using a product |
| `.venv/bin/python -m grocery.compare_vectors` | pgvector vs Qdrant: ANN recall@10, shared ids, the 5 % filter test, latency |
| `.venv/bin/python -m grocery.evaluate` | safety (0 unsafe recipes, checked against PostgreSQL) and recall@5 / MRR |

`compare_vectors` and `evaluate` also save their output in `results/`.

## Showing each store

Local development credentials are in `docker-compose.yml` / `.env.example`.

### Neo4j graph: http://localhost:7474

Log in with user `neo4j` and the password from `docker-compose.yml`. Allergens hidden inside the pesto products:

```cypher
MATCH path = (p:Product)-[:CONTAINS*1..]->(:Ingredient)-[:HAS_ALLERGEN]->(:Allergen)
WHERE p.name CONTAINS 'Pesto'
RETURN path
```

Why oat drink is not a safe milk substitute for a gluten allergy:

```cypher
MATCH path = (:Ingredient {source_id: 'milk'})-[:CAN_BE_REPLACED_BY]->(s)
OPTIONAL MATCH hidden = (s)-[:CONTAINS*0..]->()-[:HAS_ALLERGEN]->()
RETURN path, hidden
```

### Qdrant dashboard: http://localhost:6333/dashboard

Collections → `recipes` shows the 224 points with their metadata (cuisine, allergen codes, product ids).

### MongoDB

The `$jsonSchema` validator rejects a recipe without `product_ids`:

```bash
docker compose exec mongo mongosh grocery --eval 'db.recipes.insertOne({_id:"R9999",title:"Broken",cuisine:"x",course:"main",preparation_minutes:10,steps:["Mix."]})'
```

### Redis

List some cart keys (run `grocery.cart` first if they expired):

```bash
docker compose exec redis redis-cli --scan --pattern 'cart:*' --count 1000 | head -3
```

Then, with one of the printed keys (e.g. `cart:C0123`), show its contents and remaining seconds:

```bash
docker compose exec redis redis-cli HGETALL cart:C0123
```

```bash
docker compose exec redis redis-cli TTL cart:C0123
```

### PostgreSQL

Opens a database console; `\dt` lists the tables, `\q` quits:

```bash
docker compose exec postgres psql -U grocery
```

## Explaining a stored decision in SQL

```sql
SELECT d.id, d.decided_at, d.outcome, d.rule_id, d.rule_version, d.reason,
       i.store, i.source_id, i.source_version, i.refreshed_at, i.value
FROM decisions d JOIN decision_inputs i ON i.decision_id = d.id
WHERE d.id = 70 ORDER BY i.store, i.source_id;
```

## Layout

| Path | What |
|---|---|
| `grocery/catalog.py` | hand-written reference data: allergens, ingredients, substitutes, dish templates |
| `grocery/generate.py` | synthetic data generator (seed 42) → `data/*.json` |
| `grocery/load_*.py`, `grocery/cart.py` | loaders for each store; `cart.py` is also the Redis cart API |
| `grocery/queries.py` | required queries for PostgreSQL, MongoDB and Neo4j; the PostgreSQL-only recursive allergen query |
| `grocery/search.py` | vector search in pgvector and Qdrant, and the joined single-SQL query |
| `grocery/rules.py`, `grocery/decide.py` | versioned rule sets; the decision, its storage and the Redis decision cache |
| `grocery/checkout.py` | cart → order in one PostgreSQL transaction (and the naive version for comparison) |
| `grocery/refresh.py`, `grocery/update_demo.py` | source change of one product, refresh of its derived copies |
| `grocery/explain.py` | explanation of a stored decision from its rows |
| `grocery/compare_vectors.py`, `grocery/evaluate.py`, `grocery/evaluate_decisions.py`, `grocery/hybrid.py`, `grocery/pg_vs_neo4j.py`, `tests/concurrency_test.py` | measurements; output also saved in `results/` |
| `grocery/run_all.py` | rebuild + every measurement in order |
| `sql/postgres_schema.sql` | PostgreSQL DDL including the pgvector table |
| `tests/cases/` | test cases and labels, written before tuning (dated inside each file) |
| `results/pp1_baseline/` | results saved at Project presentation I, unchanged |
