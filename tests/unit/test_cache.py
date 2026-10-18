from backend.utils import TTLCache


def test_ttl_cache_keeps_recent_values_and_evicts_oldest():
    cache = TTLCache[str](max_size=2, ttl_seconds=60)
    cache.set("one", "first")
    cache.set("two", "second")
    assert cache.get("one") == "first"

    cache.set("three", "third")

    assert cache.get("one") == "first"
    assert cache.get("two") is None
    assert cache.get("three") == "third"


def test_ttl_cache_can_be_disabled():
    cache = TTLCache[str](max_size=0, ttl_seconds=60)
    cache.set("key", "value")
    assert cache.get("key") is None
