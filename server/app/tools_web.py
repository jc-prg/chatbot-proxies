"""Web tools: fetch a URL as text or Markdown, download a URL into the workspace.

Safety: http/https only, host allow/deny lists per key, private/loopback/link-local addresses refused unless
ALLOW_PRIVATE_URLS, redirects followed manually (each hop re-checked), byte caps while streaming.
"""

from __future__ import annotations

import fnmatch
import ipaddress
import os
import socket
import tempfile
from typing import Iterator
from urllib.parse import urljoin, urlsplit

import httpx

from .keys import KeyContext
from .paths import TMP_PREFIX, Denied, Invalid, Resolver, ToolError
from .tools_fs import Result, _new_target

MAX_REDIRECTS = 5
TEXT_TYPES = ("text/", "application/json", "application/xml", "application/xhtml+xml", "application/javascript",
              "application/ld+json", "application/rss+xml", "application/atom+xml", "application/x-yaml",
              "application/yaml", "application/csv")


def _host_matches(host: str, patterns: list[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(fnmatch.fnmatchcase(host, p.lower()) for p in patterns)


def _ip_allowed(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
                or ip.is_unspecified)


def check_url(kc: KeyContext, url: str) -> str:
    """Validate a URL against scheme, the key's host lists and the private-address rule."""
    if not isinstance(url, str) or not url.strip():
        raise Invalid("url is required")
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise Denied("only http and https URLs are allowed")
    host = parts.hostname
    if not host:
        raise Invalid("url has no host")
    if parts.username or parts.password:
        raise Denied("credentials in URLs are not allowed")
    deny = kc.rights.get("url_deny") or []
    allow = kc.rights.get("url_allow") or []
    if deny and _host_matches(host, deny):
        raise Denied(f"host is denied for this key: {host}")
    if allow and not _host_matches(host, allow):
        raise Denied(f"host is not in the allow list of this key: {host}")
    if not kc.settings.allow_private_urls:
        try:
            infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80),
                                       type=socket.SOCK_STREAM)
        except socket.gaierror as e:
            raise ToolError(f"cannot resolve host {host}: {e.strerror}")
        for info in infos:
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
            if not _ip_allowed(ip):
                raise Denied(f"access to private or local addresses is not allowed: {host}")
    return url


class _Response:
    def __init__(self, url: str, status: int, content_type: str, chunks: Iterator[bytes], close):
        self.url, self.status, self.content_type, self.chunks, self.close = url, status, content_type, chunks, close


def _open(kc: KeyContext, url: str) -> _Response:
    """GET with manual redirect handling; caller must call .close()."""
    client = httpx.Client(timeout=kc.settings.fetch_timeout, follow_redirects=False,
                          headers={"User-Agent": kc.settings.user_agent})
    try:
        for _ in range(MAX_REDIRECTS + 1):
            url = check_url(kc, url)
            req = client.build_request("GET", url)
            resp = client.send(req, stream=True)
            if resp.is_redirect and resp.headers.get("location"):
                resp.close()
                url = urljoin(url, resp.headers["location"])
                continue

            def close(r=resp):
                r.close()
                client.close()
            return _Response(str(resp.url), resp.status_code,
                             resp.headers.get("content-type", "").split(";")[0].strip().lower(),
                             resp.iter_bytes(), close)
        raise ToolError(f"too many redirects (max {MAX_REDIRECTS})")
    except httpx.TimeoutException:
        client.close()
        raise ToolError(f"request timed out after {kc.settings.fetch_timeout}s")
    except httpx.HTTPError as e:
        client.close()
        raise ToolError(f"request failed: {e}")
    except BaseException:
        client.close()
        raise


def _read_capped(resp: _Response, cap: int) -> tuple[bytes, bool]:
    buf = bytearray()
    for chunk in resp.chunks:
        buf += chunk
        if len(buf) > cap:
            return bytes(buf[:cap]), True
    return bytes(buf), False


def _is_text(content_type: str) -> bool:
    return not content_type or content_type.startswith(TEXT_TYPES) or content_type.endswith(("+json", "+xml"))


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def fetch_url(kc: KeyContext, res: Resolver | None, url: str, max_bytes: int | None = None) -> Result:
    cap = min(max_bytes or kc.limit("max_read_bytes"), kc.limit("max_read_bytes"))
    resp = _open(kc, url)
    try:
        if not _is_text(resp.content_type):
            raise Invalid(f"content type {resp.content_type} is not text; use download_file")
        data, truncated = _read_capped(resp, cap)
    except httpx.HTTPError as e:
        raise ToolError(f"request failed: {e}")
    finally:
        resp.close()
    return Result({"url": resp.url, "status": resp.status, "content_type": resp.content_type,
                   "truncated": truncated, "content": _decode(data)}, len(data))


def html_to_markdown(html: str, url: str | None = None) -> str:
    md = None
    try:
        import trafilatura
        md = trafilatura.extract(html, url=url, output_format="markdown", include_links=True,
                                 include_tables=True, include_formatting=True, include_comments=False,
                                 favor_recall=True)
    except Exception:  # noqa: BLE001 - fall back to markdownify
        md = None
    if not md or not md.strip():
        from bs4 import BeautifulSoup
        from markdownify import markdownify
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "iframe", "svg", "nav", "footer", "header", "form"]):
            tag.decompose()
        body = soup.body or soup
        md = markdownify(str(body), heading_style="ATX")
    lines = [ln.rstrip() for ln in md.splitlines()]
    out, blank = [], 0
    for ln in lines:
        blank = blank + 1 if not ln else 0
        if blank <= 1:
            out.append(ln)
    return "\n".join(out).strip()


def fetch_url_markdown(kc: KeyContext, res: Resolver | None, url: str) -> Result:
    # HTML is much larger than its text: allow 5x the read limit for the raw page
    cap = kc.limit("max_read_bytes") * 5
    resp = _open(kc, url)
    try:
        if not _is_text(resp.content_type):
            raise Invalid(f"content type {resp.content_type} is not text; use download_file")
        data, truncated = _read_capped(resp, cap)
    except httpx.HTTPError as e:
        raise ToolError(f"request failed: {e}")
    finally:
        resp.close()
    text = _decode(data)
    if "html" in resp.content_type or text.lstrip()[:200].lower().startswith(("<!doctype html", "<html")):
        title = None
        try:
            from bs4 import BeautifulSoup
            t = BeautifulSoup(text, "html.parser").title
            title = t.get_text(strip=True) if t else None
        except Exception:  # noqa: BLE001
            pass
        md = html_to_markdown(text, resp.url)
    else:
        title, md = None, text
    limit = kc.limit("max_read_bytes")
    md_bytes = md.encode("utf-8")
    if len(md_bytes) > limit:
        md = md_bytes[:limit].decode("utf-8", errors="ignore")
        truncated = True
    return Result({"url": resp.url, "status": resp.status, "title": title, "truncated": truncated,
                   "markdown": md}, len(data))


def download_file(kc: KeyContext, res: Resolver, url: str, path: str, overwrite: bool = False) -> Result:
    target = _new_target(res, path, overwrite)
    cap = kc.limit("max_download_bytes")
    resp = _open(kc, url)
    if resp.status >= 400:
        resp.close()
        raise ToolError(f"server answered HTTP {resp.status}")
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=TMP_PREFIX)
    size = 0
    try:
        with os.fdopen(fd, "wb") as f:
            for chunk in resp.chunks:
                size += len(chunk)
                if size > cap:
                    raise Denied(f"download is larger than the limit of {cap} bytes")
                f.write(chunk)
        os.replace(tmp, target)
    except httpx.HTTPError as e:
        raise ToolError(f"download failed: {e}")
    finally:
        resp.close()
        if os.path.exists(tmp):
            os.unlink(tmp)
    return Result({"url": resp.url, "path": res.rel(target), "size": size, "content_type": resp.content_type,
                   "status": resp.status}, size)
