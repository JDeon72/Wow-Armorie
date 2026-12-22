"""Tests du client ForeverDB, sans réseau (transport factice)."""
import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api"))

import foreverdb as F  # noqa: E402


class FakeTransport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, Exception):
            raise r
        return r


def ok(data, **meta):
    return 200, {}, json.dumps({"data": data, "meta": meta}).encode()


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def make(transport, key="fdb_test", **kw):
    clock = kw.pop("clock", Clock())
    db = sqlite3.connect(":memory:")
    return F.ForeverDB(db, key, transport=transport, clock=clock, **kw), clock


class Basics(unittest.TestCase):
    def test_without_key_nothing_is_sent(self):
        t = FakeTransport(ok({"x": 1}))
        c, _ = make(t, key=None)
        self.assertFalse(c.enabled)
        self.assertIsNone(c.item(19019))
        self.assertEqual(t.calls, [])

    def test_headers_and_url(self):
        t = FakeTransport(ok({"id": 19019}, build="70790"))
        c, _ = make(t)
        out = c.item(19019)
        self.assertEqual(out["data"], {"id": 19019})
        url, headers = t.calls[0]
        self.assertEqual(url, "https://foreverdb.net/api/v1/items/19019")
        self.assertEqual(headers["X-API-Key"], "fdb_test")
        self.assertIn("wow-armurerie", headers["User-Agent"])
        self.assertNotIn("fdb_test", url)  # la clé ne passe jamais dans l'URL

    def test_query_parameters_sorted_and_none_dropped(self):
        t = FakeTransport(ok([]))
        c, _ = make(t)
        c.search_items("lin", minLevel=5, maxLevel=None)
        url = t.calls[0][0]
        self.assertTrue(url.startswith("https://foreverdb.net/api/v1/items?"))
        self.assertIn("q=lin", url)
        self.assertIn("minLevel=5", url)
        self.assertNotIn("maxLevel", url)

    def test_cache_hit_avoids_second_call(self):
        t = FakeTransport(ok({"id": 1}))
        c, _ = make(t)
        c.item(1)
        again = c.item(1)
        self.assertEqual(len(t.calls), 1)
        self.assertFalse(again["_cache"]["stale"])
        self.assertEqual(c.usage_today()["requests"], 1)

    def test_expired_cache_refetches(self):
        t = FakeTransport(ok({"v": 1}), ok({"v": 2}))
        c, clock = make(t)
        c.item(1)
        clock.t += F.TTL_ITEM + 10
        self.assertEqual(c.item(1)["data"], {"v": 2})
        self.assertEqual(len(t.calls), 2)


class Failures(unittest.TestCase):
    def test_404_is_none_and_ignores_stale(self):
        t = FakeTransport(ok({"v": 1}), (404, {}, b"{}"))
        c, clock = make(t)
        c.item(1)
        clock.t += F.TTL_ITEM + 10
        self.assertIsNone(c.item(1))

    def test_network_error_falls_back_to_stale_cache(self):
        t = FakeTransport(ok({"v": 1}), OSError("réseau coupé"))
        c, clock = make(t)
        c.item(1)
        clock.t += F.TTL_ITEM + 10
        out = c.item(1)
        self.assertEqual(out["data"], {"v": 1})
        self.assertTrue(out["_cache"]["stale"])
        self.assertEqual(c.usage_today()["errors"], 1)

    def test_network_error_without_cache(self):
        c, _ = make(FakeTransport(OSError("x")))
        self.assertIsNone(c.item(1))

    def test_429_blocks_following_calls_until_retry_after(self):
        t = FakeTransport((429, {"Retry-After": "120"}, b"{}"), ok({"v": 1}))
        c, clock = make(t)
        self.assertIsNone(c.item(1))
        self.assertIsNone(c.item(2))           # bloqué : pas d'appel
        self.assertEqual(len(t.calls), 1)
        clock.t += 130
        self.assertEqual(c.item(2)["data"], {"v": 1})
        self.assertEqual(len(t.calls), 2)

    def test_402_blocks_for_an_hour(self):
        t = FakeTransport((402, {}, b'{"code":"subscription_required"}'), ok({"v": 1}))
        c, clock = make(t)
        self.assertIsNone(c.item(1))
        clock.t += 600
        self.assertIsNone(c.item(2))
        self.assertEqual(len(t.calls), 1)

    def test_bad_json_or_missing_data(self):
        for body in (b"pas du json", b'{"foo": 1}', b"[1,2]"):
            c, _ = make(FakeTransport((200, {}, body)))
            self.assertIsNone(c.item(1), body)


class Limits(unittest.TestCase):
    def test_daily_safety_limit(self):
        t = FakeTransport(ok({"v": 1}))
        c, clock = make(t, daily_limit=3, minute_limit=100)
        for i in range(1, 6):
            c.item(i)
        self.assertEqual(len(t.calls), 3)
        self.assertEqual(c.usage_today()["remaining"], 0)
        clock.t += 86400  # le lendemain (UTC), le compteur repart
        c.item(10)
        self.assertEqual(len(t.calls), 4)

    def test_minute_limit(self):
        t = FakeTransport(ok({"v": 1}))
        c, clock = make(t, minute_limit=2)
        for i in range(1, 5):
            c.item(i)
        self.assertEqual(len(t.calls), 2)
        clock.t += 61
        c.item(9)
        self.assertEqual(len(t.calls), 3)


class Build(unittest.TestCase):
    def test_new_build_purges_game_data_cache(self):
        t = FakeTransport(ok({"v": 1}, build="70790"), ok({"item": 1}, build="70790"),
                          ok({"v": 2}, build="70938"), ok({"item": 2}, build="70938"))
        c, clock = make(t)
        c.meta()
        c.item(5)
        self.assertEqual(c.status()["build"], "70790")
        self.assertEqual(c.status()["cache_entries"], 2)
        clock.t += F.TTL_META + 5
        c.meta()
        self.assertEqual(c.status()["build"], "70938")
        self.assertEqual(c.item(5)["data"], {"item": 2})  # cache purgé puis ré-interrogé

    def test_status_exposes_credit(self):
        c, _ = make(FakeTransport(ok({})))
        s = c.status()
        self.assertTrue(s["enabled"])
        self.assertIn("Data from ForeverDB.net", s["credit_html"])
        self.assertIn("https://foreverdb.net", s["credit_html"])


if __name__ == "__main__":
    unittest.main()
