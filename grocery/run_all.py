"""Rebuild every store from scratch and run every measurement, in the order the
results depend on. Every file in results/ comes from this one run.

    python -m grocery.run_all          # ~3 minutes
"""
import contextlib
import io
import sys

from grocery import (cart, compare_vectors, decide, evaluate, evaluate_decisions, hybrid, pg_vs_neo4j, queries,
                     search, setup_all, update_demo)
from grocery.config import RESULTS_DIR
from tests import concurrency_test


class Tee(io.TextIOBase):
    def __init__(self, *streams):
        self.streams = streams

    def write(self, s):
        for st in self.streams:
            st.write(s)
        return len(s)


def capture(name, fn, *argv):
    """Run a CLI main() with argv and save what it prints to results/<name>."""
    buf, old_argv = io.StringIO(), sys.argv
    sys.argv = ["python -m grocery", *argv]
    try:
        with contextlib.redirect_stdout(Tee(sys.stdout, buf)):
            print(f"$ python -m {fn.__module__} {' '.join(argv)}".rstrip())
            fn()
    finally:
        sys.argv = old_argv
    (RESULTS_DIR / name).open("a").write(buf.getvalue() + "\n")


def main():
    RESULTS_DIR.mkdir(exist_ok=True)
    for name in ("queries.txt", "search_example.txt", "decision_example.txt"):
        (RESULTS_DIR / name).write_text("")
    steps = [
        ("setup", setup_all.main),
        ("required queries", lambda: capture("queries.txt", queries.main)),
        ("vector search example", lambda: capture("search_example.txt", search.main,
                                                  "quick vegetarian dinner", "--customer", "C0007")),
        ("M3-M5 pgvector vs Qdrant", compare_vectors.main),
        ("M1-M2 safety and relevance", evaluate.main),
        ("M2 hybrid search", hybrid.main),
        ("PostgreSQL-only alternative", pg_vs_neo4j.main),
        ("M6 decision cases", evaluate_decisions.main),
        ("decision examples", lambda: [
            capture("decision_example.txt", decide.main, "quick vegetarian dinner", "--customer", "C0007"),
            capture("decision_example.txt", decide.main, "--customer", "C0007", "--recipe", "R0049"),
            capture("decision_example.txt", decide.main, "--customer", "C0003", "--recipe", "R0002"),
            capture("decision_example.txt", decide.main, "--customer", "C0003", "--recipe", "R0002", "--rules", "1"),
            capture("decision_example.txt", decide.main, "--customer", "C0056", "--recipe", "R0063")]),
        ("M7 concurrency", concurrency_test.main),
        ("cart expiry", cart.expiry_demo),
        ("source change + explain", update_demo.main),
    ]
    for title, fn in steps:
        print(f"\n######## {title} ########")
        fn()


if __name__ == "__main__":
    main()
