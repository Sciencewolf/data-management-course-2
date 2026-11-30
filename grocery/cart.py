"""Shopping cart per customer in Redis.

Key cart:{customer_id} is a hash of product_id -> quantity. Every write resets
the TTL, so a cart expires after CART_TTL_SECONDS of inactivity. The field
_updated_at records the last change; the customer id in the key is the source id.

    python -m grocery.cart                 # seeds the generated carts
    python -m grocery.cart --expiry-demo   # add, read, wait past a short TTL, read again
"""
import argparse
import json
import time
from datetime import datetime, timezone

from grocery import stores
from grocery.config import CART_TTL_SECONDS, DATA_DIR

META = "_updated_at"


def key(customer_id):
    return f"cart:{customer_id}"


def _touch(r, customer_id, ttl):
    pipe = r.pipeline()
    pipe.hset(key(customer_id), META, datetime.now(timezone.utc).isoformat())
    pipe.expire(key(customer_id), ttl)
    pipe.execute()


def add(r, customer_id, product_id, quantity=1, ttl=CART_TTL_SECONDS):
    r.hincrby(key(customer_id), product_id, quantity)
    _touch(r, customer_id, ttl)


def remove(r, customer_id, product_id, ttl=CART_TTL_SECONDS):
    r.hdel(key(customer_id), product_id)
    _touch(r, customer_id, ttl)


def read(r, customer_id):
    """Items in the cart; reading does not extend the TTL."""
    return {pid: int(q) for pid, q in r.hgetall(key(customer_id)).items() if pid != META}


def expiry_demo(ttl=3):
    from grocery.compare_vectors import Report
    out, r, customer = Report(), stores.redis_client(), "C0500"
    r.delete(key(customer))
    add(r, customer, "P0185", 2, ttl=ttl)
    add(r, customer, "P0218", 1, ttl=ttl)
    out(f"add P0185 x2, P0218 x1 with TTL {ttl}s -> read {read(r, customer)}, TTL {r.ttl(key(customer))}s")
    remove(r, customer, "P0218", ttl=ttl)
    out(f"remove P0218 (TTL reset) -> read {read(r, customer)}, TTL {r.ttl(key(customer))}s")
    time.sleep(ttl + 1)
    out(f"after {ttl + 1}s without changes -> read {read(r, customer)}, key exists: {bool(r.exists(key(customer)))}")
    out.save("cart_expiry.txt")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--expiry-demo", action="store_true")
    if ap.parse_known_args()[0].expiry_demo:
        return expiry_demo()
    r = stores.redis_client()
    for k in r.scan_iter("cart:*"):
        r.delete(k)
    carts = json.loads((DATA_DIR / "carts.json").read_text())
    for cart in carts:
        for pid, qty in cart["items"].items():
            r.hset(key(cart["customer_id"]), pid, qty)
        _touch(r, cart["customer_id"], CART_TTL_SECONDS)
    print(f"redis carts {sum(1 for _ in r.scan_iter('cart:*'))} keys, TTL {CART_TTL_SECONDS}s")


if __name__ == "__main__":
    main()
