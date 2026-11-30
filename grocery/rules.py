"""Versioned rule sets for the recipe decision. Loaded into PostgreSQL table rule_sets.

A rule set is never edited in place: a change adds a new version and closes the old
one with valid_to, so every stored decision can still be explained with the rules it used.
The ids below are what grocery/decide.py checks, in the listed order; the first rule
that fires decides.
"""

R1 = {"id": "r1", "outcome": "needs_more_information",
      "condition": "the customer has no allergy record (allergies_recorded_at is null): "
                   "'no allergies' and 'never asked' must not look the same"}
R2 = {"id": "r2", "outcome": "rejected_unsafe",
      "condition": "an allergen of the customer is reachable in Neo4j from a product of the recipe "
                   "(known unsafe evidence wins over missing evidence elsewhere)"}
R3 = {"id": "r3", "outcome": "needs_more_information",
      "condition": "a product of the recipe has no ingredient list in PostgreSQL, has no node in Neo4j, "
                   "or its Neo4j copy holds an older version than PostgreSQL"}
R4 = {"id": "r4", "outcome": "not_available",
      "condition": "a product of the recipe is out of stock in PostgreSQL (safe in-stock alternatives are listed)"}
R5 = {"id": "r5", "outcome": "recommended",
      "condition": "none of the above: safe and every product in stock (total price is stored)"}

RULE_SETS = [
    {"version": 1, "rules": [R2, R4, R5],
     "description": "Project presentation I behaviour, recorded afterwards: an empty allergen answer "
                    "counts as safe, missing or stale data is not checked.",
     "valid_from": "2026-10-22T00:00:00+00:00", "valid_to": "2026-11-23T00:00:00+00:00"},
    {"version": 2, "rules": [R1, R2, R3, R4, R5],
     "description": "Missing evidence (allergy record, ingredient list, current graph copy) gives "
                    "needs_more_information instead of a guess.",
     "valid_from": "2026-11-23T00:00:00+00:00", "valid_to": None},
]
