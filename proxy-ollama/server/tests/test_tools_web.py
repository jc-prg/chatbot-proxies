import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app import tools_web as web
from app.paths import Denied, Invalid, ToolError
from conftest import make_kc, make_resolver

_PARA = (b"<p>This is a longer paragraph of article text that talks about things in some detail, so the "
         b"extractor treats it as content. It has <b>bold</b> words and a <a href='https://example.org/x'>link</a>.</p>")
HTML = (b"<html><head><title>Test page</title></head><body><nav><a href='/'>Home</a> menu</nav><article>"
        b"<h1>Heading</h1>" + _PARA * 3 + b"<h2>Second</h2><ul><li>one</li><li>two</li></ul></article>"
        b"<footer>copyright</footer></body></html>")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/page":
            self._send(200, "text/html; charset=utf-8", HTML)
        elif self.path == "/text":
            self._send(200, "text/plain", b"plain text")
        elif self.path == "/bin":
            self._send(200, "application/octet-stream", b"\x00\x01" * 100)
        elif self.path == "/big":
            self._send(200, "application/octet-stream", b"x" * 5000)
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/text")
            self.end_headers()
        elif self.path == "/redirect-meta":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data")
            self.end_headers()
        else:
            self._send(404, "text/plain", b"nope")

    def _send(self, status, ctype, body):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def site():
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
def kc(settings):
    settings.allow_private_urls = True
    return make_kc(settings, mode="read_write")


def test_private_addresses_refused(settings, site):
    kc = make_kc(settings, mode="read_write")
    for url in [site + "/text", "http://localhost/", "http://169.254.169.254/", "http://[::1]/", "http://10.0.0.1/"]:
        with pytest.raises(Denied):
            web.fetch_url(kc, None, url)


def test_scheme_and_credentials(kc):
    for url in ["file:///etc/passwd", "ftp://example.org/", "http://user:pw@example.org/"]:
        with pytest.raises(Denied):
            web.check_url(kc, url)


def test_allow_and_deny_lists(settings):
    settings.allow_private_urls = True
    kc = make_kc(settings, url_allow=["*.example.org"], url_deny=["bad.example.org"])
    web.check_url(kc, "https://www.example.org/")
    with pytest.raises(Denied):
        web.check_url(kc, "https://bad.example.org/")
    with pytest.raises(Denied):
        web.check_url(kc, "https://example.com/")


def test_fetch_text_and_redirect(kc, site):
    out = web.fetch_url(kc, None, site + "/redirect").data
    assert out["content"] == "plain text" and out["url"].endswith("/text")


def test_redirect_to_private_rechecked(settings, site):
    settings.allow_private_urls = True
    kc = make_kc(settings, url_allow=["127.0.0.1"])
    with pytest.raises(Denied):
        web.fetch_url(kc, None, site + "/redirect-meta")


def test_fetch_binary_refused(kc, site):
    with pytest.raises(Invalid):
        web.fetch_url(kc, None, site + "/bin")


def test_markdown(kc, site):
    out = web.fetch_url_markdown(kc, None, site + "/page").data
    assert out["title"] == "Test page"
    md = out["markdown"]
    assert "# Heading" in md and "**bold**" in md and "[link](https://example.org/x)" in md
    assert "copyright" not in md


def test_html_to_markdown_fallback():
    md = web.html_to_markdown("<html><body><script>x()</script><p>Hi <i>there</i></p></body></html>")
    assert "Hi" in md and "x()" not in md


def test_download(kc, settings, site, workspace):
    res = make_resolver(settings, kc)
    out = web.download_file(kc, res, site + "/bin", "sub/file.bin").data
    assert out["size"] == 200 and (workspace / "sub" / "file.bin").stat().st_size == 200
    with pytest.raises(Denied):
        web.download_file(kc, res, site + "/big", "big.bin")
    assert not (workspace / "big.bin").exists()
    with pytest.raises(ToolError):
        web.download_file(kc, res, site + "/missing", "m.bin")
    assert not [p for p in workspace.rglob(".mcp-tmp-*")]
