import httpx
import pytest

from nexus.tools.web import BlockedURL, check_url, fetch, html_to_text

PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731


@pytest.mark.parametrize("url,ips", [
    ("file:///etc/passwd", ["1.1.1.1"]),
    ("ftp://example.com/x", ["1.1.1.1"]),
    ("http://localhost/", ["127.0.0.1"]),
    ("http://127.0.0.1/", ["127.0.0.1"]),
    ("http://internal.example/", ["10.0.0.5"]),
    ("http://metadata.example/", ["169.254.169.254"]),
    ("http://v6.example/", ["::1"]),
    ("http://mixed.example/", ["93.184.216.34", "192.168.1.1"]),
    ("http://user:pass@example.com/", ["93.184.216.34"]),
    ("http://example.com:8080/", ["93.184.216.34"]),
])
def test_ssrf_targets_blocked(url, ips):
    with pytest.raises(BlockedURL):
        check_url(url, resolver=lambda h: ips)


def test_public_url_allowed():
    check_url("https://example.com/page", resolver=PUBLIC)


def test_redirect_to_private_address_blocked():
    def handler(request):
        if request.url.host == "example.com":
            return httpx.Response(302, headers={"location": "http://internal.example/admin"})
        return httpx.Response(200, text="secret")

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    resolver = lambda h: ["93.184.216.34"] if h == "example.com" else ["10.0.0.1"]  # noqa: E731
    with pytest.raises(BlockedURL):
        fetch("https://example.com/", client=client, resolver=resolver)


def test_html_is_reduced_to_text_and_scripts_dropped():
    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"},
                              text="<html><head><title>Hi</title><script>steal()</script></head><body><p>Hello</p><p>World</p></body></html>")

    out = fetch("https://example.com/", client=httpx.Client(transport=httpx.MockTransport(handler)), resolver=PUBLIC)
    assert out.title == "Hi" and "steal" not in out.text and "Hello" in out.text and "World" in out.text


def test_binary_content_rejected():
    from nexus.tools.base import ToolError

    def handler(request):
        return httpx.Response(200, headers={"content-type": "application/octet-stream"}, content=b"\x00\x01")

    with pytest.raises(ToolError, match="Unsupported content type"):
        fetch("https://example.com/", client=httpx.Client(transport=httpx.MockTransport(handler)), resolver=PUBLIC)


def test_html_to_text_handles_nesting():
    title, text = html_to_text("<div><style>x{}</style>A<br>B</div>")
    assert title is None and "A" in text and "B" in text and "x{}" not in text
