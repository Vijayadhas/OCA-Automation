import unittest

from helpers import temp_store

from app.store import parse_ucid


class StoreTest(unittest.TestCase):
    config = {"model": {"name": "ProLiant DL385 Gen11"}, "spec": {"model": "ProLiant DL385 Gen11"}, "lines": []}

    def test_oca_style_and_versions(self):
        store = temp_store("oca")
        first = store.save(self.config, "first", job_id="JOB-1")
        self.assertRegex(first, r"^\d{10}-01$")
        base = first[:-3]
        second = store.save(self.config, "second", base=base)
        self.assertEqual(second, base + "-02")
        self.assertEqual(store.get(base)["ucid"], second)          # base alone -> latest
        self.assertEqual(store.get(first)["summary"], "first")     # old version kept
        self.assertEqual(store.get(second)["versions"], [first, second])
        self.assertIsNone(store.get("0000000000-01"))
        with self.assertRaises(KeyError):
            store.save(self.config, "x", base="1111111111")

    def test_readable_style_counts_up(self):
        store = temp_store("readable")
        a = store.save(self.config, "a")
        b = store.save(self.config, "b")
        self.assertRegex(a, r"^UC-\d{4}-000001-01$")
        self.assertRegex(b, r"^UC-\d{4}-000002-01$")
        self.assertEqual(store.get(a.lower())["ucid"], a)

    def test_search(self):
        store = temp_store()
        u1 = store.save(self.config, "2 x EPYC, 128 GB", job_id="JOB-7")
        store.save({"model": {"name": "Alletra Storage Server 4120"}, "spec": {}, "lines": []}, "storage")
        self.assertEqual(len(store.list()), 2)
        self.assertEqual([u["ucid"] for u in store.list("JOB-7")], [u1])
        self.assertEqual(len(store.list("Alletra")), 1)
        self.assertEqual([u["ucid"] for u in store.list(u1)], [u1])

    def test_parse_ucid(self):
        self.assertEqual(parse_ucid("open 1234567890-03 please"), ("1234567890", 3))
        self.assertEqual(parse_ucid("uc-2026-000012"), ("UC-2026-000012", None))
        self.assertIsNone(parse_ucid("no ucid here 12345"))


if __name__ == "__main__":
    unittest.main()
