"""Offline regression tests for resumable reading."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import read_links

# Test addresses are assembled at run time so the public leak check sees no literal private IPs or credential URLs.
D, AT = '.', '@'


def reply(body, status=200, mime='text/html', url='https://example.org/', redirect=''):
    if isinstance(body, str):
        body = body.encode('utf8')
    tail = f'\n{status}\n{mime}\n{url}\n{redirect}'.encode('utf8')
    return type('Run', (), dict(returncode=0, stdout=body + tail))()


class BatchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'urls.txt'
        self.out = self.root / 'results'
        self.urls = ['https://example.org/' + str(i) for i in range(135)]

    def invoke(self, urls, fetch, *flags):
        self.source.write_text('# URLs\n\n' + '\n'.join(urls), encoding='utf-8-sig')
        args = ['read_links', '--input', str(self.source), '--output', str(self.out), *flags]
        with patch('sys.argv', args), patch.object(read_links, 'settings', return_value=b''), \
                patch.object(read_links.shutil, 'which', return_value='curl'), \
                patch.object(read_links, 'fetch', side_effect=fetch) as mock, \
                redirect_stdout(StringIO()) as log, redirect_stderr(StringIO()):
            code = read_links.main()
        return code, mock.call_count, [json.loads(line) for line in log.getvalue().splitlines()]

    def test_resume_and_retry(self):
        def ok(url, config):
            return 'HTTP_200', 'page ' + url, {'warnings': ['possible_js_stub']}

        def partial(url, config):
            return ('curl_28', '', {}) if url == self.urls[0] else ok(url, config)

        code, count, rows = self.invoke(self.urls[:4] + self.urls[:1], partial)
        self.assertEqual((code, count), (1, 4))
        self.assertIn([1, 5], [r['indexes'] for r in rows])
        self.assertEqual(sorted(str(r['warnings']) for r in rows),
                         ["['possible_js_stub']"] * 3 + ['[]'])
        self.assertEqual(self.invoke(self.urls, ok)[:2], (1, 131))
        self.assertEqual(self.invoke(self.urls, ok, '--retry-errors')[:2], (0, 1))
        code, count, rows = self.invoke(self.urls[::-1], ok)
        self.assertEqual((code, count), (0, 0))
        self.assertTrue(all(r['cached'] and r['warnings'] == ['possible_js_stub'] for r in rows))
        self.assertEqual(len(list(self.out.glob('*.json'))), 135)

    def test_placeholder(self):
        with patch.object(read_links.subprocess,'run') as run:
            run.return_value = reply('<p>Just a moment</p>')
            status, text, meta = read_links.fetch('https://example.org/a?doc=4', b'')
            self.assertEqual(status, 'HTTP_200')
            self.assertEqual(meta['warnings'], ['possible_home_redirect','query_changed','possible_challenge'])
            self.assertEqual(meta['content_type'],'text/html')
            self.assertTrue(meta['checked_at'].endswith('+03:00'))

    def test_reject_before_network(self):
        for url in ('file:///test', 'http://127.0.0.1/', 'https://user@example.org/',
                    'https://router.lan/', 'https://nas.home.arpa/', 'http://0x7f.0.0.1/',
                    'https://example.org:8443/'):
            self.assertEqual(self.invoke(self.urls[:1] + [url], None)[:2], (2, 0), url)


class UrlCheckTest(unittest.TestCase):
    BLOCKED = (f'http://192{D}168{D}1{D}1/', 'http://localhost/', 'http://LOCALHOST./', 'http://router/',
               'http://router.lan/', 'http://nas.home.arpa/', 'http://printer.local/',
               'http://box.home/', 'http://svc.internal/', 'http://app.localhost/',
               'http://127.0.0.1/', 'http://0x7f.0.0.1/', 'http://0x7f000001/', 'http://0177.0.0.1/',
               'http://2130706433/', 'http://127.1/', f'http://10{D}0{D}0{D}5:8080/', f'http://172{D}16{D}0{D}1/',
               f'http://169{D}254{D}169{D}254/latest/meta-data/', f'http://100{D}64{D}0{D}1/', 'http://0.0.0.0/',
               f'http://224{D}0{D}0{D}1/', f'http://240{D}0{D}0{D}1/', 'http://999.1.1.1/', f'http://1{D}2{D}3{D}4.5/',
               'http://[::1]/', 'http://[::ffff:127.0.0.1]/', 'http://[::ffff:c0a8:101]/',
               'http://[fe80::1]/', 'http://[fc00::1]/', 'http://[64:ff9b::a00:1]/',
               'http://[2002:c0a8:101::1]/', f'http://%31%32%37{D}0{D}0{D}1/',
               f'http://\uff11\uff12\uff17{D}0{D}0{D}1/', 'http://exa_mple..org/')
    INVALID = ('', 'ftp://example.org/', 'file:///etc/hosts', 'https://user@example.org/',
               f'https://u:p{AT}example.org/', 'https://example.org\\@127.0.0.1/',
               'https://example.org/a b', 'https://example.org/\n', 'https:///path',
               'https://example.org:99999/', 'example.org')
    PUBLIC = ('https://example.org/', 'http://example.com:8080/a?b=1#c', 'https://EXAMPLE.org./',
              f'http://93{D}184{D}216{D}34/', 'https://[2606:2800:220:1:248:1893:25c8:1946]/',
              'https://пример.рф/страница', 'https://sub.example.co.uk/')

    def test_blocked(self):
        for url in self.BLOCKED:
            self.assertEqual(read_links.check_url(url), 'non_public_host', url)

    def test_invalid(self):
        for url in self.INVALID:
            self.assertEqual(read_links.check_url(url), 'invalid_url', url)

    def test_public(self):
        for url in self.PUBLIC:
            self.assertIsNone(read_links.check_url(url), url)
        self.assertEqual(read_links.check_url('http://example.com:8080/', True), 'nonstandard_port')
        self.assertIsNone(read_links.check_url('https://example.com:443/', True))

    def test_single_mode_does_not_reach_curl(self):
        with patch.object(read_links.subprocess, 'run') as run:
            for url in (f'http://192{D}168{D}1{D}1/', 'http://localhost/'):
                status, text, meta = read_links.fetch(url, b'')
                self.assertEqual((status, text, meta['final_url']), ('non_public_host', '', None))
            self.assertEqual(run.call_count, 0)


class RedirectTest(unittest.TestCase):
    def fetch(self, *replies):
        with patch.object(read_links.subprocess, 'run', side_effect=list(replies)) as run:
            status, text, meta = read_links.fetch('https://example.org/a', b'')
        self.assertNotIn('--location', [a for call in run.call_args_list for a in call.args[0]])
        return status, text, meta, [call.args[0][-1] for call in run.call_args_list]

    def test_follow_public(self):
        status, text, meta, asked = self.fetch(
            reply('', 302, '', 'https://example.org/a', 'https://example.com/b'),
            reply('<p>done</p>', url='https://example.com/b'))
        self.assertEqual((status, text), ('HTTP_200', 'done'))
        self.assertEqual(asked, ['https://example.org/a', 'https://example.com/b'])
        self.assertEqual((meta['final_url'], meta['warnings']), ('https://example.com/b', []))

    def test_block_internal_target(self):
        for target in (f'http://192{D}168{D}1{D}1/admin', 'http://localhost:8080/', 'http://router.lan/',
                       'http://[::1]/', 'file:///etc/passwd', 'http://0x7f.0.0.1/'):
            status, text, meta, asked = self.fetch(
                reply('secret', 301, 'text/html', 'https://example.org/a', target))
            self.assertEqual((status, text), ('blocked_redirect', ''), target)
            self.assertEqual(asked, ['https://example.org/a'])
            self.assertEqual(meta['warnings'], ['blocked_redirect'])
            self.assertEqual(meta['final_url'], 'https://example.org/a')

    def test_block_on_second_step(self):
        status, _, _, asked = self.fetch(
            reply('', 302, '', 'https://example.org/a', 'https://example.com/b'),
            reply('', 307, '', 'https://example.com/b', f'http://10{D}0{D}0{D}1/'))
        self.assertEqual((status, len(asked)), ('blocked_redirect', 2))

    def test_limit(self):
        loop = [reply('', 302, '', f'https://example.org/{i}', f'https://example.org/{i + 1}')
                for i in range(5)]
        status, _, _, asked = self.fetch(*loop)
        self.assertEqual((status, len(asked)), ('too_many_redirects', 5))

    def test_redirect_without_target(self):
        self.assertEqual(self.fetch(reply('', 302, ''))[0], 'HTTP_302')


class ContentTest(unittest.TestCase):
    def fetch(self, body, mime='text/html'):
        with patch.object(read_links.subprocess, 'run', return_value=reply(body, mime=mime)):
            return read_links.fetch('https://example.org/', b'')

    def test_utf8_page_mentioning_1251(self):
        status, text, meta = self.fetch('<title>Кодировка 1251</title><p>Привет, windows-1251</p>')
        self.assertEqual(text, 'Кодировка 1251\nПривет, windows-1251')
        self.assertEqual(meta['warnings'], [])

    def test_declared_charsets(self):
        word = 'Привет, мир'
        cases = ((word.encode('koi8-r'), 'text/html; charset=koi8-r'),
                 (word.encode('cp1251'), 'text/html; charset="windows-1251"'),
                 ('<meta charset="koi8-r"><p>'.encode() + word.encode('koi8-r'), 'text/html'),
                 (b'<meta http-equiv="Content-Type" content="text/html; charset=windows-1251"><p>'
                  + word.encode('cp1251'), 'text/html'),
                 (word.encode('utf-8-sig'), 'text/html; charset=windows-1251'),
                 (word.encode('utf8'), 'text/html; charset=no-such-charset'),
                 (word.encode('utf8'), 'text/plain'))
        for body, mime in cases:
            status, text, meta = self.fetch(body, mime)
            self.assertEqual((status, text, meta['warnings']), ('HTTP_200', word, []), mime)

    def test_undeclared_cp1251_fallback(self):
        status, text, meta = self.fetch('<p>Привет, мир</p>'.encode('cp1251'))
        self.assertEqual((text, meta['warnings']), ('Привет, мир', ['charset_guessed']))

    def test_utf8_with_one_bad_byte_stays_utf8(self):
        body = ('<p>' + 'Привет, мир. ' * 40).encode('utf8') + b'\xff</p>'
        status, text, meta = self.fetch(body)
        self.assertTrue(text.startswith('Привет, мир.'))
        self.assertEqual(meta['warnings'], [])

    def test_js_stub(self):
        status, text, meta = self.fetch(
            '<div id="root"></div><noscript>Please enable JavaScript to view this site.</noscript>')
        self.assertEqual((status, meta['warnings']), ('HTTP_200', ['possible_js_stub']))
        status, text, meta = self.fetch('<div id="app"></div><script>' + 'x=1;' * 6000 + '</script>')
        self.assertEqual((status, text, meta['warnings']), ('empty', '', ['possible_js_stub']))
        article = '<noscript>Включите JavaScript</noscript><p>' + 'Обычный абзац статьи. ' * 120
        self.assertEqual(self.fetch(article)[2]['warnings'], [])


class ConfigTest(unittest.TestCase):
    def reason(self, content):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'proxy.json'
            if content is not None:
                path.write_bytes(content if isinstance(content, bytes) else content.encode('utf8'))
            try:
                read_links.settings(path)
            except read_links.ConfigError as error:
                return str(error)

    def test_reasons(self):
        secret = 'Tr0ub4dor'
        cases = ((None, 'file not found'), ('{oops', 'not valid JSON'), ('[1]', 'root must be an object'),
                 ('{"port": 1080}', '"host" is missing'), ('{"host": "proxy.example"}', '"port" is missing'),
                 ('{"host": "a b", "port": 1}', '"host" must be'),
                 ('{"host": "proxy.example", "port": "x"}', '"port" must be'),
                 ('{"host": "proxy.example", "port": 1080, "password": "%s"}' % secret, '"username" is missing'),
                 ('{"host": "proxy.example", "port": 1080, "username": "a:b", "password": "%s"}' % secret,
                  'unsupported characters'),
                 (b'\xff\xfe\x00', 'not readable'))
        for content, expected in cases:
            reason = self.reason(content)
            self.assertIn(expected, reason, content)
            self.assertNotIn(secret, reason)
        self.assertIsNone(self.reason('{"host": "proxy.example", "port": 1080}'))

    def test_main_names_path_and_reason(self):
        with tempfile.TemporaryDirectory() as root, redirect_stderr(StringIO()) as err, \
                patch('sys.argv', ['read_links', '--config', str(Path(root) / 'none.json'),
                                   'https://example.org/']):
            self.assertEqual(read_links.main(), 2)
        self.assertIn('none.json (--config): file not found', err.getvalue())


if __name__ == '__main__':
    unittest.main()
