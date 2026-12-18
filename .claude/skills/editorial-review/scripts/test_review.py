"""Offline test with the adjacent mwapi-claude streaming client."""
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import review

sys.path.insert(0, str(review.mwapi_scripts()))
import mwapi_stream as stream


class TestJob(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.url = "https://docs.google.com/document/d/"
        self.docs = {"source": self.url + "one/edit", "copy": self.url + "two/edit"}
        review.save(self.d / "docs.json", json.dumps(self.docs))
        for field in review.FIELDS:
            review.save(self.d / (field + ".txt"), "Full " + field)
        self.cash = Decimal("100")

    def read_api_key(self):
        return None

    def read_quota(self, key, *args):
        return "quota", self.cash

    report_quota = read_quota

    def receive(self, api, key, payload, part, timeout):
        self.cash -= 10
        question = payload["messages"][0]["content"]
        for field in review.FIELDS:
            self.assertIn("Full " + field, question)
        if self.cash == 90:
            review.save(part, "First")
            return "length"
        review.save(part, "First part" if self.cash == 80 else "Done")
        return "stop"

    def test_round(self):
        def call(numbers, budget):
            review.run(self.d, numbers, "test", Decimal(budget), self, stream)
        with patch.object(stream, "receive", self.receive):
            with self.assertRaisesRegex(RuntimeError, "Budget"):
                call([1, 2], 10)
            with self.assertRaisesRegex(ValueError, "Budget"):
                call([1, 2], 20)
            self.assertEqual(review.read(self.d / "answer1.txt"), "First part")
            call([1, 2], 50)
            call([1, 2], 50)
            review.save(self.d / "assembled.txt", "Draft")
            call([3], 50)
            self.assertEqual(self.cash, 60)
            self.assertEqual(json.loads(review.read(self.d / "ledger.json"))["spent"], "40")
            review.save(self.d / "policy.txt", "Changed")
            with self.assertRaises(ValueError):
                call([1, 2], 5)

    def test_limits(self):
        with self.assertRaises(ValueError):
            review.run(self.d, [1], "test", Decimal("51"), self, stream)
        with patch.object(stream, "receive", self.receive):
            with self.assertRaisesRegex(ValueError, "Budget"):
                review.run(self.d, [1], "test", Decimal("1"), self, stream)
            self.assertEqual(self.cash, 100)
            review.run(self.d, [1], "test", Decimal("50"), self, stream)
            self.assertEqual(self.cash, 80)
        record = {"scope": "quota", "start": "100", "last": "100"}
        payload = {"messages": [{"content": "я" * 100000}], "max_tokens": 32768}
        for cash in (60, 61):
            with self.assertRaisesRegex(ValueError, "Budget"):
                review.check_request(payload, ("quota", Decimal(cash)), record, Decimal("50"))
        review.check_request(payload, ("quota", Decimal(100)), record, Decimal("50"))

    def test_extract(self):
        for name, key in [("source", "one"), ("copy", "two"), ("saved", "two")]:
            elements = [{"textRun": {"content": "Body"}},
                        {"startIndex": 5, "inlineObjectElement": {"inlineObjectId": "image"}},
                        {"textRun": {"content": "Optional", "suggestedInsertionIds": ["x"]}}]
            body = {"content": [{"paragraph": {"elements": elements}}]}
            doc = {"documentId": key, "tabs": [{"documentTab": {"body": body}}]}
            review.save(self.d / (name + ".json"), json.dumps(doc))
        review.save(self.d / "threads.json", '[{"id":"c","replies":[{"content":"reply"}]}]')
        review.save(self.d / "house.json", json.dumps(
            {"rules": [{"pattern": "body", "message": "House rule"}]}))
        review.extract(self.d, self.d / "house.json", 3)
        self.assertIn("Optional", review.read(self.d / "notes.txt"))
        self.assertIn("inlineObjectElement", review.read(self.d / "notes.txt"))
        self.assertIn("автор не указан: reply", review.read(self.d / "comments.txt"))
        found = review.read(self.d / "lint.txt")
        self.assertIn("House rule", found)
        self.assertIn("превышен на 1", found)
        doc = json.loads(review.read(self.d / "saved.json"))
        rows = list(review.lint.from_doc(doc, accepted=True))
        self.assertEqual(rows[0][1], "BodyOptional")
        review.check_style(self.d, "saved.json", "lint-final.txt")
        self.assertIn("House rule", review.read(self.d / "lint-final.txt"))
        review.export(self.d, "saved.json", "copy", "saved.txt")
        review.save(self.d / "final.txt", "Body")
        review.verify(self.d, self.docs["copy"])
        with self.assertRaises(ValueError):
            review.verify(self.d, self.docs["source"])
        review.save(self.d / "saved.txt", "Other")
        with self.assertRaises(ValueError):
            review.verify(self.d, self.docs["copy"])

    def test_lint(self):
        text = "\n".join([
            "# Title", "Lead with [source](https://example.org/a) and 12% growth.",
            "## Short chapter", "Глава из одного абзаца, где по данным компании стойка стоит 300 000 рублей: сервер, серверы и сервера.",
            "## Next", "One.", "Two.", "Three with NF Group."])
        rules = [{"pattern": r"\d{1,3} \d{3}", "message": "Thousands"},
                 {"pattern": "example", "message": "Bad host", "links": True}]
        found = review.lint.report(list(review.lint.from_text(text)), rules)
        for part in ("Thousands", "Bad host", "Short chapter", "абзацев: 1", "сервер ×3",
                     "без ссылки", "NF Group"):
            self.assertIn(part, found)
        self.assertNotIn("В главе «Next»", found)
        exported = "1\tHEADING_1\tTitle\n9\tNORMAL_TEXT\tBody 5 метров"
        rows = list(review.lint.from_text(exported))
        self.assertEqual(rows[1], ("NORMAL_TEXT", "Body 5 метров", None, []))
        names = "Хуанг и снова Хуанг. Хуанг, Хуанг, но Хаунг и Хуангу.[ ](https://example.org/b)"
        found = review.lint.report(list(review.lint.from_text(names)))
        self.assertIn("Хаунг (1) и Хуанг (4)", found)
        self.assertNotIn("Хуангу (1)", found)
        self.assertIn("на пробеле", found)
        self.assertNotIn("## Источники", review.lint.report(rows))

    def test_compare(self):
        import compare
        before = list(review.lint.from_text("# Old title\nВ тексте было одно проверенное число: 15 человек из отдела.\n"
                                            "Вторую фразу редактор оставил в тексте без изменений."))
        after = list(review.lint.from_text("# New title\nВ тексте было одно проверенное число: 15 человек из отдела.\n"
                                           "Потом редактор дописал, что Петров насчитал 80% за 25 дней "
                                           "[тут](https://example.org/new)."))
        found = compare.report(before, after)
        for part in ("Почти дословно из проверенной версии: 1 (50%)", "Old title", "New title",
                     "] 80%", "Петров", "+ https://example.org/new"):
            self.assertIn(part, found)
        self.assertNotIn("] 15", found)

    def test_missing(self):
        review.save(self.d / "policy.txt", "")
        with self.assertRaises(ValueError):
            review.run(self.d, [1], "test", None)
        self.docs["copy"] = self.url + "one?usp=sharing"
        review.save(self.d / "docs.json", json.dumps(self.docs))
        with self.assertRaises(ValueError):
            review.check_docs(self.d)


if __name__ == "__main__":
    unittest.main()
