import http.server, threading, tempfile, subprocess as sp, functools, sys
from pathlib import Path


def main():
    exe = '.exe' if sys.platform == 'win32' else ''
    has = lambda *names: any((Path(sys.argv[1]) / (n + exe)).is_file() for n in names)
    if len(sys.argv) != 2 or not (has('yt-dlp', 'yt-dlp_macos') and has('ffmpeg') and has('ffprobe')):
        sys.exit('usage: test_download.py BIN_DIR\n'
                 'BIN_DIR must contain yt-dlp, ffmpeg and ffprobe' + (' (.exe)' if exe else '') + '.\n'
                 'Offline checks without these tools: python -B -X utf8 -m unittest test_errors')
    b = Path(sys.argv[1]).resolve()
    s = Path(__file__).with_name('download.py').resolve()
    with tempfile.TemporaryDirectory() as td:
        d = Path(td).resolve()
        sp.run([b / ('ffmpeg.exe' if sys.platform == 'win32' else 'ffmpeg'), '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=size=160x90:rate=10', '-f', 'lavfi', '-i', 'sine', '-t', '1', '-pix_fmt', 'yuv420p', d / 'clip.mp4'], check=True)
        h = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(d)))
        threading.Thread(target=h.serve_forever, daemon=True).start()
        url = f'http://127.0.0.1:{h.server_port}/clip.mp4?v=123&x=1'

        def run(*args, code=0):
            r = sp.run([sys.executable, '-X', 'utf8', s, *args, '--bin', b], cwd=d, stdout=sp.PIPE, encoding='utf8', timeout=30)
            print(r.stdout, flush=True)
            assert r.returncode == code
            return r.stdout
        (d / 'list.txt').write_text(url + '\n' + url + '\ninvalid', encoding='utf-8-sig')
        assert 'candidates 1' in run('check', url, '--out', 'тест 1')
        assert not (d / 'тест 1').exists()
        assert 'links 2' in run('fetch', '-f', 'list.txt', '--out', 'тест 1', code=1)
        assert list((d / 'тест 1').glob('*.mp4'))
        assert 'candidates 0' in run('check', url, '--out', 'тест 1')
        assert 'processed 0' in run('fetch', url, '--out', 'тест 1')
        run('fetch', url, '--out', 'тест 1', '--audio')
        run('file', url, '--out', 'copy.mp4')
        assert (d / 'copy.mp4').read_bytes() == (d / 'clip.mp4').read_bytes()
        run('file', url, '--out', 'copy.mp4', code=1)
        run('file', url.split('clip')[0], '--out', 'bad.mp4', code=1)
        assert not (d / 'bad.mp4').exists()
        (d / "second.mp4").write_bytes((d / "clip.mp4").read_bytes())
        (d / "series.html").write_text(
            '<html><head><title>Series</title></head><body>'
            '<video src="clip.mp4"></video><video src="second.mp4"></video>'
            '</body></html>', encoding="utf-8")
        series = url.split("clip")[0] + "series.html"
        options = [series, "--playlist", "--out", "series"]
        assert "candidates 2" in run("check", *options)
        assert "processed 2" in run("fetch", *options)
        assert "candidates 0" in run("check", *options)
        # A higher-resolution rendition appears later under the same URL.
        master = d / "quality.m3u8"
        quality = [url.split("clip")[0] + master.name, "--out", "quality"]
        manifest = "#EXTM3U\n"
        for width, height, rate in [(640, 360, 900000), (3840, 2160, 800000)]:
            sp.run([b / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"),
                    "-v", "error", "-f", "lavfi", "-i", f"color=size={width}x{height}:rate=5",
                    "-f", "lavfi", "-i", "sine", "-t", "1", "-c:v", "libx264",
                    "-preset", "ultrafast", "-c:a", "aac", "-f", "hls", f"{height}.m3u8"],
                   cwd=d, check=True, timeout=30)
            manifest += f"#EXT-X-STREAM-INF:BANDWIDTH={rate},RESOLUTION={width}x{height}\n{height}.m3u8\n"
            master.write_text(manifest, encoding="utf-8")
            if height == 2160:
                assert "processed 0" in run("fetch", "--new-only", *quality)
            assert f"{width}x{height}" in run("check", "--refresh", *quality)
            assert f"actual {width} x {height}" in run("fetch", *quality)
        assert len(list((d / "quality").glob("*.mp4"))) == 2
        h.shutdown()


if __name__ == '__main__':
    main()
