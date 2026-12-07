import unittest

from helpers import CATALOG, FakeAI, settings, temp_store

from app.ai import AIClient, extract_json, retry_after
from app.chat import ChatService


class OfflineChatTest(unittest.TestCase):
    def setUp(self):
        self.store = temp_store()
        self.chat = ChatService(CATALOG, self.store, None)
        self.sid = None

    def say(self, text):
        reply = self.chat.handle(self.sid, text)
        self.sid = reply["session_id"]
        return reply

    def test_asks_for_missing_details_then_saves(self):
        self.assertIn("Which model", self.say("hi")["reply"])
        self.assertIn("How many processors", self.say("DL385 Gen11")["reply"])
        self.assertIn("How much memory", self.say("2")["reply"])
        reply = self.say("128")
        self.assertTrue(reply["confirming"])
        self.assertIn("Shall I save it", reply["reply"])
        self.assertTrue(reply["config"]["ready"])
        saved = self.say("yes")
        self.assertRegex(saved["ucid"], r"^\d{10}-01$")
        self.assertIn("Saved. UCID", saved["reply"])
        self.assertEqual(saved["understood_by"], "offline")
        stored = self.store.get(saved["ucid"])
        self.assertEqual(stored["config"]["spec"]["memory_gb"], 128)

    def test_change_after_saving_creates_next_version(self):
        first = None
        self.say("dl380 2 cpu 64 GB")
        first = self.say("yes")["ucid"]
        reply = self.say("change memory to 256 GB")
        self.assertIn(f"new version of {first}", reply["reply"])
        second = self.say("yes")["ucid"]
        self.assertEqual(second, first[:-3] + "-02")
        self.assertEqual(self.store.get(second)["config"]["spec"]["memory_gb"], 256)

    def test_open_saved_ucid_in_new_session(self):
        self.say("dl385 1 cpu 32 GB")
        ucid = self.say("yes")["ucid"]
        self.sid = None
        opened = self.say(f"open {ucid}")
        self.assertIn(f"Opened {ucid}", opened["reply"])
        self.assertEqual(opened["editing"], ucid)
        self.say("4 SSD")
        self.assertEqual(self.say("yes")["ucid"], ucid[:-3] + "-02")
        self.assertIn("couldn't find", self.say("open 0000000001-01")["reply"])

    def test_issues_block_saving(self):
        reply = self.say("dl385 1 cpu 4096 GB")
        self.assertIn("can't be saved", reply["reply"])
        self.assertFalse(reply["confirming"])
        self.assertIsNone(self.say("yes")["ucid"])

    def test_reset_and_help(self):
        self.say("dl385 1 cpu")
        self.assertIn("new configuration", self.say("start over")["reply"])
        self.assertIn("Which model", self.say("hello")["reply"])
        self.assertIn("Describe what you need", self.say("help")["reply"])


class AIChatTest(unittest.TestCase):
    def test_ai_reads_the_message_and_offline_fills_gaps(self):
        fake = FakeAI([
            {"intent": "configure", "model": "ProLiant DL380 Gen11", "processors": 2, "memory_gb": 192, "drive_type": None},
            {"intent": "confirm"},
        ])
        try:
            s = settings(AI_BASE_URL=fake.url, AI_MODEL="test-model", AI_API_KEY="k123")
            chat = ChatService(CATALOG, temp_store(), AIClient(s, CATALOG))
            reply = chat.handle(None, "a dl380 with two sockets, 192 gigs and 2 SSD please")
            self.assertEqual(reply["understood_by"], "ai")
            spec = reply["config"]["spec"]
            self.assertEqual(spec["processors"], 2)
            self.assertEqual(spec["memory_gb"], 192)
            self.assertEqual(spec["drive_count"], 2)      # from the offline reading
            saved = chat.handle(reply["session_id"], "sure, go")
            self.assertRegex(saved["ucid"], r"-01$")
            request = fake.requests[0]
            self.assertEqual(request["path"], "/v1/chat/completions")
            self.assertEqual(request["auth"], "Bearer k123")
            self.assertEqual(request["body"]["model"], "test-model")
            self.assertEqual(request["body"]["response_format"], {"type": "json_object"})
            self.assertIn("ProLiant DL380 Gen11", request["body"]["messages"][0]["content"])
        finally:
            fake.close()

    def test_retries_without_json_mode_and_reads_thinking_models(self):
        fake = FakeAI([400, '<think>user wants dl385</think>```json\n{"intent":"configure","model":"ProLiant DL385 Gen11"}\n```'])
        try:
            s = settings(AI_BASE_URL=fake.url, AI_MODEL="qwen3:4b")
            client = AIClient(s, CATALOG)
            found = client.extract("dl385", {}, None)
            self.assertEqual(found["model"], "ProLiant DL385 Gen11")
            self.assertNotIn("response_format", fake.requests[1]["body"])
            self.assertIsNone(fake.requests[0]["auth"])
        finally:
            fake.close()

    def test_request_fits_free_tiers(self):
        """Found in the live Groq test: Cloudflare refuses Python's default User-Agent (403 / 1010),
        and the free tier's 8,000 tokens a minute need a short prompt, a reply cap and one retry on 429."""
        from helpers import REAL
        limit = (429, '{"error":{"message":"Rate limit reached ... Please try again in 0.2s. Need more tokens?"}}')
        fake = FakeAI([limit, {"intent": "configure", "memory_gb": 512}])
        try:
            s = settings(AI_BASE_URL=fake.url, AI_MODEL="openai/gpt-oss-20b", AI_API_KEY="k")
            found = AIClient(s, CATALOG).extract("make it half a terabyte", {}, None)
            self.assertEqual(found["memory_gb"], 512)
            self.assertEqual(len(fake.requests), 2)        # waited and tried again
            first = fake.requests[0]
            self.assertNotIn("Python-urllib", first["agent"])
            self.assertLessEqual(first["body"]["max_tokens"], 512)
            self.assertEqual(first["body"]["reasoning_effort"], "low")
        finally:
            fake.close()
        # Found in the dry run: the wait can be in milliseconds, and Groq's text (account id, plans)
        # must not reach the chat when the retry also hits the limit.
        self.assertAlmostEqual(retry_after("Please try again in 82.499999ms. Need more"), 0.0825, places=3)
        self.assertEqual(retry_after("Please try again in 13.695s."), 13.695)
        self.assertIsNone(retry_after("no hint"))
        busy = (429, '{"error":{"message":"Rate limit reached in organization org_x ... try again in 5ms. Upgrade to Dev Tier"}}')
        fake = FakeAI([busy, busy])
        try:
            s = settings(AI_BASE_URL=fake.url, AI_MODEL="m", AI_API_KEY="k")
            reply = ChatService(CATALOG, temp_store(), AIClient(s, CATALOG)).handle(None, "dl385 2 cpu 64 GB")
            self.assertEqual(len(fake.requests), 2)
            self.assertEqual(reply["understood_by"], "offline (AI error)")
            self.assertIn("per-minute limit", reply["warning"])
            self.assertNotIn("org_", reply["warning"])
            self.assertNotIn("Dev Tier", reply["warning"])
        finally:
            fake.close()
        prompt = AIClient(settings(AI_BASE_URL="http://x/v1", AI_MODEL="qwen3:4b"), REAL).system_prompt
        self.assertLess(len(prompt), 4000)                 # ~1,000 tokens with all real models
        self.assertIn("P72176-B21", prompt)

    def test_refusal_or_change_is_never_saving(self):
        """Dry run: at "Shall I save it?", Groq answered "no end BOM" (and a bare "no") with intent
        confirm, and the app saved with an End BOM; the next "yes" saved an identical -02."""
        from helpers import REAL
        dl580 = "ProLiant Compute DL580 Gen12"
        fake = FakeAI([
            {"intent": "configure", "model": dl580, "processors": 2, "memory_gb": 256},
            {"intent": "confirm", "model": dl580},                                   # "no"
            {"intent": "confirm", "model": dl580, "end_bom": False},                 # "no end BOM"
            # "yes": Groq echoed the configuration worded differently and with end_bom flipped to true
            {"intent": "confirm", "model": "DL580 Gen12", "processors": 2, "end_bom": True,
             "processor": "Intel Xeon 6724P 3.6GHz 16-core 210W"},
            {"intent": "confirm"},                                                   # "yes" again
        ])
        try:
            s = settings(AI_BASE_URL=fake.url, AI_MODEL="m", AI_API_KEY="k")
            chat = ChatService(REAL, temp_store(), AIClient(s, REAL))
            sid = chat.handle(None, "dl580 2 cpu 256 GB")["session_id"]
            no = chat.handle(sid, "no")
            self.assertIsNone(no["ucid"])
            refused = chat.handle(sid, "no end BOM")
            self.assertIsNone(refused["ucid"])
            self.assertIn("Shall I save it", refused["reply"])
            self.assertIn("no End BOM", refused["reply"])           # visible, not only in the data
            saved = chat.handle(sid, "yes")
            self.assertRegex(saved["ucid"], r"-01$")
            self.assertIsNone(saved["end_ucid"])
            again = chat.handle(sid, "yes")
            self.assertIn("already saved as " + saved["ucid"], again["reply"])
            self.assertEqual(len(chat.store.list("")), 1)
        finally:
            fake.close()
        offline = ChatService(REAL, temp_store(), None)
        sid = offline.handle(None, "dl580 2 cpu 256 GB")["session_id"]
        changed = offline.handle(sid, "yes, but no end BOM")
        self.assertIsNone(changed["ucid"])
        self.assertFalse(changed["config"]["spec"]["end_bom"])
        self.assertIsNone(offline.handle(sid, "yes")["end_ucid"])

    def test_falls_back_to_offline_when_ai_is_down(self):
        s = settings(AI_BASE_URL="http://127.0.0.1:9/v1", AI_MODEL="x", AI_TIMEOUT="2")
        self.assertTrue(s.ai_enabled)
        chat = ChatService(CATALOG, temp_store(), AIClient(s, CATALOG))
        reply = chat.handle(None, "dl385 2 cpu 64 GB")
        self.assertEqual(reply["understood_by"], "offline (AI error)")
        self.assertIn("could not be reached", reply["warning"])
        self.assertTrue(reply["config"]["ready"])

    def test_when_the_ai_is_used(self):
        self.assertFalse(settings(AI_BASE_URL="https://api.groq.com/openai/v1", AI_MODEL="m", AI_API_KEY="k", AI_MODE="off").ai_enabled)
        self.assertFalse(settings(AI_BASE_URL="https://api.groq.com/openai/v1", AI_MODEL="m").ai_enabled)   # no key yet
        self.assertTrue(settings(AI_BASE_URL="https://api.groq.com/openai/v1", AI_MODEL="m", AI_API_KEY="k").ai_enabled)
        self.assertTrue(settings(AI_BASE_URL="http://localhost:11434/v1", AI_MODEL="qwen3:4b").ai_enabled)  # local, no key
        self.assertFalse(settings(AI_BASE_URL="http://localhost:11434/v1", AI_MODEL="").ai_enabled)

    def test_extract_json(self):
        self.assertEqual(extract_json('ok {"a": "}", "b": {"c": 1}} trailing'), {"a": "}", "b": {"c": 1}})


if __name__ == "__main__":
    unittest.main()
