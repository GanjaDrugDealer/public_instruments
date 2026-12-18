"""Read public HTML through a configured SOCKS5 proxy, without direct fallback."""
import argparse
import codecs
from datetime import datetime, timezone, timedelta
import hashlib
import ipaddress
import shutil
import tempfile
import time
import concurrent.futures
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

BLOCKED_SUFFIXES = ('.lan', '.local', '.home', '.internal', '.arpa', '.localhost',
                    '.localdomain', '.corp', '.intranet', '.test', '.invalid')
NAT64 = ipaddress.ip_network('64:ff9b::/96')
REDIRECTS = (301, 302, 303, 307, 308)
MAX_REDIRECTS = 4
TIME_LIMIT = 25
JS_STUB = re.compile(r'(?i)enable javascript|javascript is (required|disabled|not enabled)|'
                     r'requires javascript|without javascript|turn on javascript|'
                     r'включите javascript|требуется javascript|необходим javascript|'
                     r'javascript отключ[её]н')


class ConfigError(Exception):
    """Reason text never contains configuration values."""


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lines = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'svg', 'template'):
            self.hidden += 1
        if tag in ('p', 'div', 'br', 'li', 'h1', 'h2', 'h3', 'tr', 'title', 'article'):
            self.lines.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'svg', 'template'):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.lines.append(data.strip() + ' ')

    def result(self):
        return '\n'.join(' '.join(s.split()) for s in ''.join(self.lines).splitlines() if s.strip())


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

    Used for command-line URLs, list entries and every redirect target.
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


def decode(body, mime, warnings):
    """Charset: BOM, Content-Type, <meta>, then UTF-8; cp1251 only when UTF-8 fails."""
    for mark, name in ((codecs.BOM_UTF8, 'utf-8-sig'), (codecs.BOM_UTF16_LE, 'utf-16'),
                       (codecs.BOM_UTF16_BE, 'utf-16')):
        if body.startswith(mark):
            return body.decode(name, 'replace')
    pattern = rb'charset\s*=\s*["\']?\s*([A-Za-z0-9_.:-]+)'
    for found in (re.search(rb'(?i)' + pattern, mime),
                  re.search(rb'(?i)<meta[^>]*?' + pattern, body[:4096])):
        if found:
            try:
                return body.decode(found.group(1).decode('ascii'), 'replace')
            except (LookupError, ValueError):
                continue
    try:
        return body.decode('utf-8')
    except UnicodeDecodeError:
        soft = body.decode('utf-8', 'replace')
        if soft.count('\ufffd') * 100 <= len(soft):
            return soft
        warnings.append('charset_guessed')
        return body.decode('cp1251', 'replace')


def settings(path):
    try:
        raw = Path(path).read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        raise ConfigError('file not found') from None
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError('file is not readable as UTF-8 text (' + type(error).__name__ + ')') from None
    try:
        conf = json.loads(raw)
    except ValueError:
        raise ConfigError('file is not valid JSON') from None
    if not isinstance(conf, dict):
        raise ConfigError('JSON root must be an object')
    for field in ('host', 'port'):
        if field not in conf:
            raise ConfigError(f'field "{field}" is missing')
    host = conf['host']
    if not isinstance(host, str) or not re.fullmatch(r'[A-Za-z0-9._-]+', host):
        raise ConfigError('field "host" must be a host name or IPv4 address')
    try:
        port = int(conf['port'])
    except (TypeError, ValueError, OverflowError):
        port = 0
    if not 1 <= port <= 65535:
        raise ConfigError('field "port" must be a number from 1 to 65535')
    lines = [f'proxy = "socks5h://{host}:{port}"']
    if 'username' in conf or 'password' in conf:
        for field in ('username', 'password'):
            if not isinstance(conf.get(field), str) or not conf[field]:
                raise ConfigError(f'field "{field}" is missing or empty; '
                                  'username and password go together')
        user, password = conf['username'], conf['password']
        if ':' in user or not (user + password).isprintable():
            raise ConfigError('username or password contains unsupported characters')
        lines.append('proxy-user = ' + json.dumps(user + ':' + password, ensure_ascii=False))
    return ('\n'.join(lines) + '\n').encode()


def fetch(url, config):
    meta = dict(route="clean-ip", checked_at=datetime.now(timezone(timedelta(hours=3))).isoformat(),
                timezone="Europe/Istanbul", final_url=None, content_type=None, warnings=[])
    status, text = request(url, config, meta)
    return status, text, meta


def request(url, config, meta):
    try:
        reason = check_url(url)
        if reason:
            return reason, ''
        target = urlsplit(url)
        deadline = time.monotonic() + TIME_LIMIT
        current = url
        # Redirects are followed here, not by curl, so every target is checked before the request.
        for _ in range(MAX_REDIRECTS + 1):
            left = int(deadline - time.monotonic())
            if left < 1:
                return 'timeout', ''
            args = ['curl', '-q', '--config', '-', '--noproxy', '', '--globoff',
                    '--proto', '=http,https', '--connect-timeout', str(min(9, left)),
                    '--max-time', str(left), '--max-filesize', '6000000',
                    '--silent', '--compressed', '-A', 'Mozilla/5.0 (compatible; LinkReader/1.0)',
                    '-w', '\n%{http_code}\n%{content_type}\n%{url_effective}\n%{redirect_url}',
                    '--url', current]
            run = subprocess.run(args, input=config, capture_output=True, timeout=left + 5)
            if run.returncode:
                return f'curl_{run.returncode}', ''
            body, status, mime, effective, redirect = run.stdout.rsplit(b'\n', 4)
            meta.update(final_url=effective.decode('utf8', 'replace'),
                        content_type=mime.decode('ascii', 'replace'), http_status=int(status))
            following = redirect.decode('utf8', 'replace').strip()
            if int(status) not in REDIRECTS or not following:
                break
            if check_url(following):
                meta['warnings'].append('blocked_redirect')
                return 'blocked_redirect', ''
            current = following
        else:
            return 'too_many_redirects', ''
        dest = urlsplit(meta['final_url'])
        if dest.path in ('','/') and (target.path not in ('','/') or target.query != dest.query):
            meta['warnings'].append('possible_home_redirect')
        if target.query and target.query != dest.query:
            meta['warnings'].append('query_changed')
        if status != b'200':
            return 'HTTP_' + status.decode('ascii'), ''
        if not mime.lower().startswith((b'text/html', b'application/xhtml+xml', b'text/plain')):
            return 'unsupported_content', ''
        source = decode(body, mime, meta['warnings'])
        if mime.lower().startswith(b'text/plain'):
            text = source.strip()
        else:
            parser = Text()
            parser.feed(source)
            parser.close()
            text = parser.result()
            if ((len(text) < 2000 and JS_STUB.search(text)) or
                    (len(body) >= 20000 and len(text) < 200)):
                meta['warnings'].append('possible_js_stub')
        if re.search(r'(?i)just a moment|verify you are human|подтвердите, что вы|проверка браузера|captcha', text[:600]):
            meta['warnings'].append('possible_challenge')
        return ('HTTP_200' if text else 'empty'), text
    except subprocess.TimeoutExpired:
        return 'timeout', ''
    except (ValueError, OSError, AssertionError, OverflowError):
        return 'request_error', ''


def save_result(path, record):
    fd, temp = tempfile.mkstemp(dir=path.parent, suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf8') as stream:
            json.dump(record, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def batch(opts, config):
    lines = opts.input.read_text(encoding='utf-8-sig').splitlines()
    urls = [line.strip() for line in lines if line.strip() and not line.lstrip().startswith('#')]
    if not urls:
        raise ValueError('input list has no URLs')
    jobs = {}
    for i, url in enumerate(urls, 1):
        reason = check_url(url, standard_ports=True)
        if reason:
            print(f'Invalid public URL at index {i}: {reason}', file=sys.stderr)
            return 2
        jobs.setdefault(url, []).append(i)
    opts.output.mkdir(parents=True, exist_ok=True)
    pending = []
    failed = skipped = 0
    for url, indexes in jobs.items():
        name = hashlib.sha256(url.encode()).hexdigest() + '.json'
        path = opts.output / name
        if path.exists():
            try:
                record = json.loads(path.read_text(encoding='utf8'))
            except ValueError:
                record = None
            if (not isinstance(record, dict) or record.get('url') != url or
                    not isinstance(record.get('status'), str) or
                    not isinstance(record.get('text'), str)):
                raise ValueError(f'result file {name} is damaged or belongs to another URL')
            if record['text'] or not opts.retry_errors:
                failed += not record['text']
                skipped += 1
                print(json.dumps(dict(indexes=indexes, file=name, status=record['status'],
                                      cached=True, warnings=record.get('warnings') or [])),
                      flush=True)
                continue
        pending.append((url, indexes, path))
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for start in range(0, len(pending), 4):
            group = pending[start:start + 4]
            tasks = {pool.submit(fetch, item[0], config): item for item in group}
            for task in concurrent.futures.as_completed(tasks):
                url, indexes, path = tasks[task]
                status, text, meta = task.result()
                save_result(path, dict(url=url, status=status, text=text, **meta))
                failed += not text
                print(json.dumps(dict(indexes=indexes, file=path.name, status=status,
                                      cached=False, warnings=meta.get('warnings') or [])),
                      flush=True)
    print(f'urls={len(urls)} unique={len(jobs)} cached={skipped} '
          f'fetched={len(pending)} failed={failed}', file=sys.stderr)
    return int(bool(failed))


def config_path(explicit):
    if explicit:
        return explicit, '--config'
    if os.getenv('CLEAN_IP_CONFIG'):
        return os.getenv('CLEAN_IP_CONFIG'), 'CLEAN_IP_CONFIG'
    profile = Path.home() / '.config' / 'clean-ip' / 'proxy.json'
    if profile.is_file():
        return profile, 'user profile'
    return Path('data/home_proxy.json'), 'project fallback, no user profile file'


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('urls', nargs='*')
    cli.add_argument('--input', type=Path, help='UTF-8 URL list')
    cli.add_argument('--output', type=Path, help='Resumable results directory')
    cli.add_argument('--retry-errors', action='store_true')
    cli.add_argument('--config', help='Path to a private proxy JSON file')
    opts = cli.parse_args()
    if bool(opts.urls) == bool(opts.input) or bool(opts.input) != bool(opts.output):
        cli.error('Supply URLs or --input FILE --output DIRECTORY')
    if opts.retry_errors and not opts.input:
        cli.error('--retry-errors requires --input')
    path, origin = config_path(opts.config)
    try:
        config = settings(path)
    except ConfigError as error:
        print(f'Proxy configuration error: {path} ({origin}): {error}', file=sys.stderr)
        return 2
    if not shutil.which('curl'):
        print('curl is not found in PATH.', file=sys.stderr)
        return 2
    if opts.input:
        try:
            return batch(opts, config)
        except OSError as error:
            print(f'File error: {type(error).__name__}: {error.filename}', file=sys.stderr)
            return 2
        except ValueError as error:
            print(f'Check input list and result files: {error}', file=sys.stderr)
            return 2
    failed = False
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for i, (status, text, meta) in enumerate(pool.map(lambda u: fetch(u, config), opts.urls), 1):
            print(json.dumps(dict(index=i, url=opts.urls[i-1], status=status, text=text, **meta), ensure_ascii=False))
            failed |= not text
    return int(failed)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
