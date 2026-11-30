-- PostgreSQL: system of record for business entities (products, stock, prices,
-- customers with allergies, orders) and for the product -> ingredient -> allergen
-- reference data that Neo4j copies. recipe_vectors is a derived copy of MongoDB recipes.
CREATE EXTENSION IF NOT EXISTS vector;

DROP TABLE IF EXISTS decision_passages, decision_inputs, decisions, rule_sets,
    recipe_vectors, order_items, orders, customer_allergies, customers,
    prices, stock, product_ingredients, products, ingredient_substitutes,
    ingredient_components, ingredient_allergens, ingredients, allergens CASCADE;
DROP SEQUENCE IF EXISTS order_number;

CREATE TABLE allergens (
    code        char(3) PRIMARY KEY,
    name        text NOT NULL
);

CREATE TABLE ingredients (
    id          text PRIMARY KEY,
    name        text NOT NULL,
    category    text NOT NULL
);

CREATE TABLE ingredient_allergens (
    ingredient_id text    REFERENCES ingredients(id),
    allergen_code char(3) REFERENCES allergens(code),
    PRIMARY KEY (ingredient_id, allergen_code)
);

-- composite ingredients: pesto is made of basil, pine nuts, parmesan, olive oil
CREATE TABLE ingredient_components (
    parent_id    text REFERENCES ingredients(id),
    component_id text REFERENCES ingredients(id),
    PRIMARY KEY (parent_id, component_id),
    CHECK (parent_id <> component_id)
);

CREATE TABLE ingredient_substitutes (
    ingredient_id text REFERENCES ingredients(id),
    substitute_id text REFERENCES ingredients(id),
    PRIMARY KEY (ingredient_id, substitute_id)
);

CREATE TABLE products (
    id          text PRIMARY KEY,
    name        text NOT NULL,
    brand       text NOT NULL,
    category    text NOT NULL,
    package     text NOT NULL,
    -- version + updated_at let every derived copy say which source version it holds
    version     integer NOT NULL DEFAULT 1 CHECK (version >= 1),
    updated_at  timestamptz NOT NULL
);
-- A product without product_ingredients rows has no ingredient list on record
-- (not "contains nothing"): the decision answers needs_more_information for it.

CREATE TABLE product_ingredients (
    product_id    text REFERENCES products(id),
    ingredient_id text REFERENCES ingredients(id),
    PRIMARY KEY (product_id, ingredient_id)
);

CREATE TABLE stock (
    product_id  text PRIMARY KEY REFERENCES products(id),
    quantity    integer NOT NULL CHECK (quantity >= 0),
    updated_at  timestamptz NOT NULL
);

CREATE TABLE prices (
    product_id  text PRIMARY KEY REFERENCES products(id),
    unit_price  numeric(10, 2) NOT NULL CHECK (unit_price > 0),
    currency    char(3) NOT NULL DEFAULT 'HUF',
    updated_at  timestamptz NOT NULL
);

CREATE TABLE customers (
    id          text PRIMARY KEY,
    name        text NOT NULL,
    email       text NOT NULL UNIQUE,
    created_at  timestamptz NOT NULL,
    -- NULL = the customer never filled in the allergy form; an empty allergy list
    -- with a date means "no allergies", without a date it means "unknown".
    allergies_recorded_at timestamptz,
    version     integer NOT NULL DEFAULT 1 CHECK (version >= 1)
);

CREATE TABLE customer_allergies (
    customer_id   text    REFERENCES customers(id),
    allergen_code char(3) REFERENCES allergens(code),
    PRIMARY KEY (customer_id, allergen_code)
);

CREATE SEQUENCE order_number START 10001;
CREATE TABLE orders (
    id          text PRIMARY KEY DEFAULT 'O' || nextval('order_number'),
    customer_id text NOT NULL REFERENCES customers(id),
    status      text NOT NULL CHECK (status IN ('placed', 'delivered', 'shipped', 'cancelled')),
    created_at  timestamptz NOT NULL
);

CREATE TABLE order_items (
    order_id    text    REFERENCES orders(id),
    product_id  text    REFERENCES products(id),
    quantity    integer NOT NULL CHECK (quantity > 0),
    unit_price  numeric(10, 2) NOT NULL,
    PRIMARY KEY (order_id, product_id)
);
CREATE INDEX ON orders (customer_id);

-- Derived from MongoDB recipes; allergen_codes come from the Neo4j traversal.
CREATE TABLE recipe_vectors (
    recipe_id           text PRIMARY KEY,          -- source id: MongoDB recipes._id
    title               text NOT NULL,
    cuisine             text NOT NULL,
    preparation_minutes integer NOT NULL,
    allergen_codes      text[] NOT NULL,
    product_ids         text[] NOT NULL,
    embedding           vector(384) NOT NULL,      -- all-MiniLM-L6-v2, normalised
    fts                 tsvector NOT NULL,         -- title + description, for hybrid search
    refreshed_at        timestamptz NOT NULL
);
CREATE INDEX recipe_vectors_fts ON recipe_vectors USING gin (fts);
CREATE INDEX recipe_vectors_hnsw ON recipe_vectors
    USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
-- No btree on cuisine on purpose: with it the planner answers filtered queries
-- exactly and the HNSW post-filtering behaviour could not be measured.

-- Decision records (system of record). A rule set is never edited in place:
-- a change adds a new version and closes the old one with valid_to.
CREATE TABLE rule_sets (
    version     integer PRIMARY KEY,
    rules       jsonb NOT NULL,                    -- ordered list of {id, outcome, condition}
    description text NOT NULL,
    valid_from  timestamptz NOT NULL,
    valid_to    timestamptz,
    CHECK (valid_to IS NULL OR valid_to > valid_from)
);
CREATE UNIQUE INDEX rule_sets_one_active ON rule_sets ((true)) WHERE valid_to IS NULL;

CREATE TABLE decisions (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    decided_at   timestamptz NOT NULL DEFAULT now(),
    customer_id  text NOT NULL REFERENCES customers(id),
    recipe_id    text NOT NULL,                    -- source id: MongoDB recipes._id
    request_text text,
    outcome      text NOT NULL CHECK (outcome IN ('recommended', 'rejected_unsafe', 'not_available',
                                                  'needs_more_information')),
    rule_id      text NOT NULL,                    -- the rule that fired
    reason       text NOT NULL,
    details      jsonb NOT NULL DEFAULT '{}',      -- allergen paths, out-of-stock ids, substitutes, price
    rule_version integer NOT NULL REFERENCES rule_sets(version),
    requested_by text NOT NULL DEFAULT 'cli'
);
CREATE INDEX ON decisions (customer_id, recipe_id);

-- Every input value the decision read, with the store, source id and source version.
CREATE TABLE decision_inputs (
    decision_id    bigint NOT NULL REFERENCES decisions(id) ON DELETE CASCADE,
    store          text NOT NULL CHECK (store IN ('postgres', 'mongodb', 'neo4j', 'redis', 'pgvector', 'qdrant')),
    source_id      text NOT NULL,                  -- e.g. customers/C0007, recipes/R0009, Product/P0195
    source_version text,
    refreshed_at   timestamptz,                    -- for derived copies: when the copy was refreshed
    value          jsonb NOT NULL,
    PRIMARY KEY (decision_id, store, source_id)
);

-- When the decision came from a free-text request: the retrieved recipe ids and scores.
CREATE TABLE decision_passages (
    decision_id bigint NOT NULL REFERENCES decisions(id) ON DELETE CASCADE,
    rank        integer NOT NULL CHECK (rank >= 1),
    recipe_id   text NOT NULL,
    score       real NOT NULL,
    system      text NOT NULL CHECK (system IN ('pgvector', 'qdrant')),
    PRIMARY KEY (decision_id, system, rank)
);
