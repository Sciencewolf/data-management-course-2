"""M7: two customers check out the last unit of a product at the same moment.

Each round sets the stock of one product to 1, puts it in two carts, and starts both
checkouts together (threading.Barrier, one PostgreSQL connection per thread). Expected
with grocery.checkout.checkout: exactly one order commits, the other gets OutOfStock,
and the stock ends at 0. The naive read-check-write version is run the same way for
the before/after comparison. A transaction test shows that a failing second item rolls
back the first. The product's stock and the carts are restored at the end and the test
orders are deleted.

    python -m tests.concurrency_test       # also writes results/concurrency_test.txt
"""
import threading
from collections import Counter

from grocery import cart, stores
from grocery.checkout import OutOfStock, checkout, checkout_naive
from grocery.compare_vectors import Report

ROUNDS = 50
PRODUCT = "P0001"
OTHER = "P0002"
BUYERS = ["C0498", "C0499"]
PAUSE = 0.02  # seconds between the stock read/lock and the write, in both versions


def race(fn, pg_admin, r, conns):
    pg_admin.execute("UPDATE stock SET quantity = 1 WHERE product_id = %s", (PRODUCT,))
    for c in BUYERS:
        r.delete(cart.key(c))
        cart.add(r, c, PRODUCT, 1)
    barrier, results = threading.Barrier(len(BUYERS)), {}

    def buy(customer, conn):
        barrier.wait()
        try:
            results[customer] = ("order", fn(conn, r, customer, pause=PAUSE))
        except OutOfStock:
            results[customer] = ("out_of_stock", None)
        except Exception as e:  # anything else is a failure of the test
            results[customer] = ("error", f"{type(e).__name__}: {e}")

    threads = [threading.Thread(target=buy, args=(c, conn)) for c, conn in zip(BUYERS, conns)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    (stock,) = pg_admin.execute("SELECT quantity FROM stock WHERE product_id = %s", (PRODUCT,)).fetchone()
    orders = [v for kind, v in results.values() if kind == "order"]
    return Counter(kind for kind, _ in results.values()), stock, orders, results


def run(out, name, fn, pg_admin, r):
    conns = [stores.postgres(vector=False) for _ in BUYERS]
    outcomes, created, stocks, errors = Counter(), [], [], []
    for _ in range(ROUNDS):
        kinds, stock, orders, results = race(fn, pg_admin, r, conns)
        created += orders
        stocks.append(stock)
        sold = len(orders)
        outcomes["1 commit + 1 out_of_stock" if kinds == Counter(order=1, out_of_stock=1)
                 else f"{sold} commits (oversold by {sold - 1})" if sold > 1 else str(dict(kinds))] += 1
        errors += [v for kind, v in results.values() if kind == "error"]
    for c in conns:
        c.close()
    out(f"  {name:38s} {ROUNDS} rounds: " + ", ".join(f"{k}: {v}" for k, v in outcomes.most_common()))
    out(f"  {'':38s} units sold {len(created)} of {ROUNDS} available; final stock per round: "
        f"min {min(stocks)}, max {max(stocks)}; other errors: {errors[:2] or 'none'}")
    return created, outcomes


def transaction_test(out, pg_admin, r):
    """Cart with two products; the first (in lock order) is in stock and is decreased, the second
    is out of stock: the decrease of the first must be rolled back and no order written."""
    first, second = sorted([PRODUCT, OTHER])
    saved = dict(pg_admin.execute("SELECT product_id, quantity FROM stock WHERE product_id = ANY(%s)",
                                  ([first, second],)).fetchall())
    pg_admin.execute("UPDATE stock SET quantity = 5 WHERE product_id = %s", (first,))
    pg_admin.execute("UPDATE stock SET quantity = 0 WHERE product_id = %s", (second,))
    (orders_before,) = pg_admin.execute("SELECT count(*) FROM orders").fetchone()
    customer = BUYERS[0]
    r.delete(cart.key(customer))
    cart.add(r, customer, first, 2)
    cart.add(r, customer, second, 1)
    try:
        checkout(pg_admin, r, customer)
        result = "committed (WRONG)"
    except OutOfStock as e:
        result = f"OutOfStock({e})"
    (first_after,) = pg_admin.execute("SELECT quantity FROM stock WHERE product_id = %s", (first,)).fetchone()
    (orders_after,) = pg_admin.execute("SELECT count(*) FROM orders").fetchone()
    kept = cart.read(r, customer) == {first: 2, second: 1}
    out(f"  cart {{{first}: 2, {second}: 1}}, stock {first}=5, {second}=0; {first} is decreased first -> {result}; "
        f"{first} stock after: {first_after} (expected 5), new orders: {orders_after - orders_before} (expected 0), "
        f"cart kept: {kept}")
    with pg_admin.transaction():
        for pid, q in saved.items():
            pg_admin.execute("UPDATE stock SET quantity = %s WHERE product_id = %s", (q, pid))
    return result.startswith("OutOfStock") and first_after == 5 and orders_after == orders_before and kept


def main():
    out = Report()
    pg_admin, r = stores.postgres(vector=False), stores.redis_client()
    (original,) = pg_admin.execute("SELECT quantity FROM stock WHERE product_id = %s", (PRODUCT,)).fetchone()
    saved_carts = {c: cart.read(r, c) for c in BUYERS}
    (isolation,) = pg_admin.execute("SHOW default_transaction_isolation").fetchone()
    out(f"Concurrency: 2 buyers, the last unit of {PRODUCT}, {ROUNDS} rounds per version, "
        f"isolation {isolation}, pause {PAUSE * 1000:.0f} ms before the write")
    created = []
    try:
        new, safe = run(out, "checkout (conditional UPDATE)", checkout, pg_admin, r)
        created += new
        new, naive = run(out, "checkout_naive (read, check, write)", checkout_naive, pg_admin, r)
        created += new
        out("\nTransaction: a failing item rolls back the whole order")
        ok = transaction_test(out, pg_admin, r)
        passed = safe == Counter({"1 commit + 1 out_of_stock": ROUNDS}) and ok
        out(f"\nResult: checkout {'PASSES' if passed else 'FAILS'} "
            f"({safe['1 commit + 1 out_of_stock']}/{ROUNDS} rounds with exactly one commit; transaction test "
            f"{'passed' if ok else 'failed'}); naive version oversold in "
            f"{sum(v for k, v in naive.items() if 'oversold' in k)}/{ROUNDS} rounds")
    finally:
        with pg_admin.transaction():
            pg_admin.execute("DELETE FROM order_items WHERE order_id = ANY(%s)", (created,))
            pg_admin.execute("DELETE FROM orders WHERE id = ANY(%s)", (created,))
            pg_admin.execute("UPDATE stock SET quantity = %s WHERE product_id = %s", (original, PRODUCT))
        for c, items in saved_carts.items():
            r.delete(cart.key(c))
            for pid, q in items.items():
                cart.add(r, c, pid, q)
    out.save("concurrency_test.txt")


if __name__ == "__main__":
    main()
