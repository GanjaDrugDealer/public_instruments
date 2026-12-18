import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


def test(root):
    path = root/"rows.jsonl"
    def run(action,rows,*flags,code=0):
        path.write_text("".join(json.dumps(r)+"\n" for r in rows),encoding="utf-8")
        done = subprocess.run([sys.executable,"-B","-X","utf8",str(Path(__file__).with_name("sources.py")),action,
                               str(root/"test.db"),str(path),*flags],capture_output=True,cwd=tempfile.gettempdir())
        assert done.returncode==code, (done.returncode, done.stderr.decode("utf8"))
        return done
    def count():
        db = sqlite3.connect(root/"test.db")
        try:
            return db.execute("SELECT count(*) FROM results").fetchone()[0]
        finally:
            db.close()
    a = dict(url="https://example.org/?doc=1",role="answer",claim="sample")
    b = dict(a,url="https://example.org/?doc=2")
    evidence = root/"page.txt"
    evidence.write_text("sample")
    # relative evidence is resolved against the input file folder, not the current directory
    saved = dict(a,access="read",coverage="partial",verdict="uncertain",origin="primary",
                 doc="one",evidence="page.txt",final_url=a["url"],excerpt="sample",
                 route="chrome",content_verified=True)
    run("save",[saved])
    output = run("plan",[a,b,a])
    assert json.loads(output.stderr)==dict(rows=3,urls=2,jobs=2,cached_docs=1,pending=1,paused=0)
    first,second = map(json.loads,output.stdout.splitlines())
    assert first["indexes"]==[1,3] and second["hint"]["route"]=="chrome"
    assert Path(first["previous"]["evidence"]).is_absolute()
    assert not json.loads(run("plan",[a],"--fresh").stdout)["cached"]

    # a bad row rejects the whole file; the retry does not duplicate rows
    c = dict(url="https://example.net/c",role="answer",claim="c",access="blocked",coverage="none",
             verdict="unchecked",origin="unknown",route="direct")
    d = dict(c,url="https://example.net/d")
    del d["origin"]
    before = count()
    err = run("save",[c,d],code=2).stderr.decode("utf8")
    assert "строка 2, поле origin" in err and "Traceback" not in err and count()==before
    run("save",[c,dict(d,origin="unknown")])
    run("save",[c,dict(d,origin="unknown")])
    assert count()==before+2

    # rate_limit on one page pauses every job of the same host
    run("save",[dict(c,url="https://example.net/e",access="rate_limit")])
    jobs = [json.loads(s) for s in run("plan",[dict(a,url="https://example.net/f"),a]).stdout.splitlines()]
    assert jobs[0]["pause"]=="rate_limit" and "pause" not in jobs[1]

    evidence.unlink()
    assert not json.loads(run("plan",[a]).stdout)["cached"]
    print("resume, relative evidence, atomic idempotent save, host pause, freshness and missing evidence OK")


class QueueTest(unittest.TestCase):
    def test_queue(self):
        with tempfile.TemporaryDirectory() as d:
            test(Path(d))


if __name__=="__main__":
    unittest.main()
