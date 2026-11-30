"""Turn the Redis cart into an order in one PostgreSQL transaction.

For each product the stock is decreased with a conditional UPDATE: the row lock makes
a concurrent buyer wait, and after the first commit its WHERE quantity >= q no longer
matches, so it updates 0 rows and the whole order is rolled back. The cart is deleted
only after the commit. Products are locked in sorted order, so two checkouts never wait
for each other in a cycle.

checkout_naive is the version that reads the quantity, checks it in Python and writes
the new value back. Two buyers can read the same quantity, and both commit (lost update).
It is kept only for the before/after measurement in tests/concurrency_test.py.
"""
import time

from grocery import cart


class OutOfStock(Exception):
    pass


class EmptyCart(Exception):
    pass


def _create_order(pg, customer_id, items):
    order_id = pg.execute("INSERT INTO orders (customer_id, status, created_at) VALUES (%s, 'placed', now()) "
                          "RETURNING id", (customer_id,)).fetchone()[0]
    with pg.cursor() as cur:
        cur.executemany("INSERT INTO order_items SELECT %s, product_id, %s, unit_price FROM prices WHERE product_id = %s",
                        [(order_id, q, pid) for pid, q in sorted(items.items())])
    return order_id


def checkout(pg, r, customer_id, pause=0.0):
    """Returns the new order id; raises OutOfStock (nothing written) or EmptyCart."""
    items = cart.read(r, customer_id)
    if not items:
        raise EmptyCart(customer_id)
    with pg.transaction():
        for pid in sorted(items):
            time.sleep(pause)  # test hook: widens the window between two buyers
            if pg.execute("UPDATE stock SET quantity = quantity - %(q)s, updated_at = now() "
                          "WHERE product_id = %(p)s AND quantity >= %(q)s RETURNING quantity",
                          {"p": pid, "q": items[pid]}).fetchone() is None:
                raise OutOfStock(pid)  # leaving the block with an exception rolls back
        order_id = _create_order(pg, customer_id, items)
    r.delete(cart.key(customer_id))
    return order_id


def checkout_naive(pg, r, customer_id, pause=0.0):
    """Read, check in Python, write back: unsafe under concurrency (for the measurement only)."""
    items = cart.read(r, customer_id)
    if not items:
        raise EmptyCart(customer_id)
    with pg.transaction():
        for pid in sorted(items):
            (have,) = pg.execute("SELECT quantity FROM stock WHERE product_id = %s", (pid,)).fetchone()
            if have < items[pid]:
                raise OutOfStock(pid)
            time.sleep(pause)  # the other buyer reads the same quantity meanwhile
            pg.execute("UPDATE stock SET quantity = %s, updated_at = now() WHERE product_id = %s",
                       (have - items[pid], pid))
        order_id = _create_order(pg, customer_id, items)
    r.delete(cart.key(customer_id))
    return order_id
