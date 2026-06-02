"""Demo bug #8: LRU cache that evicts the newest item instead of oldest.

`LruCache(capacity)` tracks insertion order in a list. On overflow,
the cache should evict the OLDEST (least-recently-used) entry. The
buggy implementation pops from the end (newest) instead of from the
front (oldest).

Run normally:
  $ python examples/buggy_lru_evict.py
  RuntimeError: oldest key 'a' should be evicted; cache keys: ['a', 'b', 'c']
"""

from __future__ import annotations


class LruCache:
    """Fixed-capacity cache evicting least-recently-used on overflow."""

    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        self._order: list[str] = []
        self._store: dict[str, int] = {}

    def put(self, key: str, value: int) -> None:
        if key in self._store:
            self._order.remove(key)
        elif len(self._store) >= self.capacity:
            # BUG: popping the LAST element evicts the newest
            # entry; LRU should evict the FIRST (oldest).
            evicted = self._order.pop()
            del self._store[evicted]
        self._order.append(key)
        self._store[key] = value

    def keys(self) -> list[str]:
        return list(self._order)


def main() -> None:
    cache = LruCache(capacity=3)
    cache.put("a", 1)
    cache.put("b", 2)
    cache.put("c", 3)
    # Adding "d" should evict "a" (oldest).
    cache.put("d", 4)
    keys = cache.keys()
    if "a" in keys:
        raise RuntimeError(
            f"oldest key 'a' should be evicted; cache keys: {keys}"
        )
    if "d" not in keys:
        raise RuntimeError(
            f"newest key 'd' should be present; cache keys: {keys}"
        )
    print(f"ok: oldest evicted, newest kept; cache: {keys}")


if __name__ == "__main__":
    main()
