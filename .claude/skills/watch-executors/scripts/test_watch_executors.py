#!/usr/bin/env python3
"""Офлайн-тесты watch-executors.py. Запуск из папки скилла:

  python -B -X utf8 scripts/test_watch_executors.py
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "watch-executors.py")
spec = importlib.util.spec_from_file_location("watch_executors", SCRIPT)
we = importlib.util.module_from_spec(spec)
spec.loader.exec_module(we)

BOARD = """# Доска

| ID | Задача | Статус |
|---|---|---|
| T1 | первая | принято 2026-01-10 |
| T2 | вторая | не принято |
| T3 | третья | сдано |
| T4 | четвёртая | **Принято** |
| T5 | исправить «не принято» в T2 | выдано |
"""


def write(path, text, mode="w"):
    with open(path, mode, encoding="utf-8") as fh:
        fh.write(text)


def run(args, env=None, timeout=20):
    e = dict(os.environ)
    for k in ("WATCH_WIP", "WATCH_INTERVAL", "WATCH_BOARD"):
        e.pop(k, None)
    e.update(env or {})
    return subprocess.run([sys.executable, "-B", "-X", "utf8", SCRIPT, *args], env=e,
                          capture_output=True, text=True, encoding="utf-8", timeout=timeout)


class Project(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "Проект два")
        self.rep = os.path.join(self.root, "docs", "tasks", "reports")
        os.makedirs(self.rep)
        write(os.path.join(self.root, "docs", "tasks", "README.md"), BOARD)

    def tearDown(self):
        self.tmp.cleanup()


class BoardTest(Project):
    def test_status_cell(self):
        rows = BOARD.splitlines()
        accepted = {t: we.is_accepted(we.board_row(rows, t)) for t in ("T1", "T2", "T3", "T4", "T5")}
        self.assertEqual(accepted, {"T1": True, "T2": False, "T3": False, "T4": True, "T5": False})
        self.assertIsNone(we.board_row(rows, "T9"))

    def test_task_id(self):
        self.assertEqual(we.task_id("2026-01-10_T2_report.md"), "T2")
        self.assertEqual(we.task_id("2026-01-10_T2.1_REPORT.md"), "T2.1")
        self.assertIsNone(we.task_id("notes.md"))
        self.assertIsNone(we.task_id("_report.md"))

    def test_submitted_before_start(self):
        for name in ("2026-01-10_T1_report.md", "2026-01-11_T2_report.md", "2026-01-12_T3_REPORT.md",
                     "2026-01-12_T4_report.md", "2026-01-12_T9_report.md"):
            write(os.path.join(self.rep, name), "отчёт")
        old = os.getcwd()
        os.chdir(self.root)
        try:
            got = we.submitted_before_start("docs/tasks/reports", "docs/tasks/README.md")
        finally:
            os.chdir(old)
        self.assertEqual(got, ["docs/tasks/reports/2026-01-11_T2_report.md",
                               "docs/tasks/reports/2026-01-12_T3_REPORT.md"])


class SettledTest(unittest.TestCase):
    def test_two_step_write_gives_one_event(self):
        reported, pending = {}, {}
        self.assertEqual(we.settled({"r": (1, 10)}, reported, pending), [])    # появился
        self.assertEqual(we.settled({"r": (2, 90)}, reported, pending), [])    # дописан
        self.assertEqual(we.settled({"r": (2, 90)}, reported, pending), ["r"])  # устоялся
        self.assertEqual(we.settled({"r": (2, 90)}, reported, pending), [])
        self.assertEqual(we.settled({"r": (3, 95)}, reported, pending), [])    # поправлен позже
        self.assertEqual(we.settled({"r": (3, 95)}, reported, pending), ["r"])

    def test_empty_and_removed(self):
        reported, pending = {}, {}
        self.assertEqual(we.settled({"r": (1, 0)}, reported, pending), [])
        self.assertEqual(we.settled({"r": (1, 0)}, reported, pending), [])     # пустой — не сдача
        self.assertEqual(we.settled({}, reported, pending), [])
        self.assertEqual((reported, pending), ({}, {}))


class FormatTest(unittest.TestCase):
    def test_names_with_spaces(self):
        self.assertEqual(we.fmt_files(["a b.txt", "c.py"]), '"a b.txt", "c.py"')
        self.assertNotEqual(we.fmt_files(["a b.txt"]), we.fmt_files(["a", "b.txt"]))


class CliTest(Project):
    def test_help(self):
        r = run(["--help"])
        self.assertEqual(r.returncode, 0)
        self.assertIn("WATCH_INTERVAL", r.stdout)
        self.assertFalse(os.path.exists("--help"))

    def test_typo_in_reports_folder(self):
        r = run([self.root, "docs/tasks/reprots"])
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stdout.startswith("ОШИБКА"), r.stdout)
        self.assertEqual(r.stderr, "")
        self.assertFalse(os.path.exists(os.path.join(self.root, "docs", "tasks", "reprots")))

    def test_bad_arguments_and_env(self):
        cases = [([], {}), ([os.path.join(self.root, "нет")], {}), ([self.root, "--oops"], {}),
                 ([self.root], {"WATCH_INTERVAL": "abc"}), ([self.root], {"WATCH_INTERVAL": "0"}),
                 ([self.root], {"WATCH_WIP": "yes"}), ([self.root], {"WATCH_BOARD": "нет.md"})]
        for args, env in cases:
            r = run(args, env)
            self.assertEqual(r.returncode, 2, (args, env, r.stdout, r.stderr))
            self.assertTrue(r.stdout.startswith("ОШИБКА"), r.stdout)
            self.assertEqual(r.stderr, "")


class LiveTest(Project):
    def test_run(self):
        """Сквозной прогон: хвост на старте, отчёт в два приёма, список «В РАБОТЕ»."""
        has_git = subprocess.run(["git", "init", "-q", self.root], capture_output=True).returncode == 0
        write(os.path.join(self.rep, "2026-01-11_T2_report.md"), "сдано до старта")
        write(os.path.join(self.rep, "2026-01-10_T1_report.md"), "принято давно")
        env = dict(os.environ, WATCH_INTERVAL="0.5", WATCH_WIP="1")
        env.pop("WATCH_BOARD", None)
        log = os.path.join(self.tmp.name, "out.txt")
        with open(log, "w", encoding="utf-8") as fh:
            p = subprocess.Popen([sys.executable, "-B", "-X", "utf8", SCRIPT, self.root], env=env,
                                 stdout=fh, stderr=subprocess.STDOUT)
            try:
                time.sleep(1.2)
                new = os.path.join(self.rep, "2026-01-12_T3_REPORT.md")
                write(new, "# Отчёт\n")
                write(os.path.join(self.root, "файл с пробелом.txt"), "x")
                time.sleep(0.25)
                write(new, "остальное\n", "a")
                time.sleep(2.5)
            finally:
                p.terminate()
                p.wait(10)
        with open(log, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertTrue(lines[0].startswith("СЛЕЖУ ЗА ИСПОЛНИТЕЛЯМИ: Проект два"), lines)
        self.assertEqual([x for x in lines if x.startswith("СДАЧА (до старта)")],
                         ["СДАЧА (до старта) docs/tasks/reports/2026-01-11_T2_report.md"])
        self.assertEqual([x for x in lines if x.startswith("СДАЧА docs")],
                         ["СДАЧА docs/tasks/reports/2026-01-12_T3_REPORT.md"])
        if has_git:
            self.assertTrue(any(x.startswith("В РАБОТЕ") and '"файл с пробелом.txt"' in x
                                for x in lines), lines)


if __name__ == "__main__":
    unittest.main()
