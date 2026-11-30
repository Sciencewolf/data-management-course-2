"""Generate the data and load all five stores in dependency order.

PostgreSQL first (system of record), then MongoDB (recipes), then the derived
copies: Neo4j from PostgreSQL, vectors from MongoDB + Neo4j, Redis carts;
the Redis decision cache is emptied because the decisions table starts empty.

    python -m grocery.setup_all
"""
from grocery import cart, decide, generate, load_mongo, load_neo4j, load_postgres, load_vectors, stores


def main():
    for step in (generate, load_postgres, load_mongo, load_neo4j, load_vectors, cart):
        print(f"\n== {step.__name__} ==")
        step.main()
    # cached decisions point to rows of the decisions table, which load_postgres recreated
    print(f"redis cached decisions deleted: {decide.clear_cache(stores.redis_client())}")


if __name__ == "__main__":
    main()
