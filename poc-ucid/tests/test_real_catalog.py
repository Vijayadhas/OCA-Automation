"""The catalog built from captured OCA pages, the Start/End BOM pair, and the automation's Excel layout."""
import io
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

from helpers import REAL, ROOT, temp_store

from app import bom, excel_io
from app.chat import ChatService
from app.configurator import build
from app.parser import parse


def parts(config):
    return {line.part: line.qty for line in config.lines}


class RealCatalogTest(unittest.TestCase):
    def test_every_model_is_complete(self):
        self.assertGreaterEqual(len(REAL.models), 5)
        for model in REAL.models:
            with self.subTest(model=model["part"]):
                self.assertRegex(model["part"], r"^[A-Z0-9]{5,7}(-[A-Z0-9]{3})?$")
                self.assertFalse(model["part"].startswith("S-"))
                self.assertTrue(model["processors"]["options"])
                self.assertEqual(sum(1 for o in model["processors"]["options"] if o.get("default")), 1)
                self.assertTrue(model["memory"]["dimms"])
                self.assertTrue(model["required"])
                self.assertEqual([s["level"] for s in model["services"]], ["Lite", "Entry", "Standard"])
                self.assertIs(REAL.find(model["part"]), model)        # found by its OCA model number
                config = build({"model": model["part"]}, REAL, use_defaults=True)
                self.assertTrue(config.ready, config.issues)

    def test_variants_and_family_names(self):
        self.assertEqual(REAL.find("DL320 4LFF")["part"], "P75218-B21")
        self.assertEqual(REAL.find("dl320 gpu")["part"], "P75220-B21")
        self.assertEqual(REAL.find("a DL360 Gen12 please")["part"], "P72176-B21")

    def test_dl320_rules(self):
        config = build({"model": "DL320 Gen12 SFF", "processor": "6530P", "memory_gb": 100, "drive_type": "SSD",
                        "drive_interface": "SAS", "drive_count": 4, "drive_tb": 1.92, "service_level": "entry",
                        "service_years": 4}, REAL)
        self.assertTrue(config.ready, config.issues)
        p = parts(config)
        self.assertEqual(config.spec["processors"], 1)       # single-socket model: nothing to ask
        self.assertEqual(p["P74571-B21"], 1)                  # Xeon 6530P
        self.assertEqual(p["P71956-B21"], 1)                  # heat sink kit per processor
        self.assertEqual(config.spec["memory_gb"], 128)       # balanced population, not 7 x 16 GB
        self.assertEqual(p["P58335-B21"], 1)                  # cache controller with SAS drives ...
        self.assertEqual(p["P01366-B21"], 1)                  # ... needs the Smart Storage battery
        self.assertEqual(p["P67240-B21"], p["P78145-B21"])    # power cords match power supplies
        self.assertEqual(config.spec["service_level"], "Entry")
        self.assertEqual(config.spec["service_years"], 4)
        self.assertGreater(config.unit_price, 0)

    def test_nvme_drives_need_no_controller_and_bays_are_kept(self):
        config = build({"model": "DL320 4LFF", "memory_gb": 32, "drive_type": "HDD", "drive_count": 6}, REAL)
        self.assertEqual(config.spec["drive_count"], 4)
        config = build({"model": "dl360", "processors": 2, "memory_gb": 64, "drive_type": "nvme", "drive_count": 2}, REAL)
        self.assertTrue(config.ready, config.issues)
        self.assertNotIn("Required", {l.category for l in config.lines if "Controller" in l.description})
        self.assertIn("connect directly", " ".join(config.notes))

    def test_parts_by_number(self):
        config = build({"model": "DL320 4LFF", "memory_gb": 32, "components": [
            {"part": "p26259-b21", "qty": 9}, {"part": "P69728-F21", "qty": 2}, {"part": "NOT-A-PART"}]}, REAL)
        p = parts(config)
        self.assertEqual(p["P26259-B21"], 2)                  # OCA allows at most 2 in its choice
        self.assertEqual(p["P69728-F21"], 1)                  # DIMM part chosen; 32 GB -> one 64 GB DIMM
        self.assertIn("at most 2", " ".join(config.notes))
        self.assertEqual(config.issues, ["Part NOT-A-PART is not offered on ProLiant Compute DL320 Gen12 4LFF."])


class StartEndBomTest(unittest.TestCase):
    def test_tiers_follow_the_captured_oca_example(self):
        # OCA: DL320 Gen12, 32 GB, 1 server, 24 cores -> Start 27 / 1 / 24, End 81 / 3 / 72.
        config = build({"model": "P71437-B21", "memory_gb": 32}, REAL)
        values = bom.tiers(config.as_dict(), REAL)
        self.assertEqual(values["Start"]["Billing Tier"], "DL320 Gen12 #1 (32.0GB Memory)")
        self.assertEqual([values["Start"][k] for k in ("Allocated Memory", "Server", "Used CPU Core")], [27, 1, 24])
        self.assertEqual([values["End"][k] for k in ("Allocated Memory", "Server", "Used CPU Core")], [81, 3, 72])

    def test_pair_is_numbered_and_versioned_together(self):
        store = temp_store()
        config = build({"model": "P71437-B21", "memory_gb": 32}, REAL)
        first = bom.save(store, REAL, config, source="chat")
        start_base = first["ucid"][:-3]
        self.assertEqual(first["end_ucid"], f"{int(start_base) + 1}-01")     # the next number, as in OCA
        saved = store.get(first["ucid"])
        self.assertEqual(saved["config"]["bom"]["end_ucid"], first["end_ucid"])
        end = store.get(first["end_ucid"])
        self.assertEqual(end["config"]["bom"]["start_ucid"], first["ucid"])
        self.assertEqual(end["config"]["spec"]["quantity"], 3)
        second = bom.save(store, REAL, build({"model": "P71437-B21", "memory_gb": 64}, REAL), source="chat", base=start_base)
        self.assertEqual(second["ucid"], f"{start_base}-02")
        self.assertEqual(second["end_ucid"], first["end_ucid"][:-3] + "-02")

    def test_chat_reports_the_pair_and_opens_start_from_end(self):
        chat = ChatService(REAL, temp_store(), None)
        reply = chat.handle(None, "DL320 SFF 32 GB")
        saved = chat.handle(reply["session_id"], "yes")
        self.assertIn("End BOM UCID", saved["reply"])
        self.assertTrue(saved["end_ucid"])
        opened = chat.handle(None, f"open {saved['end_ucid']}")
        self.assertIn(f"End BOM of {saved['ucid']}", opened["reply"])
        self.assertEqual(opened["editing"], saved["ucid"])
        reply = chat.handle(None, "DL320 SFF 32 GB no end bom")
        self.assertIsNone(chat.handle(reply["session_id"], "yes")["end_ucid"])

    def test_switching_model_does_not_carry_an_interface_picked_by_the_rules(self):
        chat = ChatService(REAL, temp_store(), None)
        sid = chat.handle(None, "DL320 4LFF 64gb 6 hdd 8tb")["session_id"]     # the rules pick a SATA HDD
        chat.handle(sid, "DL580")
        reply = chat.handle(sid, "2")
        self.assertTrue(reply["config"]["ready"], reply["reply"])              # DL580 offers SAS HDDs only

    def test_chat_adds_and_removes_parts(self):
        chat = ChatService(REAL, temp_store(), None)
        sid = chat.handle(None, "DL320 SFF 32 GB, add 2 x P26259-B21")["session_id"]
        reply = chat.handle(sid, "remove P26259-B21")
        self.assertNotIn("P26259-B21", {l["part"] for l in reply["config"]["lines"]})


class AutomationExcelTest(unittest.TestCase):
    def test_automation_input_workbook_imports(self):
        store = temp_store()
        rows = excel_io.read_rows((ROOT.parent / "input" / "OCA-Input-Template.xlsx").read_bytes())
        results = excel_io.import_rows(rows, REAL, store)
        by_job = {r["job_id"]: r for r in results}
        self.assertEqual(by_job["JOB-001"]["status"], "Created")              # P72176-B21, DL360 Gen12
        self.assertTrue(by_job["JOB-001"]["end_ucid"])
        self.assertEqual(by_job["JOB-011"]["status"], "Unsupported")          # S3V83A: no captured menu
        wb = load_workbook(io.BytesIO(excel_io.results_workbook(results)))
        ucids = {r[0]: r for r in wb["BOM UCIDs"].iter_rows(min_row=2, values_only=True)}
        self.assertEqual(ucids["JOB-001"][2:6], (by_job["JOB-001"]["ucid"], by_job["JOB-001"]["end_ucid"], "Yes", "Success"))
        details = [r for r in wb["BOM Details"].iter_rows(min_row=2, values_only=True) if r[0] == "JOB-001"]
        self.assertEqual([r[2] for r in details], ["Start", "End"])

    def test_components_sheet_and_disabled_rows(self):
        wb = Workbook()
        models = wb.active
        models.title = "Models"
        models.append(excel_io.MODEL_COLUMNS)
        models.append(["J1", "P75218-B21", "Server", "", "", "", "Entry", "", "", "", "No", "Yes", ""])
        models.append(["J2", "P75218-B21", "Server", "", "", "", "Random", "", "", "", "Yes", "No", ""])
        components = wb.create_sheet("Components")
        components.append(excel_io.COMPONENT_COLUMNS)
        components.append(["J1", "Memory", "P69728-F21", 2, "quantity", None, 20])
        components.append(["J1", "Processor", "P74571-B21", 1, "quantity", None, 10])
        components.append(["J1", "Power Supplies", None, None, "random", None, 30])
        buffer = io.BytesIO()
        wb.save(buffer)
        results = excel_io.import_rows(excel_io.read_rows(buffer.getvalue()), REAL, temp_store())
        self.assertEqual([r["status"] for r in results], ["Created", "Skipped"])
        first = results[0]
        self.assertIsNone(first["end_ucid"])                                  # Generate End BOM = No
        self.assertEqual(first["service_level"], "Entry")
        lines = {l["part"]: l["qty"] for l in first["lines"]}
        self.assertEqual(lines["P74571-B21"], 1)
        self.assertEqual(lines["P69728-F21"], 2)
        self.assertIn("Section Power Supplies: left to OCA's usual selection.", first["notes"])


class ParserPartsTest(unittest.TestCase):
    def test_part_numbers_interface_and_end_bom(self):
        found = parse("DL320 4LFF, 2 x P26259-B21 and P78145-B21 x 2, 4 nvme ssd, no end bom", REAL)
        self.assertEqual(found["components"], [{"part": "P26259-B21", "qty": 2}, {"part": "P78145-B21", "qty": 2}])
        self.assertEqual(found["drive_interface"], "NVMe")
        self.assertIs(found["end_bom"], False)
        found = parse("remove P26259-B21", REAL, current_model="DL320 4LFF")
        self.assertEqual(found["components"], [{"part": "P26259-B21", "qty": 0}])
        self.assertEqual(parse("6 hdd 8tb 64 gb", REAL, current_model="DL320 4LFF")["drive_tb"], 8.0)


class BuildCatalogTest(unittest.TestCase):
    def test_builds_a_model_from_a_menu_page(self):
        import sys
        import tempfile
        sys.path.insert(0, str(ROOT / "tools"))
        import build_catalog

        def row(choice, pid, desc, qty=0, price="100.00"):
            return (f'<tr class="item_tr" data-elementid="{choice}"><td class="item_prod"><span class="_pid">{pid}</span></td>'
                    f'<td class="item_desc">{desc}</td><td class="item_qty"><div class="item_qty_div">{qty}</div></td>'
                    f'<td class="item_price">{price}</td></tr>')

        def choice(title, limit, rows):
            return f'<tr class="choice_header"><td><span class="choice_title" id="c">{title}</span> (max {limit})</td></tr>' + "".join(rows)

        def section(title):
            return f'<tr class="section_header"><td><div class="section_header_div"> {title}<div class="section_counter"></div></div></td></tr>'

        page = "<html><body><div>HPE ProLiant Compute XL999 Gen12 Configure-to-order Server [P99999-B21]</div><table>" + "".join([
            section("Processor"),
            choice("Processor", 2, [row("p", "P00001-B21", "Intel Xeon 6520P 2.4GHz 24-core 210W Processor for HPE", 1, "4,040.00"),
                                    row("p", "P00002-B21", "Intel Xeon 6530P 2.3GHz 32-core 225W Processor for HPE")]),
            choice("Heatsink Kit", 2, [row("h", "P00003-B21", "HPE XL999 Heat Sink Kit", 1)]),
            section("Memory"),
            choice("Memory", 32, [row("m", "P00004-F21", "HPE 32GB (1x32GB) Dual Rank x8 DDR5-6400 Kit", 2),
                                  row("m", "P00005-F21", "HPE 64GB (1x64GB) Dual Rank x4 DDR5-6400 Kit")]),
            section("Storage Devices"),
            choice("Hot Plug SFF", 8, [row("d", "P00006-B21", "HPE 1.92TB SATA 6G Mixed Use SFF BC SSD")]),
            section("Power and Cooling"),
            choice("Power Supplies", 2, [row("ps", "P00007-B21", "HPE 1000W Power Supply Kit", 2)]),
            choice("Power Cords", 2, [row("pc", "P00008-B21", "HPE C13 - C14 Power Cord", 2)]),
            section("Networking"),
            choice("Ethernet PCIe", 2, [row("n", "P00009-B21", "HPE 10Gb 2-port Adapter")]),
        ]) + "</table></body></html>"
        folder = Path(tempfile.mkdtemp())
        (folder / "01-Menu.html").write_text(page, encoding="utf-8")
        catalog = build_catalog.build([folder])
        model = catalog["models"][0]
        self.assertEqual((model["part"], model["name"], model["tier_name"]), ("P99999-B21", "ProLiant Compute XL999 Gen12", "XL999 Gen12"))
        self.assertEqual(model["processors"]["max"], 2)
        default = [o for o in model["processors"]["options"] if o.get("default")]
        self.assertEqual([o["part"] for o in default], ["P00001-B21"])          # what OCA had selected
        self.assertEqual((default[0]["price"], default[0]["cores"], default[0]["watts"]), (4040.0, 24, 210))
        self.assertEqual(default[0]["requires"][0]["part"], "P00003-B21")
        self.assertEqual(model["memory"]["slots_per_cpu"], 16)
        self.assertEqual([d["gb"] for d in model["memory"]["dimms"]], [32, 64])
        self.assertEqual(model["drives"]["options"][0]["interface"], "SATA")
        self.assertEqual([(r["part"], r["qty"]) for r in model["required"]], [("P00007-B21", 2), ("P00008-B21", 2)])
        self.assertEqual([o[0] for o in model["options"]], ["P00009-B21"])
        self.assertIn('"P00009-B21"', build_catalog.dumps(catalog))


if __name__ == "__main__":
    unittest.main()
