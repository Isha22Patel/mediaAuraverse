# Python demo: Unified cacheGetOrFetch for Postgres + MongoDB using Redis (with fallbacks)
# This code tries to connect to real Postgres, MongoDB and Redis. If any connection fails (likely in sandbox),
# it will fall back to in-memory mock implementations so the demo still runs.
#
# Requirements (for real use):
#   pip install psycopg2-binary pymongo redis
#
# This demo shows:
# - cache_get_or_fetch(key, fetch_fn, ttl)
# - example Postgres schema: users(id SERIAL PRIMARY KEY, name TEXT, age INT, email TEXT)
# - example MongoDB collection: products({_id, name, price, tags})


import json
import time

# Try to import real clients; if missing, create simple mocks.
try:
    import redis as redis_lib
    REAL_REDIS = True
except Exception:
    REAL_REDIS = False

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
    REAL_PG = True
except Exception:
    REAL_PG = False

try:
    from pymongo import MongoClient
    REAL_MONGO = True
except Exception:
    REAL_MONGO = False


# -------------------------
# Simple in-memory fallback cache when Redis isn't available
# -------------------------
class InMemoryCache:
    def __init__(self):
        self.store = {}  # key -> (value_json, expire_at or None)
    def get(self, key):
        item = self.store.get(key)
        if not item:
            return None
        value_json, expire_at = item
        if expire_at and time.time() > expire_at:
            del self.store[key]
            return None
        return value_json
    def set(self, key, value_json, ex=None):
        expire_at = time.time() + ex if ex else None
        self.store[key] = (value_json, expire_at)
    def delete(self, key):
        if key in self.store: del self.store[key]


# -------------------------
# Redis wrapper: uses real Redis if available, otherwise in-memory fallback
# -------------------------
class CacheLayer:
    def __init__(self):
        if REAL_REDIS:
            try:
                self.client = redis_lib.Redis(host="localhost", port=6379, db=0, decode_responses=True)
                # quick ping to ensure availability
                self.client.ping()
                self._is_real = True
            except Exception:
                self.client = InMemoryCache()
                self._is_real = False
        else:
            self.client = InMemoryCache()
            self._is_real = False

    def get(self, key):
        if self._is_real:
            return self.client.get(key)  # returns str or None
        else:
            return self.client.get(key)

    def set(self, key, value_json, ex=None):
        if self._is_real:
            # redis-py expects seconds as ex
            self.client.set(key, value_json, ex=ex)
        else:
            self.client.set(key, value_json, ex=ex)

    def delete(self, key):
        if self._is_real:
            self.client.delete(key)
        else:
            self.client.delete(key)

cache = CacheLayer()

# -------------------------
# Database connectors with fallbacks
# -------------------------
# Postgres fallback dataset
_PG_FALLBACK = {
    1: {"id": 1, "name": "John", "age": 28, "email": "john@example.com"},
    2: {"id": 2, "name": "Aditi", "age": 25, "email": "aditi@example.com"},
}

# Mongo fallback dataset (list of products)
_MONGO_FALLBACK = [
    {"_id": "p1", "name": "Laptop", "price": 899.0, "tags": ["electronics", "computers"]},
    {"_id": "p2", "name": "Notebook", "price": 2.5, "tags": ["stationery"]},
]

class PostgresClient:
    def __init__(self):
        if REAL_PG:
            try:
                # Adjust connection params to match your environment
                self.conn = psycopg2.connect(dbname="demo", user="postgres", password="postgres", host="localhost", port=5432)
                self.cur = self.conn.cursor(cursor_factory=RealDictCursor)
                self._is_real = True
            except Exception:
                self.conn = None
                self._is_real = False
        else:
            self.conn = None
            self._is_real = False

    def fetch_user_by_id(self, user_id):
        if self._is_real:
            sql = "SELECT id, name, age, email FROM users WHERE id = %s;"
            self.cur.execute(sql, (user_id,))
            row = self.cur.fetchone()
            return dict(row) if row else None
        else:
            # fallback
            return _PG_FALLBACK.get(user_id)

class MongoClientWrapper:
    def __init__(self):
        if REAL_MONGO:
            try:
                # Adjust connection params to match your environment
                self.client = MongoClient("mongodb://localhost:27017/", serverSelectionTimeoutMS=2000)
                # quick ping to validate
                self.client.server_info()
                self.db = self.client["demo"]
                self._is_real = True
            except Exception:
                self.client = None
                self._is_real = False
        else:
            self.client = None
            self._is_real = False

    def fetch_all_products(self):
        if self._is_real:
            col = self.db["products"]
            docs = list(col.find({}))
            # convert ObjectId to str if needed
            for d in docs:
                d["_id"] = str(d["_id"])
            return docs
        else:
            return _MONGO_FALLBACK.copy()


pg = PostgresClient()
mongo = MongoClientWrapper()

# -------------------------
# The cacheGetOrFetch implementation
# -------------------------
def cache_get_or_fetch(key: str, fetch_fn, ttl_seconds: int = 300):
    """
    - key: Redis key
    - fetch_fn: function that returns a JSON-serializable Python object when called
    - ttl_seconds: expiration in seconds
    """
    cached = cache.get(key)
    if cached:
        try:
            # cached is JSON string
            return json.loads(cached), True  # second value indicates it was a cache hit
        except Exception:
            # If parse error, fallthrough to fetch fresh
            pass

    # Cache miss -> call fetch_fn
    data = fetch_fn()
    # Serialize and store in cache
    payload = json.dumps(data, default=str)
    cache.set(key, payload, ex=ttl_seconds)
    return data, False

# -------------------------
# Example fetch functions using Postgres and MongoDB
# -------------------------

def fetch_user_from_postgres(user_id):
    # This function will be passed as fetch_fn (wrapped as lambda)
    return pg.fetch_user_by_id(user_id)

def fetch_products_from_mongo():
    return mongo.fetch_all_products()

# -------------------------
# Demo run: show cache miss vs hit with timings
# -------------------------
def demo():
    print("Cache backend is real Redis:", getattr(cache, "_is_real", False))
    print("Postgres connected:", pg._is_real)
    print("Mongo connected:", mongo._is_real)
    print()

    # Example 1: Fetch user id=1 (Postgres)
    key_user = "cache:pg:user:1"
    # First call: miss
    start = time.time()
    result1, hit1 = cache_get_or_fetch(key_user, lambda: fetch_user_from_postgres(1), ttl_seconds=60)
    t1 = time.time() - start
    print(f"PG user fetch 1 (hit={hit1}) took {t1:.4f}s -> {result1}")

    # Second call: should be hit
    start = time.time()
    result2, hit2 = cache_get_or_fetch(key_user, lambda: fetch_user_from_postgres(1), ttl_seconds=60)
    t2 = time.time() - start
    print(f"PG user fetch 2 (hit={hit2}) took {t2:.4f}s -> {result2}")

    print()

    # Example 2: Fetch products (Mongo)
    key_products = "cache:mongo:products:all"
    start = time.time()
    products1, phit1 = cache_get_or_fetch(key_products, fetch_products_from_mongo, ttl_seconds=120)
    t3 = time.time() - start
    print(f"Mongo products fetch 1 (hit={phit1}) took {t3:.4f}s -> {products1}")

    start = time.time()
    products2, phit2 = cache_get_or_fetch(key_products, fetch_products_from_mongo, ttl_seconds=120)
    t4 = time.time() - start
    print(f"Mongo products fetch 2 (hit={phit2}) took {t4:.4f}s -> {products2}")

    print()
    print("Demo complete. You can adapt the fetch functions to your own DB queries.")

if __name__ == "__main__":
    demo()
