import unittest

from helpers import CATALOG

from app.parser import parse


class ParserTest(unittest.TestCase):
    def check(self, text, expected, **kwargs):
        found = parse(text, CATALOG, **kwargs)
        for key, value in expected.items():
            self.assertEqual(found.get(key), value, f"{key} in {text!r}: {found}")
        return found

    def test_full_request(self):
        self.check("DL385 Gen11 with 2 processors, 64 GB memory, 4 SSDs, 5 years Lite service", {
            "model": "ProLiant DL385 Gen11", "processors": 2, "memory_gb": 64, "drive_count": 4,
            "drive_type": "SSD", "service_level": "Lite", "service_years": 5, "intent": "configure",
        })

    def test_processor_names_sizes_and_quantity(self):
        self.check("dl380 2 x 6430 128gb 6 drives of 2.4 TB HDD essential 3 yr qty 3", {
            "model": "ProLiant DL380 Gen11", "processors": 2, "processor": "6430", "memory_gb": 128,
            "drive_count": 6, "drive_tb": 2.4, "drive_type": "HDD", "service_level": "Essential",
            "service_years": 3, "quantity": 3,
        })

    def test_drive_forms(self):
        self.check("alletra 4120, 2.4tb hdd x 4, 256 GB", {"drive_count": 4, "drive_tb": 2.4, "drive_type": "HDD", "memory_gb": 256})
        self.check("1 TB ram dual cpu 1.92 TB SSD", {"memory_gb": 1024, "processors": 2, "drive_tb": 1.92, "drive_type": "SSD", "drive_count": None})
        self.check("DL385 Gen11 SSD x 4", {"drive_count": 4, "drive_type": "SSD"})
        self.check("DL385 Gen11 SSD", {"drive_count": None, "drive_type": "SSD"})
        self.check("4 x 960GB SSD", {"drive_count": 4, "drive_tb": 0.96})

    def test_processor_of_the_chosen_model(self):
        self.check("use the 9354 please", {"processor": "9354"}, current_model="ProLiant DL385 Gen11")
        self.check("use the 9354 please", {"processor": None})

    def test_intents(self):
        self.check("yes", {"intent": "confirm"})
        self.check("Yes, save it", {"intent": "confirm"})
        self.check("ok go ahead", {"intent": "confirm"})
        self.check("yes but 256 GB", {"intent": "configure", "memory_gb": 256})
        self.check("start over", {"intent": "reset"})
        self.check("help", {"intent": "help"})
        self.check("open 1234567890-01", {"intent": "open", "ucid": "1234567890-01"})
        self.check("UC-2026-000004", {"intent": "open", "ucid": "UC-2026-000004"})
        self.check("change memory to 512 GB", {"intent": "configure", "memory_gb": 512})

    def test_bare_answer_to_the_last_question(self):
        self.check("2", {"processors": 2}, awaiting="processors")
        self.check("two", {"processors": 2}, awaiting="processors")
        self.check("128", {"memory_gb": 128}, awaiting="memory_gb")
        self.check("1 TB", {"memory_gb": 1024}, awaiting="memory_gb")
        self.check("2", {"processors": None})


if __name__ == "__main__":
    unittest.main()
