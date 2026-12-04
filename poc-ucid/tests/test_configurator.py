import unittest

from helpers import CATALOG

from app.catalog import Catalog
from app.configurator import build, plan_memory


def parts(config):
    return {line.part: line.qty for line in config.lines}


class CatalogTest(unittest.TestCase):
    def test_find_by_name_alias_and_text(self):
        self.assertEqual(CATALOG.find("ProLiant DL385 Gen11")["id"], "dl385-gen11")
        self.assertEqual(CATALOG.find("dl380")["id"], "dl380-gen11")
        self.assertEqual(CATALOG.find("I need a DL-380 Gen11 please")["id"], "dl380-gen11")
        self.assertEqual(CATALOG.find("Alletra 4120")["id"], "alletra-4120")
        self.assertIsNone(CATALOG.find("Synergy 480"))
        self.assertIsNone(CATALOG.find(""))


class MemoryPlanTest(unittest.TestCase):
    dimms = [{"gb": 16}, {"gb": 32}, {"gb": 64}]

    def test_exact_total_with_fewest_dimms(self):
        dimm, count = plan_memory(128, 2, self.dimms, 12)
        self.assertEqual(dimm["gb"] * count, 128)
        self.assertEqual(count % 2, 0)
        self.assertEqual(count, 2)

    def test_rounds_up_to_equal_dimms_per_processor(self):
        dimm, count = plan_memory(48, 2, self.dimms, 12)
        self.assertEqual(count % 2, 0)
        self.assertGreaterEqual(dimm["gb"] * count, 48)
        self.assertEqual(dimm["gb"] * count, 64)

    def test_too_much_memory(self):
        self.assertIsNone(plan_memory(64 * 12 * 2 + 1, 2, self.dimms, 12))


class BuildTest(unittest.TestCase):
    def test_missing_fields_are_listed_in_order(self):
        config = build({}, CATALOG)
        self.assertEqual(config.missing, ["model", "processors", "memory_gb"])
        self.assertIn("Which model", config.question())
        config = build({"model": "dl385"}, CATALOG)
        self.assertEqual(config.missing, ["processors", "memory_gb"])
        self.assertIn("1-2", config.question())

    def test_unknown_model_is_an_issue(self):
        config = build({"model": "Synergy 480", "processors": 2, "memory_gb": 64}, CATALOG)
        self.assertFalse(config.ready)
        self.assertIn("not in the product list", config.issues[0])

    def test_full_configuration_with_rules(self):
        config = build({
            "model": "dl385", "processors": 2, "processor": "9354", "memory_gb": 100,
            "drive_type": "ssd", "drive_count": 4, "drive_tb": 1.92, "service_level": "lite", "service_years": 4,
        }, CATALOG)
        self.assertTrue(config.ready, config.issues)
        p = parts(config)
        self.assertEqual(p["S-DL385G11-CTO"], 1)
        self.assertEqual(p["S-CPU-9354"], 2)
        self.assertEqual(p["S-FAN-HP"], 1)            # required by a 280W processor
        self.assertEqual(p["S-SSD-1T9"], 4)
        self.assertEqual(p["S-CTRL-MR408"], 1)        # required with drives
        self.assertEqual(p["S-PSU-1000"], 2)          # always required
        self.assertEqual(p["S-SVC-LITE-5Y"], 1)       # 4 years -> nearest allowed (5)
        self.assertEqual(config.spec["memory_gb"], 128)
        self.assertEqual(config.spec["service_level"], "Lite")
        notes = " ".join(config.notes)
        self.assertIn("100 GB to 128 GB", notes)
        self.assertIn("fan kit", notes)
        self.assertIn("4 was changed to 5", notes)

    def test_processor_count_is_kept_in_range(self):
        config = build({"model": "dl380", "processors": 4, "memory_gb": 64}, CATALOG)
        self.assertEqual(config.spec["processors"], 2)
        self.assertIn("4 was changed to 2", " ".join(config.notes))

    def test_memory_over_maximum_blocks_saving(self):
        config = build({"model": "dl385", "processors": 1, "memory_gb": 4096}, CATALOG)
        self.assertFalse(config.ready)
        self.assertIn("maximum 768 GB", config.issues[0])

    def test_drive_type_not_offered_blocks_saving(self):
        catalog = Catalog({"models": [dict(CATALOG.get("dl380-gen11"), drives={"bays": 8, "options": [
            {"part": "X-SSD", "description": "SSD", "type": "SSD", "tb": 1}]})]})
        config = build({"model": "dl380", "processors": 1, "memory_gb": 32, "drive_type": "HDD", "drive_count": 2}, catalog)
        self.assertFalse(config.ready)
        self.assertIn("does not offer HDD", config.issues[0])

    def test_drive_count_limited_by_bays_and_limits(self):
        config = build({"model": "dl385", "processors": 1, "memory_gb": 32, "drive_type": "SSD", "drive_count": 20}, CATALOG)
        self.assertEqual(parts(config)["S-SSD-960"], 8)
        config = build({"model": "alletra 4120", "processors": 1, "memory_gb": 64, "drive_type": "SSD", "drive_count": 16}, CATALOG)
        self.assertEqual(parts(config)["S-SSDA-3T8"], 12)
        self.assertEqual(config.spec["drive_count"], 12)

    def test_unknown_service_level_blocks_saving(self):
        config = build({"model": "dl380", "processors": 1, "memory_gb": 32, "service_level": "Critical"}, CATALOG)
        self.assertFalse(config.ready)
        self.assertIn("Available: Lite, Essential", config.issues[0])

    def test_conflicting_parts_block_saving(self):
        model = dict(CATALOG.get("dl385-gen11"), conflicts=[{"parts": ["S-CPU-9554", "S-HDD-2T4"], "message": "No HDD with the 64-core processor"}])
        catalog = Catalog({"models": [model]})
        config = build({"model": "dl385", "processors": 1, "processor": "9554", "memory_gb": 64,
                        "drive_type": "HDD", "drive_tb": 2.4, "drive_count": 2}, catalog)
        self.assertEqual(config.issues, ["No HDD with the 64-core processor"])

    def test_defaults_are_reported(self):
        config = build({"model": "dl385", "processors": 1, "memory_gb": 64, "drive_count": 2}, CATALOG)
        self.assertTrue(config.ready)
        notes = " ".join(config.notes)
        self.assertIn("Processor not given", notes)
        self.assertIn("Drive size not given", notes)
        self.assertIn("Support service not given", notes)
        self.assertEqual(config.spec["quantity"], 1)


if __name__ == "__main__":
    unittest.main()
