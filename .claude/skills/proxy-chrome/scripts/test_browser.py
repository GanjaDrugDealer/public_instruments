"""Isolated integration test with real headless Chrome and fake SOCKS5."""
import asyncio as aio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import quote


async def run(root):

    os.environ["PROXY_CHROME_HOME"] = str(root)
    os.environ["CLEAN_IP_CONFIG"] = str(root/"test.json")
    import browser
    assert browser.ROOT==root.resolve()
    hits = []
    leaks = []
    async def direct(r,w):
        leaks.append(True)
        w.close()
    async def proxy(r,w):
        try:
            read = r.readexactly
            version,n = await aio.wait_for(read(2),4)
            assert version==5 and 2 in await read(n)
            w.write(bytes([5,2]))
            assert await read(5) == b"\x01\x01a\x01b"
            w.write(bytes([1,0]))
            assert await read(4) == bytes([5,1,0,3])
            host = await read((await read(1))[0])
            await read(2)
            if host != b"sample.example":
                return
            hits.append(host)
            w.write(bytes([5,0,0,1])+bytes(6))
            await aio.wait_for(r.readuntil(b"\r\n\r\n"),4)
            w.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<title>verified</title><script>document.write('rendered by script')</script>")
            await w.drain()
        except (EOFError,OSError,aio.TimeoutError):
            pass
        finally:
            w.close()
    server = await aio.start_server(proxy,"127.0.0.1",0)
    target = await aio.start_server(direct,"127.0.0.1",0)
    (root/"test.json").write_text(json.dumps(dict(host="127.0.0.1",port=server.sockets[0].getsockname()[1],
                                                username="a",password="b")))
    def cli(*args):
        print(args,flush=True)
        return subprocess.check_output([sys.executable,browser.__file__,*args],timeout=28).decode().strip()
    try:
        async with server,target:
            print(await aio.to_thread(cli,"start","--headless"))
            addr = "http://sample.example/article?doc=12&x=3#part"
            tab = await aio.to_thread(cli,"open",addr)
            for _ in range(30):
                rows = json.loads(await aio.to_thread(cli,"tabs"))
                if any(t["id"]==tab and t["title"]=="verified" and t["url"]==addr for t in rows):
                    break
                await aio.sleep(.1)
            else:
                raise AssertionError(rows)
            assert hits
            page = json.loads(await aio.to_thread(cli,"text",tab))
            assert page["text"]=="rendered by script" and page["title"]=="verified", page
            if (Path(browser.__file__).parents[2]/"clean-ip/scripts/read_links.py").is_file():
                reader = Path(browser.__file__).parents[2]/"clean-ip/scripts/read_links.py"
                raw = await aio.to_thread(subprocess.check_output,[sys.executable,str(reader),addr],timeout=32)
                result = json.loads(raw)
                assert result["text"]=="verified" and result["http_status"]==200
                print("clean-ip CLI via simulated SOCKS OK",flush=True)
            await aio.to_thread(cli,"start","--headless")
            browser.HEALTH.write_text("testing")
            server.close()
            if hasattr(server,"close_clients"):
                server.close_clients()
            url = "http://127.0.0.1:%d/test"%target.sockets[0].getsockname()[1]
            # The CLI refuses non-public hosts, so create the tab through CDP directly.
            browser.api("new?"+quote(url,safe=""),"PUT")
            for _ in range(90):
                if "failed" in browser.HEALTH.read_text():
                    break
                await aio.sleep(.1)
            assert not leaks
            assert "failed" in browser.HEALTH.read_text()
            assert any(t["id"]==tab for t in browser.api("list"))
            print("SOCKS auth, remote DNS, URL, reconnect, preserved tab, no direct fallback OK")
    finally:
        print("cleanup",flush=True)
        if browser.running():
            pid = json.loads(browser.STATE.read_text())["pid"]
            print(await aio.to_thread(cli,"stop"))
            for _ in range(40):
                if not browser.STATE.exists():
                    break
                await aio.sleep(.1)
            if os.name=="nt":
                import ctypes
                lib = ctypes.WinDLL("kernel32",use_last_error=True)
                lib.OpenProcess.restype = ctypes.c_void_p
                handle = lib.OpenProcess(0x100000,False,pid)
                if handle:
                    assert lib.WaitForSingleObject(ctypes.c_void_p(handle),4000)==0
                    lib.CloseHandle(ctypes.c_void_p(handle))

if __name__=="__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        aio.run(run(Path(tmp)))
        assert not (Path(tmp)/"bridge.json").exists()
        aio.run(run(Path(tmp)))
        assert not (Path(tmp)/"bridge.json").exists()
        print("Profile restart OK")
