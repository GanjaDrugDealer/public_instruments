#!/usr/bin/env python3
"""Офлайн-тесты watch-tasks.py: python -B -X utf8 scripts/test_watch_tasks.py"""
import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "watch-tasks.py")
spec = importlib.util.spec_from_file_location("watch_tasks", SCRIPT)
wt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wt)

BOARD = """# Доска

| ID | Задача | Исполнитель | Статус |
|---|---|---|---|
| CM10 | раз | контент | принято 2026-01-10 |
| CM11 | два | контент | не принято |
| CM12 | три | контент | На  доработке |
| **CM15** | четыре | контент | выдано |
| CM16 | не принято заказчиком: описание | контент | **Принято** 2026-01-12 |
| CM18 | шесть | контент | выдано |
| `CM19` | принято решение переделать | контент | в работе |
"""


def run(args, env=None, timeout=20):
    e = dict(os.environ)
    for k in ("WATCH_MATCH", "WATCH_INTERVAL", "WATCH_COMMITS", "WATCH_BOARD"):
        e.pop(k, None)
    e.update(env or {})
    return subprocess.run([sys.executable, "-B", "-X", "utf8", SCRIPT, *args], env=e, timeout=timeout,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


class Board(unittest.TestCase):
    def test_status_is_compared_exactly(self):
        st = wt.parse_board(BOARD)
        self.assertTrue(wt.is_accepted(st["cm10"]))
        self.assertTrue(wt.is_accepted(st["cm16"]))
        for tid in ("cm11", "cm12", "cm15", "cm18", "cm19"):
            self.assertFalse(wt.is_accepted(st[tid]), tid)
        self.assertEqual(st["cm12"], "на доработке")

    def test_board_without_header(self):
        st = wt.parse_board("| T1 | описание | принято 2026-01-10 |\n| T2 | принять бы | Не принято |\n")
        self.assertTrue(wt.is_accepted(st["t1"]))
        self.assertFalse(wt.is_accepted(st["t2"]))

    def test_task_id(self):
        self.assertEqual(wt.task_id("2026-01-10_CM15_обложка.md"), "CM15")
        self.assertEqual(wt.task_id("2026-01-10_T2.3.md"), "T2.3")
        self.assertEqual(wt.task_id("CM15_обложка.md"), "CM15")


class Pending(unittest.TestCase):
    def pending(self, board=BOARD, match=None):
        with tempfile.TemporaryDirectory(prefix="проект с пробелом ") as d:
            os.makedirs(os.path.join(d, "docs", "tasks", "reports"))
            if board is not None:
                with open(os.path.join(d, "docs", "tasks", "README.md"), "w", encoding="utf-8") as fh:
                    fh.write(board)
            for n in (10, 11, 12, 15, 16, 17, 18, 19):
                open(os.path.join(d, "docs", "tasks", f"2026-01-09_CM{n}_задача.md"), "w").close()
            open(os.path.join(d, "docs", "tasks", "reports", "2026-01-11_CM18_report.md"), "w").close()
            old = os.getcwd()
            os.chdir(d)
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    wt.pending_tasks(match)
            finally:
                os.chdir(old)
        return buf.getvalue().splitlines()

    def test_not_accepted_tasks_are_reported(self):
        lines = self.pending()
        waiting = [l.split()[2].split("_")[1] for l in lines if l.startswith("ЗАДАЧА ЖДЁТ")]
        self.assertEqual(waiting, ["CM11", "CM12", "CM15", "CM17", "CM19"])
        self.assertIn("на доске нет строки CM17", next(l for l in lines if "CM17" in l))

    def test_no_board_warns(self):
        lines = self.pending(board=None)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("ПРЕДУПРЕЖДЕНИЕ: нет доски"))

    def test_match_filter(self):
        import re
        lines = self.pending(match=re.compile("_CM11"))
        self.assertEqual(len(lines), 1)
        self.assertIn("CM11", lines[0])


class Cli(unittest.TestCase):
    def test_help(self):
        for flag in ("--help", "-h"):
            r = run([flag])
            self.assertEqual(r.returncode, 0)
            self.assertIn("WATCH_MATCH", r.stdout)
            self.assertTrue(r.stdout.startswith("Слежение"), r.stdout)

    def test_usage_errors_go_to_stdout_with_code_2(self):
        with tempfile.TemporaryDirectory(prefix="проект с пробелом ") as d:
            cases = [
                ([], {}, "укажи папку"),
                ([os.path.join(d, "нет такой")], {}, "нет папки"),
                (["--verbose", d], {}, "неизвестный параметр"),
                ([d], {"WATCH_INTERVAL": "abc"}, "WATCH_INTERVAL"),
                ([d], {"WATCH_INTERVAL": "0"}, "WATCH_INTERVAL"),
                ([d], {"WATCH_MATCH": "["}, "WATCH_MATCH"),
            ]
            for args, env, text in cases:
                r = run(args, env)
                self.assertEqual(r.returncode, 2, (args, env, r.stdout, r.stderr))
                self.assertTrue(r.stdout.startswith("ОШИБКА"), r.stdout)
                self.assertIn(text, r.stdout)
                self.assertEqual(r.stderr, "")

    def test_events(self):
        with tempfile.TemporaryDirectory(prefix="проект с пробелом ") as d:
            tasks = os.path.join(d, "docs", "tasks")
            os.makedirs(os.path.join(tasks, "reports"))
            e = dict(os.environ, WATCH_INTERVAL="0.3", WATCH_MATCH="_CM")
            p = subprocess.Popen([sys.executable, "-B", "-X", "utf8", SCRIPT, d], env=e,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, encoding="utf-8", errors="replace")
            try:
                first = p.stdout.readline()
                time.sleep(1)   # стартовая проверка доски закончилась
                open(os.path.join(tasks, "2026-01-09_CM1_задача.md"), "w").close()
                open(os.path.join(tasks, "2026-01-09_T2_чужая.md"), "w").close()
                open(os.path.join(tasks, "reports", "2026-01-09_CM1_report.md"), "w").close()
                second = p.stdout.readline()
            finally:
                p.kill()
                rest, _ = p.communicate()
        self.assertTrue(first.startswith("СЛЕЖУ:"), first)
        self.assertIn("(только _CM)", first)
        self.assertEqual(second.strip(), "НОВЫЙ ФАЙЛ docs/tasks/2026-01-09_CM1_задача.md")
        self.assertEqual(rest.strip(), "")


if __name__ == "__main__":
    unittest.main()
