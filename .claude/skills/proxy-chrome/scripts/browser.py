"""Dedicated Chrome with a loopback SOCKS5 authentication bridge. Python 3.10+."""
import argparse
import asyncio as aio
import base64
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import signal
import struct
import subprocess
import sys
import time
from urllib.parse import urlsplit, quote
from urllib.request import build_opener, ProxyHandler, Request

ROOT = Path(os.environ.get("PROXY_CHROME_HOME", Path.home()/".proxy-chrome")).resolve()
PROFILE = ROOT/"profile"
PORT = PROFILE/"DevToolsActivePort"
STATE = ROOT/"bridge.json"
HEALTH = ROOT/"health.txt"
START_ERROR = ROOT/"start-error.txt"
DEVTOOLS_WAIT = 15


class Fail(Exception):
    """Message for the user. Never contains proxy settings values."""


# --- Copied from clean-ip/scripts/read_links.py (check_url and helpers). Keep in sync. ---
BLOCKED_SUFFIXES = ('.lan', '.local', '.home', '.internal', '.arpa', '.localhost',
                    '.localdomain', '.corp', '.intranet', '.test', '.invalid')
NAT64 = ipaddress.ip_network('64:ff9b::/96')


def parse_ipv4(host):
    """Parse the forms accepted by inet_aton: decimal, hex, octal, 1-4 parts."""
    numbers = []
    for part in host.split('.'):
        if re.fullmatch(r'0x[0-9a-f]*', part):
            numbers.append(int(part[2:] or '0', 16))
        elif re.fullmatch(r'0[0-7]*', part):
            numbers.append(int(part, 8))
        elif re.fullmatch(r'[1-9]\d*', part):
            numbers.append(int(part))
        else:
            raise ValueError
    *head, last = numbers
    if len(numbers) > 4 or any(n > 255 for n in head) or last >= 256 ** (4 - len(head)):
        raise ValueError
    return ipaddress.IPv4Address(sum(n << (8 * (3 - i)) for i, n in enumerate(head)) + last)


def public_ip(ip):
    if ip.version == 6:
        inner = [ip.ipv4_mapped, ip.sixtofour, *(ip.teredo or ())]
        if ip in NAT64:
            inner.append(ipaddress.IPv4Address(int(ip) & 0xffffffff))
        inner = [item for item in inner if item is not None]
        if inner:
            return all(public_ip(item) for item in inner)
    return ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or
                                 ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def public_host(host):
    host = host.lower()
    if host.endswith('.'):
        host = host[:-1]
    if ':' in host:
        try:
            return public_ip(ipaddress.IPv6Address(host))
        except ValueError:
            return False
    if not host.isascii():
        try:
            host = host.encode('idna').decode('ascii').lower()
        except UnicodeError:
            return False
    if not re.fullmatch(r'[a-z0-9_-]+(\.[a-z0-9_-]+)*', host):
        return False
    if re.fullmatch(r'0x[0-9a-f]*|\d+', host.rsplit('.', 1)[-1]):
        try:
            return public_ip(parse_ipv4(host))
        except ValueError:
            return False
    return '.' in host and not host.endswith(BLOCKED_SUFFIXES)


def check_url(url, standard_ports=False):
    """Return None for a public HTTP(S) URL, otherwise the reason it is rejected.

    The proxy resolves names, so a public name pointing to a private address is not detected.
    """
    if not url or not url.isprintable() or '\\' in url or ' ' in url:
        return 'invalid_url'
    try:
        target = urlsplit(url)
        host, port = target.hostname, target.port
    except ValueError:
        return 'invalid_url'
    if (target.scheme not in ('http', 'https') or not host or
            target.username is not None or target.password is not None):
        return 'invalid_url'
    if standard_ports and port not in (None, 80, 443):
        return 'nonstandard_port'
    return None if public_host(host) else 'non_public_host'
# --- End of copy from clean-ip. ---


def config_path(explicit):
    """Same lookup order as clean-ip/scripts/read_links.py config_path()."""
    if explicit:
        return Path(explicit), "--config"
    if os.getenv("CLEAN_IP_CONFIG"):
        return Path(os.getenv("CLEAN_IP_CONFIG")), "CLEAN_IP_CONFIG"
    profile = Path.home()/".config"/"clean-ip"/"proxy.json"
    if profile.is_file():
        return profile, "user profile"
    return Path("data/home_proxy.json"), "project fallback, no user profile file"


def config(explicit=None):
    path, origin = config_path(explicit)
    def bad(reason):
        return Fail(f"Proxy configuration error: {path} ({origin}): {reason}")
    try:
        c = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise bad("file not found. Create it or pass --config / CLEAN_IP_CONFIG") from None
    except (OSError, UnicodeDecodeError) as error:
        raise bad("file is not readable as UTF-8 text (" + type(error).__name__ + ")") from None
    except ValueError:
        raise bad("file is not valid JSON") from None
    if not isinstance(c, dict):
        raise bad("JSON root must be an object")
    host = c.get("host")
    if not isinstance(host, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", host):
        raise bad('field "host" must be a host name or IPv4 address')
    try:
        port = int(c.get("port"))
    except (TypeError, ValueError, OverflowError):
        port = 0
    if not 1 <= port <= 65535:
        raise bad('field "port" must be a number from 1 to 65535')
    auth = b""
    if "username" in c or "password" in c:
        for key in ("username", "password"):
            value = c.get(key)
            if not isinstance(value, str) or not 1 <= len(value.encode()) <= 255:
                raise bad(f'field "{key}" must be 1-255 bytes; username and password go together')
            auth += bytes([len(value.encode())]) + value.encode()
    return host, port, auth, path.resolve()


async def pump(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


async def tunnel(reader, writer, settings):
    remote = None
    connected = False
    try:
        async def handshake():
            nonlocal remote
            read = reader.readexactly
            ver, n = await read(2)
            if ver != 5 or 0 not in await read(n):
                raise ValueError()
            writer.write(b"\x05\x00")
            if await read(4) != b"\x05\x01\x00\x03":
                raise ValueError()
            length = await read(1)
            address = length + await read(length[0]+2)
            host, port, auth = settings[:3]
            upstream, remote = await aio.open_connection(host, port)
            method = b"\x02" if auth else b"\x00"
            remote.write(b"\x05\x01"+method)
            if await upstream.readexactly(2) != b"\x05"+method:
                raise ValueError()
            if auth:
                remote.write(b"\x01"+auth)
                if await upstream.readexactly(2) != b"\x01\x00":
                    raise ValueError()
            remote.write(b"\x05\x01\x00\x03"+address)
            response = await upstream.readexactly(4)
            if response[:3] != b"\x05\x00\x00":
                raise ValueError()
            size = (await upstream.readexactly(1))[0] if response[3] == 3 else {1:4, 4:16}[response[3]]
            await upstream.readexactly(size+2)
            return upstream

        upstream = await aio.wait_for(handshake(), 15)
        writer.write(b"\x05\x00\x00\x01"+bytes(6))
        connected = True
        HEALTH.write_text("Last SOCKS tunnel connected")
        await aio.gather(pump(reader, remote), pump(upstream, writer))
    except (ValueError, KeyError, OSError, EOFError, aio.TimeoutError):
        if not connected:
            HEALTH.write_text("SOCKS connection failed. Check proxy and destination.")
        if not connected and not writer.is_closing():
            writer.write(b"\x05\x01\x00\x01"+bytes(6))
    finally:
        writer.close()
        if remote:
            remote.close()


def chrome():
    paths = [os.getenv("PROXY_CHROME_BIN"), shutil.which("google-chrome"),
             "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    paths += [str(Path(os.getenv(k, ""))/"Google/Chrome/Application/chrome.exe")
              for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.getenv(k)]
    if os.getenv("PROXY_CHROME_BIN") and not Path(os.getenv("PROXY_CHROME_BIN")).is_file():
        # An explicit choice must not silently fall back to another Chrome.
        raise Fail("Chrome not found: PROXY_CHROME_BIN does not point to an existing file")
    for p in paths:
        if p and Path(p).is_file():
            return str(Path(p).resolve())
    raise Fail("Google Chrome not found in standard locations. Install it or set PROXY_CHROME_BIN")


async def serve(headless, explicit_config):
    try:
        settings = config(explicit_config)
        binary = chrome()
    except Fail as error:
        START_ERROR.write_text(str(error), encoding="utf-8")
        return
    HEALTH.write_text("No SOCKS connection tested yet")
    tasks = set()
    def accept(reader, writer):
        task = aio.create_task(tunnel(reader,writer,settings))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
    server = await aio.start_server(accept, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        args = [binary, "--user-data-dir="+str(PROFILE), "--no-first-run",
                "--no-default-browser-check", "--disable-background-mode",
                "--disable-background-networking", "--disable-sync", "--disable-quic",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                "--proxy-server=socks5://127.0.0.1:"+str(port),
                "--proxy-bypass-list=<-loopback>", "--remote-debugging-port=0"]
        if headless:
            args.append("--headless=new")
        child = await aio.create_subprocess_exec(*args, "about:blank")
        try:
            for _ in range(DEVTOOLS_WAIT*10):
                if child.returncode is not None:
                    START_ERROR.write_text(f"Chrome exited with code {child.returncode} before DevTools "
                        "was ready. The profile may be open in another Chrome process.", encoding="utf-8")
                    return
                if PORT.exists():
                    endpoint = PORT.read_text().splitlines()
                    if len(endpoint) == 2:
                        tmp = ROOT/"bridge.tmp"
                        tmp.write_text(json.dumps(dict(endpoint=endpoint, port=port, pid=os.getpid(),
                                                       chrome_pid=child.pid)))
                        tmp.replace(STATE)
                        break
                await aio.sleep(.1)
            else:
                # Do not leave an unmanaged window behind: stop our own child process.
                START_ERROR.write_text(f"Chrome did not report DevTools port in {DEVTOOLS_WAIT} s; "
                                       "the started Chrome was closed.", encoding="utf-8")
                child.terminate()
                try:
                    await aio.wait_for(child.wait(), 5)
                except aio.TimeoutError:
                    child.kill()
                    await child.wait()
                return
            await child.wait()
        finally:
            server.close()
            if hasattr(server,"abort_clients"):
                server.abort_clients()
            for task in list(tasks):
                task.cancel()
            await aio.gather(*tasks, return_exceptions=True)
            STATE.unlink(missing_ok=True)


def api(command="version", method="GET"):
    state = json.loads(STATE.read_text())
    lines = PORT.read_text().splitlines()
    if lines != state["endpoint"]:
        raise ValueError()
    base = "http://127.0.0.1:"+str(int(lines[0]))+"/json/"
    local = build_opener(ProxyHandler({}))
    def get(path, verb):
        with local.open(Request(base+path, method=verb), timeout=2) as res:
            return json.load(res)
    version = get("version", "GET")
    if urlsplit(version["webSocketDebuggerUrl"]).path != lines[1]:
        raise ValueError()
    return get(command, method) if command != "version" else version


def running():
    try:
        api()
        return True
    except (OSError, ValueError, KeyError, IndexError):
        return False


def cdp(ws_url, method, params=None, timeout=15):
    """Minimal CDP call over a loopback WebSocket (RFC 6455), standard library only."""
    import socket
    target = urlsplit(ws_url)
    if target.hostname != "127.0.0.1" or target.scheme != "ws":
        raise Fail("Refusing CDP endpoint outside 127.0.0.1")
    with socket.create_connection(("127.0.0.1", target.port), timeout=timeout) as sock:
        stream = sock.makefile("rb")
        def exact(n):
            data = stream.read(n)
            if len(data) < n:
                raise EOFError("CDP connection closed")
            return data
        def send(opcode, payload):
            mask = os.urandom(4)
            n = len(payload)
            size = bytes([0x80|n]) if n < 126 else (bytes([0x80|126])+struct.pack(">H", n)
                   if n < 65536 else bytes([0x80|127])+struct.pack(">Q", n))
            sock.sendall(bytes([0x80|opcode])+size+mask+bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f"GET {target.path} HTTP/1.1\r\nHost: 127.0.0.1:{target.port}\r\n"
                      "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        status = stream.readline()
        if b" 101 " not in status:
            raise Fail("CDP refused WebSocket: " + status.decode("ascii", "replace").strip())
        while stream.readline() not in (b"\r\n", b""):
            pass
        send(1, json.dumps(dict(id=1, method=method, params=params or {})).encode())
        message = b""
        while True:
            first, second = exact(2)
            n = second & 0x7f
            if n == 126:
                n = struct.unpack(">H", exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", exact(8))[0]
            mask = exact(4) if second & 0x80 else None
            payload = exact(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            opcode = first & 0x0f
            if opcode == 8:
                raise EOFError("CDP connection closed")
            if opcode == 9:
                send(10, payload)
                continue
            if opcode not in (0, 1, 2):
                continue
            message += payload
            if not first & 0x80:
                continue
            reply, message = json.loads(message), b""
            if reply.get("id") != 1:
                continue
            if "error" in reply:
                raise Fail("CDP error: " + str(reply["error"].get("message")))
            return reply.get("result", {})


def not_running():
    return Fail("Proxy Chrome is not running for this profile. Run: browser.py start")


def page_text(tab_id):
    tab = next((t for t in api("list") if t.get("id") == tab_id and t.get("type") == "page"), None)
    if not tab:
        raise Fail("No page tab with this id. List them with: browser.py tabs")
    result = cdp(tab["webSocketDebuggerUrl"], "Runtime.evaluate", dict(
        expression="(document.body || document.documentElement || {innerText: ''}).innerText",
        returnByValue=True))
    if "exceptionDetails" in result:
        raise Fail("Page script error while reading text")
    return dict(id=tab_id, url=tab.get("url"), title=tab.get("title"),
                text=result.get("result", {}).get("value") or "")


def stop():
    if not running():
        print("Proxy Chrome is not running")
        return 0
    state = json.loads(STATE.read_text())
    try:
        cdp(api()["webSocketDebuggerUrl"], "Browser.close", timeout=5)
    except (OSError, EOFError, ValueError, Fail):
        pass
    for _ in range(100):
        if not STATE.exists():
            print("Proxy Chrome stopped")
            return 0
        time.sleep(.1)
    pid = state.get("chrome_pid")
    if not pid:
        raise Fail("Chrome did not close in 10 s and its PID is unknown; close the window manually")
    try:
        os.kill(int(pid), signal.SIGTERM)
    except OSError:
        pass
    for _ in range(50):
        if not STATE.exists():
            print("Proxy Chrome stopped by PID")
            return 0
        time.sleep(.1)
    raise Fail("Chrome did not stop; close only this separate window manually")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start","status","tabs","open","text","stop","serve"])
    parser.add_argument("target", nargs="?", metavar="url|id",
                        help="public HTTP(S) URL for open, tab id for text")
    parser.add_argument("--config", help="private proxy JSON (default: as clean-ip)")
    parser.add_argument("--headless", action="store_true", help=argparse.SUPPRESS)
    a = parser.parse_args()
    if a.action == "open":
        reason = check_url(a.target or "")
        if reason:
            parser.error(f"public HTTP(S) URL required ({reason})")
    if a.action == "text" and not a.target:
        parser.error("tab id required; list them with: browser.py tabs")
    if a.action == "serve":
        aio.run(serve(a.headless, a.config))
        return 0
    if a.action == "stop":
        return stop()
    if a.action in ("start","open") and not running():
        config(a.config)
        chrome()
        ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        import socket
        with socket.socket() as lock:
            # One startup per profile, automatically released on crash.
            import hashlib
            try:
                lock.bind(("127.0.0.1", 30000+int(hashlib.sha256(str(ROOT).encode()).hexdigest()[:4],16)%15000))
            except OSError:
                raise Fail("Another start for this profile is in progress; retry in a minute") from None
            if not running():
                PORT.unlink(missing_ok=True)
                START_ERROR.unlink(missing_ok=True)
                kwargs = dict(creationflags=0x208) if os.name=="nt" else dict(start_new_session=True)
                proc = subprocess.Popen([sys.executable,str(Path(__file__).resolve()),"serve",
                    "--config", str(config(a.config)[3])]+
                    (["--headless"] if a.headless else []), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,**kwargs)
                # serve closes its own Chrome after DEVTOOLS_WAIT seconds, so wait a bit longer.
                for _ in range((DEVTOOLS_WAIT+10)*5):
                    if running():
                        break
                    if proc.poll() is not None:
                        reason = START_ERROR.read_text(encoding="utf-8") if START_ERROR.exists() else \
                            f"helper process exited with code {proc.returncode}"
                        raise Fail("Chrome did not start: " + reason)
                    time.sleep(.2)
                else:
                    raise Fail(f"Chrome did not start in {DEVTOOLS_WAIT+10} s; helper PID {proc.pid} still running")
    if not running():
        raise not_running()
    if a.action == "open":
        print(api("new?"+quote(a.target,safe=""), "PUT")["id"])
    elif a.action == "tabs":
        print(json.dumps([dict(id=t["id"],url=t["url"],title=t["title"])
                          for t in api("list") if t["type"]=="page"],ensure_ascii=False))
    elif a.action == "text":
        print(json.dumps(page_text(a.target), ensure_ascii=False))
    else:
        print("Chrome CDP ready on 127.0.0.1:"+PORT.read_text().splitlines()[0])
        status = HEALTH.read_text()
        print(status)
        if a.action=="status" and "failed" in status:
            return 1
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.exit(main())
    except Fail as error:
        sys.exit(str(error))
    except Exception as error:
        sys.exit("Chrome unavailable. Check profile, proxy config and Chrome: "
                 + type(error).__name__ + ": " + str(error))
