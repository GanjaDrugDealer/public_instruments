"""Проверка agy.py без сети и без настоящего agy: поддельный agy отдаёт записанные ответы (формат agy 1.4.2),
адрес выхода читается из файла (AGY_IP_URL), а не с ipinfo.io.

    python -B -X utf8 test_agy.py
"""
import json, os, pathlib, subprocess, sys, tempfile

HERE = pathlib.Path(__file__).resolve().parent
AGY_PY = HERE / "agy.py"

# поддельный agy: режим — из FAKE_AGY_MODE, дом — из FAKE_AGY_HOME
FAKE = r'''
import json, os, sys, uuid, pathlib
mode, home = os.environ.get("FAKE_AGY_MODE", "ok"), pathlib.Path(os.environ["FAKE_AGY_HOME"])
a = sys.argv[1:]
if a[:2] == ["-p", "/usage"]:
    if mode == "starter":
        print("Gemini Models\tWeekly Limit Remaining\t69%\t2026-10-26T12:28:06Z")
    elif mode in ("low429", "zero"):   # окно 5 ч почти или совсем исчерпано, сброс известен
        print("Gemini Models\tWeekly Limit Remaining\t87%\t2026-10-26T18:35:26Z")
        print("Gemini Models\tFive Hour Limit Remaining\t%s%%\t2099-10-20T18:40:09Z" % (3 if mode == "low429" else 0))
    elif mode == "low":
        print("Gemini Models\tWeekly Limit Remaining\t87%\t2026-10-26T18:35:26Z")
        print("Gemini Models\tFive Hour Limit Remaining\t3%\t2099-10-20T18:40:09Z")
    else:
        print("Gemini Models\tWeekly Limit Remaining\t87%\t2026-10-26T18:35:26Z")
        print("Gemini Models\tFive Hour Limit Remaining\t91%\t2026-10-20T18:40:09Z")
        print("Claude and GPT models\tWeekly Limit Remaining\t40%\t2026-10-26T20:03:51Z")
        print("Claude and GPT models\tFive Hour Limit Remaining\t20%\t2026-10-20T21:09:55Z")
    sys.exit(0)
if a and a[0] == "-p=":
    msg = json.loads(sys.stdin.readline())
    assert msg["event"] == "user" and msg["message"]["content"]
    print(json.dumps({"event": "user_input", "x": 1}))
    if mode == "slow" and not (home / "slow-done").exists():   # «думает» 30 с только в первый раз
        import subprocess, time
        (home / "slow-done").write_text("1")
        # дочерний процесс, как у настоящего agy: наследует вывод и должен быть снят вместе с agy
        ch = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(45)"])
        (home / "child.pid").write_text(str(ch.pid))
        time.sleep(30)
    if mode == "tools_empty":
        print(json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "list_dir"}}))
        print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "", "num_turns": 2, "usage": {}}}))
    elif mode == "finish":
        print(json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "finish",
                          "tool_info": {"parameters": {"verdict": "ok"}}}}))
        print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "", "num_turns": 1, "usage": {}}}))
    elif mode in ("429", "low429"):
        print("Error: 429 RESOURCE_EXHAUSTED, reset after 4h29m54s", file=sys.stderr)
        print(json.dumps({"event": "result", "result": {"status": "ERROR", "response": "", "error": "429"}}))
        sys.exit(1)
    else:   # 14290 токенов: «429» внутри числа не должен ставить блок
        print(json.dumps({"event": "result", "result": {"conversation_id": "x", "status": "SUCCESS",
              "response": "{\"claims\": [1, 2]}", "num_turns": 1,
              "usage": {"input_tokens": 14290, "output_tokens": 429, "thinking_tokens": 0}}}))
    sys.exit(0)
if a and a[0] == "-p":
    conv = str(uuid.uuid4())
    d = home / ".gemini" / "antigravity-cli" / "brain" / conv
    d.mkdir(parents=True)
    if mode == "img_exhausted":
        sub = home / ".gemini" / "antigravity-cli" / "brain" / str(uuid.uuid4()) / ".system_generated" / "logs"
        sub.mkdir(parents=True)
        (sub / "transcript.jsonl").write_text('{"error":"RESOURCE_EXHAUSTED ... reset after ~2 hours"}')
    else:
        (d / "image_1.jpeg").write_bytes(b"\xff\xd8fake")
    print(json.dumps({"conversation_id": conv, "status": "SUCCESS", "response": "done", "usage": {"total_tokens": 5000}}))
    sys.exit(0)
sys.exit(9)
'''

fails = 0


def check(cond, what):
    global fails
    print(("  ok  " if cond else "  FAIL ") + what)
    fails += not cond


def env_for(tmp, mode, state):
    base = {k: v for k, v in os.environ.items() if k not in ("AGY_EXPECT_IP", "AGY_YIELD_TO", "AGY_LOCK", "AGY_SHIFT_ACTIVE")}
    return {**base, "AGY_IP_URL": (tmp / "exit-ip.txt").as_uri(), "FAKE_AGY_MODE": mode, "FAKE_AGY_HOME": str(tmp / "home"),
            "AGY_CMD": json.dumps([sys.executable, str(tmp / "fake_agy.py")]), "AGY_HOME": str(tmp / "home"),
            "AGY_STATE": str(tmp / (state or "state-" + mode)), "AGY_WORKDIR": str(tmp / "home" / "work")}


def parse(code, stdout, stderr=""):
    try:
        return code, json.loads(stdout)
    except ValueError:
        return code, {"raw": stdout, "stderr": stderr}


def run(tmp, mode, args, stdin="", state=None, extra=None):
    r = subprocess.run([sys.executable, "-B", "-X", "utf8", str(AGY_PY)] + args, input=stdin, capture_output=True,
                       text=True, encoding="utf-8", env={**env_for(tmp, mode, state), **(extra or {})})
    code, d = parse(r.returncode, r.stdout, r.stderr)
    d["_stderr"] = r.stderr
    return code, d


def alive(pid):
    if os.name == "nt":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True)
        return f'"{pid}"'.encode() in r.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def main():
    sys.path.insert(0, str(HERE))
    import agy
    print("--- разбор /usage и сброса ---")
    pro = ("Gemini Models\tWeekly Limit Remaining\t87%\t2026-10-26T18:35:26Z\n"
           "Gemini Models\tFive Hour Limit Remaining\t91%\t2026-10-20T18:40:09Z\n"
           "Claude and GPT models\tWeekly Limit Remaining\t98%\t2026-10-26T20:03:51Z\n")
    u = agy.parse_usage(pro, "gemini-3.8-flash-high")
    check(u["weekly_pct"] == 87 and u["five_hour_pct"] == 91, f"Pro, Gemini: {u}")
    u = agy.parse_usage(pro, "claude-sonnet-4-6")
    check(u["weekly_pct"] == 98 and u["five_hour_pct"] is None, f"Claude — своя группа: {u}")
    check(agy.reset_after("reset after 4h29m54s") == 4 * 3600 + 29 * 60 + 54, "сброс 4h29m54s")
    check(agy.reset_after("reset after ~3 hours") == 3 * 3600, "сброс ~3 hours")

    zero = {"five_hour_pct": 0.0, "five_hour_reset": "2099-10-20T18:40:09Z", "weekly_pct": 87.0,
            "weekly_reset": "2026-10-26T18:35:26Z"}
    check(agy.quota_reset(zero) == agy.from_iso("2099-10-20T18:40:09Z"), "остаток ровно 0 % — сброс берётся из /usage")
    check(agy.quota_reset({**zero, "five_hour_pct": None}) == 0 and agy.quota_reset({**zero, "five_hour_pct": 91.0}) == 0,
          "нет строки окна или остаток большой — сброса из /usage нет")

    with tempfile.TemporaryDirectory() as t:
        tmp = pathlib.Path(t)
        (tmp / "exit-ip.txt").write_text("198.51.100.7\n", encoding="ascii")   # «адрес выхода» без сети
        (tmp / "fake_agy.py").write_text(FAKE, encoding="utf-8")
        (tmp / "home" / "work").mkdir(parents=True)
        task = json.dumps({"prompt": "Проверь", "schema": {"type": "object"}, "name": "t"})

        print("--- текст ---")
        code, r = run(tmp, "ok", ["text"], task)
        check(code == 0 and r.get("response") == {"claims": [1, 2]} and not r.get("blocked"),
              f"ответ по схеме разобран, «14290» не 429: {r}")
        code, r = run(tmp, "tools_empty", ["text"], task)
        check(code == 1 and r.get("tools_used") and r.get("stream_tail"), "полез в инструменты и ответил пусто — ошибка с хвостом")
        code, r = run(tmp, "finish", ["text"], task)
        check(code == 0 and r.get("response") == {"verdict": "ok"}, "пустой response — ответ из параметров finish")
        code, r = run(tmp, "429", ["text"], task)
        check(code == 4 and r.get("blocked"), f"429 → блок текста: {r.get('until')}")
        code, r = run(tmp, "429", ["text"], task)
        check(code == 4 and "блок до" in r.get("error", ""), "пока блок — agy не зовётся")
        code, r = run(tmp, "low", ["text"], task)
        check(code == 4 and r.get("budget"), "окно 5 ч ≤ 5 % — сторож бюджета")
        code, r = run(tmp, "ok", ["text"], json.dumps({"prompt": "x", "model": "claude-sonnet-4-6", "min_pct": 25}))
        check(code == 0 and "25%, 20%" in str(r.get("quota_alerts")), "Claude: 20 % — предупреждение без остановки")
        code, r = run(tmp, "starter", ["usage"])
        check(code == 0 and r["weekly_pct"] == 69 and r["five_hour_pct"] is None, "Starter: строки «Five Hour» нет")

        code, r = run(tmp, "low429", ["text"], json.dumps({"prompt": "x", "min_pct": 0}))
        check(code == 4 and r.get("blocked") and r.get("until") == "2099-10-20T18:40:09Z",
              f"429 при остатке 3 % (работа по согласию) — блок до сброса окна из /usage: {r.get('until')}")
        code, r = run(tmp, "zero", ["text"], json.dumps({"prompt": "x", "min_pct": 0}))
        check(code == 4 and r.get("budget"), "остаток ровно 0 % — agy не зовётся даже по согласию")
        (tmp / "task.json").write_text("\ufeff" + task, encoding="utf-8")
        code, r = run(tmp, "ok", ["text", "--task", str(tmp / "task.json")], state="state-taskfile")
        check(code == 0 and r.get("response") == {"claims": [1, 2]}, "задача из файла --task (UTF-8, с BOM)")
        code, r = run(tmp, "ok", ["text", "--task", str(tmp / "нет.json")], state="state-taskfile")
        check(code == 2 and "--task" in r.get("error", ""), "нет файла --task — код 2 с причиной")

        # адреса из документации; «выход» — из файла AGY_IP_URL, сеть не нужна
        code, r = run(tmp, "ok", ["text"], task, state="state-ip", extra={"AGY_EXPECT_IP": "192.0.2.1"})
        check(code == 2 and "198.51.100.7" in r.get("error", "") and not r.get("ok"),
              f"чужой адрес выхода — agy не зовётся: {r.get('error')}")
        code, r = run(tmp, "ok", ["text"], task, state="state-ip", extra={"AGY_EXPECT_IP": "198.51.100.7"})
        check(code == 0 and r.get("ok"), "свой адрес выхода — вызов идёт")

        print("--- предупреждения ---")
        code, r = run(tmp, "ok", ["usage"], state="state-warn", extra={"AGY_WORKDIR": str(tmp / "нет-папки")})
        check(code == 0 and "AGY_WORKDIR" in r["_stderr"], "нет рабочей папки — предупреждение в stderr, не молча")
        code, r = run(tmp, "ok", ["usage"], state="state-warn", extra={"AGY_YIELD_TO": "чужой gen"})
        check(code == 0 and ("AGY_YIELD_TO" in r["_stderr"]) == (os.name == "nt"),
              "AGY_YIELD_TO на Windows — предупреждение, что не действует")

        print("--- картинка ---")
        ref = tmp / "logo.png"
        ref.write_bytes(b"png")
        code, r = run(tmp, "ok", ["image", str(tmp / "out" / "pic.jpg"), "--ref", str(ref)], "Нарисуй кота")
        check(code == 0 and pathlib.Path(r.get("file", "")).is_file() and (tmp / "home" / "work" / "logo.png").is_file(),
              f"картинка из brain/<разговор>, образец — в рабочей папке: {r.get('file')}")
        code, r = run(tmp, "img_exhausted", ["image", str(tmp / "out" / "pic2.jpg")], "Нарисуй кота")
        check(code == 4 and r.get("exhausted"), f"RESOURCE_EXHAUSTED в разговоре субагента → блок картинок до {r.get('until')}")
        code, r = run(tmp, "img_exhausted", ["image", str(tmp / "out" / "pic3.jpg")], "Нарисуй кота")
        check(code == 4 and "блок до" in r.get("error", ""), "пока блок картинок — agy не зовётся")

        print("--- картинка — приоритет ---")
        import time
        t0 = time.time()
        slow = subprocess.Popen([sys.executable, "-B", "-X", "utf8", str(AGY_PY), "text"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True, encoding="utf-8", env=env_for(tmp, "slow", "shared"))
        slow.stdin.write(task)
        slow.stdin.close()
        time.sleep(4)   # текст взял замок и «думает» 30 с
        code, r = run(tmp, "ok", ["image", str(tmp / "out" / "pic4.jpg")], "Нарисуй кота", state="shared")
        t_img = time.time() - t0
        try:
            child = int((tmp / "home" / "child.pid").read_text())
        except (OSError, ValueError):
            child = 0
        time.sleep(3)
        child_alive = alive(child) if child else None
        tcode, tr = parse(slow.wait(90), slow.stdout.read())
        t_all = time.time() - t0
        check(code == 0 and r.get("ok") and t_img < 20, f"картинка прошла, не дожидаясь текста ({t_img:.0f} с из 30)")
        check(tcode == 0 and tr.get("preempted") == 1 and tr.get("response") == {"claims": [1, 2]},
              f"текст уступил картинке и сам доделан после неё: preempted={tr.get('preempted')}, "
              f"всего {t_all:.0f} с")
        check(child_alive is False and t_all < 30,
              f"остановлен agy вместе с дочерним процессом (жив: {child_alive}), без ожидания его конца ({t_all:.0f} с)")
        if child and alive(child):   # уборка за собой, если дерево не снято
            subprocess.run(["taskkill", "/F", "/PID", str(child)] if os.name == "nt" else ["kill", str(child)],
                           capture_output=True)

    print("ИТОГ:", "всё зелёное" if not fails else f"провалов: {fails}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
