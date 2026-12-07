import io
import json
import threading
import unittest
import urllib.error
import urllib.request

from openpyxl import Workbook, load_workbook

from helpers import CATALOG, settings, temp_store

from app import excel_io
from app.server import create_server


def workbook_bytes(rows, header=None):
    wb = Workbook()
    ws = wb.active
    ws.title = "Configurations"
    ws.append(header or [h for h, _ in excel_io.COLUMNS])
    for row in rows:
        ws.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


class ExcelTest(unittest.TestCase):
    def test_templates_import_as_is(self):
        store = temp_store()
        rows = excel_io.read_rows(excel_io.template(CATALOG))       # the automation's layout, one row per model
        self.assertEqual(len(rows), len(CATALOG.models))
        results = excel_io.import_rows(rows, CATALOG, store)
        self.assertEqual({r["status"] for r in results}, {"Created"})
        self.assertTrue(all(r["ucid"] for r in results))
        self.assertEqual(store.get(results[0]["ucid"])["job_id"], "JOB-001")
        rows = excel_io.read_rows(excel_io.simple_template(CATALOG))
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["status"] for r in excel_io.import_rows(rows, CATALOG, store)}, {"Created"})

    def test_failures_new_versions_and_header_aliases(self):
        store = temp_store()
        header = ["Job ID", "Model Number", "CPUs", "Memory (GB)", "Qty", "UCID"]
        first = excel_io.import_rows(excel_io.read_rows(workbook_bytes([["J1", "dl385", 2, 64, 3, None]], header)), CATALOG, store)
        ucid = first[0]["ucid"]
        rows = excel_io.read_rows(workbook_bytes([
            ["J2", "Synergy 480", 2, 64, 1, None],
            ["J3", "dl380", None, None, 1, None],
            ["J4", None, None, 256, None, ucid],
            [None, None, None, None, None, None],
        ], header))
        self.assertEqual(len(rows), 3)
        results = excel_io.import_rows(rows, CATALOG, store)
        self.assertEqual(results[0]["status"], "Unsupported")
        self.assertIn("not in the product list", results[0]["problems"][0])
        self.assertEqual(results[1]["status"], "Failed")
        self.assertIn("Missing: processors", results[1]["problems"])
        self.assertEqual(results[2]["status"], "New version")
        self.assertEqual(results[2]["ucid"], ucid[:-3] + "-02")
        self.assertEqual(store.get(results[2]["ucid"])["config"]["spec"]["memory_gb"], 256)
        self.assertEqual(store.get(results[2]["ucid"])["config"]["spec"]["quantity"], 3)

        wb = load_workbook(io.BytesIO(excel_io.results_workbook(results)))
        self.assertEqual(wb.sheetnames, ["Results", "Summary", "BOM Details", "BOM UCIDs", "BOM"])
        header = [c.value for c in wb["Results"][1]]
        self.assertEqual(header[:len(excel_io.RESULT_HEADERS)], excel_io.RESULT_HEADERS)   # the automation's columns
        self.assertEqual(wb["Results"]["C2"].value, "Unsupported")
        self.assertEqual(wb["Results"]["C3"].value, "Failed")
        self.assertEqual(wb["Results"]["C4"].value, "Success")
        self.assertEqual(wb["Results"]["D4"].value, results[2]["ucid"])
        bom = list(wb["BOM"].iter_rows(min_row=2, values_only=True))
        self.assertTrue(bom and all(r[1] == results[2]["ucid"] for r in bom))
        base_line = next(r for r in bom if r[2] == "S-DL385G11-CTO")
        self.assertEqual(base_line[5:8], (1, 3, 3))

    def test_bad_files(self):
        with self.assertRaises(ValueError):
            excel_io.read_rows(b"not an excel file")
        with self.assertRaises(ValueError):
            excel_io.read_rows(workbook_bytes([["x"]], ["Something"]))


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.app = create_server(settings(POC_PORT="0"))
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def request(self, path, data=None, content_type="application/json"):
        body = json.dumps(data).encode() if isinstance(data, dict) else data
        req = urllib.request.Request(self.base + path, data=body, headers={"Content-Type": content_type} if body else {})
        with urllib.request.urlopen(req, timeout=10) as res:
            return res.status, res.headers.get("Content-Type"), res.read()

    def test_page_status_and_static_guard(self):
        status, kind, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", kind)
        self.assertIn(b"UCID Configurator", body)
        info = json.loads(self.request("/api/status")[2])
        self.assertFalse(info["ai"]["enabled"])
        self.assertEqual(len(info["models"]), 3)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/static/../app/config.py")
        self.assertEqual(caught.exception.code, 404)

    def test_chat_save_list_and_download(self):
        reply = json.loads(self.request("/api/chat", {"message": "dl385 2 cpu 128 GB 2 SSD"})[2])
        self.assertTrue(reply["confirming"])
        saved = json.loads(self.request("/api/chat", {"session_id": reply["session_id"], "message": "yes"})[2])
        ucid = saved["ucid"]
        listed = json.loads(self.request("/api/ucids?q=" + ucid)[2])["ucids"]
        self.assertEqual([u["ucid"] for u in listed], [ucid])
        detail = json.loads(self.request(f"/api/ucids/{ucid}")[2])
        self.assertEqual(detail["config"]["spec"]["memory_gb"], 128)
        status, kind, body = self.request(f"/api/ucids/{ucid}.xlsx")
        self.assertIn("spreadsheetml", kind)
        wb = load_workbook(io.BytesIO(body))
        self.assertEqual(wb["Summary"]["B2"].value, ucid)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/ucids/0000000000-01")
        self.assertEqual(caught.exception.code, 404)

    def test_template_and_import(self):
        status, kind, template = self.request("/api/template.xlsx")
        self.assertIn("spreadsheetml", kind)
        result = json.loads(self.request("/api/import", template, "application/octet-stream")[2])
        self.assertEqual((result["created"], result["failed"]), (3, 0))
        status, kind, body = self.request(result["download"])
        self.assertEqual(load_workbook(io.BytesIO(body)).sheetnames[0], "Results")
        status, kind, simple = self.request("/api/template-simple.xlsx")
        self.assertIn("spreadsheetml", kind)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/import", b"junk", "application/octet-stream")
        self.assertEqual(caught.exception.code, 400)

    def test_empty_chat_message_is_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/chat", {"message": " "})
        self.assertEqual(caught.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
