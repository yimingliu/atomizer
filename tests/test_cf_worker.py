import json
import logging
import re
import runpy
import socket
from unittest import mock

import pytest
import requests

import app as atomizer_app
from lib.cf_worker import CFWorkerClient, CFWorkerError
from lib.html_atomizer import HTMLPage
from lib.image_proxy import ImageProxy

WORKER_URL = "https://worker.test"
TOKEN = "worker-secret-token"
IMAGE_HOST = "images.test"
IMAGE_URL = f"https://{IMAGE_HOST}/a.png"
PAGE_HTML = """
<html><head><title>Files</title></head><body>
  <li><a href="https://pages.test/1">Café</a><time datetime="2024-01-02T14:00:00Z"></time>
  <img src="https://images.test/a.png"></li>
</body></html>
"""
FEED_CONFIG = {
    "handling": "cf-worker",
    "uri": "https://pages.test/files/",
    "image_proxy_domains": [IMAGE_HOST],
    "USER_AGENT": "Reader/1.0",
    "entries": "//li",
    "title": "./a/text()",
    "link": "./a/@href",
    "date": "./time/@datetime",
    "image": "./img/@src",
}


def make_response(body="", status=200, content_type="text/html;charset=UTF-8", **headers):
    response = requests.Response()
    response.status_code = status
    response._content = body if isinstance(body, bytes) else body.encode("utf-8")
    response.headers.update({"Content-Type": content_type, **headers})
    response.encoding = requests.utils.get_encoding_from_headers(response.headers)
    return response


def worker_failure(reason, upstream_status=None):
    headers = {"X-Atomizer-Error": reason}
    if upstream_status:
        headers["X-Atomizer-Upstream-Status"] = str(upstream_status)
    return make_response(status=502, **headers)


@pytest.fixture
def http_get():
    with mock.patch("requests.get") as get:
        yield get


@pytest.fixture
def scraper():
    with mock.patch("cloudscraper.create_scraper") as create:
        yield create.return_value


@pytest.fixture
def add_feed(tmp_path, monkeypatch):
    """Serve only the feeds a test writes, with a configured Worker client."""
    monkeypatch.setattr(atomizer_app, "APP_CONFIG_FEEDS", str(tmp_path))
    worker = CFWorkerClient(WORKER_URL, TOKEN)
    monkeypatch.setattr(atomizer_app, "cf_worker", worker)
    monkeypatch.setattr(atomizer_app, "image_proxy", ImageProxy(worker))
    monkeypatch.setattr("socket.gethostbyname", lambda domain: "203.0.113.1")

    def add(**overrides):
        (tmp_path / "test.json").write_text(json.dumps({**FEED_CONFIG, **overrides}))
        atomizer_app.image_proxy.register_feeds(str(tmp_path))
    return add


@pytest.fixture
def client():
    return atomizer_app.app.test_client()


def test_client_sends_target_and_only_forwardable_headers(http_get):
    http_get.return_value = make_response("ok")
    CFWorkerClient(WORKER_URL + "/", TOKEN).fetch(
        "https://pages.test/files/?sort=new",
        headers={"User-Agent": "Reader/1.0", "Accept": "text/html", "Cookie": "a=b"},
        params={"page": 2, "q": "a b"})

    http_get.assert_called_once_with(f"{WORKER_URL}/fetch", timeout=15, allow_redirects=False, headers={
        "User-Agent": "Reader/1.0",
        "Accept": "text/html",
        "Authorization": f"Bearer {TOKEN}",
        "X-Atomizer-Source-URL": "https://pages.test/files/?sort=new&page=2&q=a+b",
    })


@pytest.mark.parametrize("result, reason, upstream_status", [
    (worker_failure("upstream_challenge", 403), "upstream_challenge", 403),
    (make_response(status=401), "worker_http_401", None),
    (make_response(status=302), "worker_http_302", None),
    (requests.ConnectionError("refused"), "worker_unreachable", None),
    (requests.exceptions.ChunkedEncodingError("cut off"), "worker_unreachable", None),
])
def test_client_failure_is_logged_without_the_token(http_get, caplog, result, reason, upstream_status):
    http_get.side_effect = [result]
    with pytest.raises(CFWorkerError) as error:
        CFWorkerClient(WORKER_URL, TOKEN).fetch("https://pages.test/")

    assert (error.value.reason, error.value.upstream_status) == (reason, upstream_status)
    assert "https://pages.test/" in caplog.text
    assert TOKEN not in caplog.text


@pytest.mark.parametrize("url, token", [(None, None), (WORKER_URL, None), (None, TOKEN)])
def test_client_without_config_makes_no_request(http_get, caplog, url, token):
    with pytest.raises(CFWorkerError, match="not_configured"):
        CFWorkerClient(url, token).fetch("https://pages.test/")
    http_get.assert_not_called()
    assert "instance/config.py" in caplog.text


def test_feed_through_worker(add_feed, client, http_get):
    add_feed()
    http_get.return_value = make_response(PAGE_HTML)
    response = client.get("/feeds/test")

    assert response.status_code == 200
    assert "Café" in response.text
    assert f"/imageproxy?uri={IMAGE_URL}" in response.text
    assert http_get.call_args.args == (f"{WORKER_URL}/fetch",)


def test_feed_reports_worker_failure(add_feed, client, http_get):
    add_feed()
    http_get.return_value = worker_failure("upstream_challenge", 403)
    response = client.get("/feeds/test")
    assert response.status_code == 502
    assert "upstream_challenge" in response.text


def test_feed_reports_missing_config(add_feed, client, http_get, monkeypatch):
    add_feed()
    monkeypatch.setattr(atomizer_app, "cf_worker", CFWorkerClient())
    response = client.get("/feeds/test")
    assert response.status_code == 502
    assert "not_configured" in response.text
    http_get.assert_not_called()


def test_feed_keeps_the_uri_that_worked(add_feed, client, http_get, caplog):
    add_feed(uri=["https://pages.test/a/", "https://pages.test/b/"])
    http_get.side_effect = [worker_failure("upstream_challenge", 403), make_response(PAGE_HTML)]
    assert client.get("/feeds/test").status_code == 200
    assert "https://pages.test/a/" in caplog.text


@pytest.mark.parametrize("uris", [
    ["pages.test/a/", "https://pages.test/b/"],
    ["https://pages.test/b/", "pages.test/a/"],
])
def test_feed_survives_a_malformed_uri(add_feed, client, http_get, uris):
    add_feed(uri=uris)
    http_get.return_value = make_response(PAGE_HTML)
    assert client.get("/feeds/test").status_code == 200


def test_image_query_string_survives_the_round_trip(add_feed, client, http_get):
    add_feed()
    image = f"{IMAGE_URL}?v=1&w=300&name=a%20b"
    http_get.return_value = make_response(PAGE_HTML.replace(IMAGE_URL, image.replace("&", "&amp;")))
    feed = client.get("/feeds/test").text
    http_get.return_value = make_response(b"\x89PNG", content_type="image/png")
    client.get(re.search(r"/imageproxy\?[^']+", feed).group())
    assert http_get.call_args.kwargs["headers"]["X-Atomizer-Source-URL"] == image


def test_missing_feed_directory_registers_nothing(tmp_path):
    proxy = ImageProxy(CFWorkerClient())
    proxy.register_feeds(str(tmp_path / "missing"))
    assert proxy.allowed_domains == set()


@pytest.mark.parametrize("body", ["<html>", "{}", "[]", '{"purged": false}'])
def test_unconfirmed_purge_is_a_failure(body):
    with mock.patch("requests.post", return_value=make_response(body)):
        with pytest.raises(CFWorkerError, match="purge_not_confirmed"):
            CFWorkerClient(WORKER_URL, TOKEN).purge_images()


def test_worker_failure_stops_pagination(http_get):
    http_get.return_value = worker_failure("upstream_challenge", 403)
    config = {**FEED_CONFIG, "offset_param": "start", "per_page": 10}
    assert HTMLPage(config, cf_worker=CFWorkerClient(WORKER_URL, TOKEN)).fetch() == []
    http_get.assert_called_once()


def test_direct_feed_does_not_use_worker(add_feed, client, http_get):
    add_feed(handling=None)
    http_get.return_value = make_response(PAGE_HTML)
    assert client.get("/feeds/test").status_code == 200
    http_get.assert_called_once_with(FEED_CONFIG["uri"], headers={"User-Agent": "Reader/1.0"}, params={}, timeout=120)


def test_cloudscraper_feed_does_not_use_worker(add_feed, client, http_get, scraper):
    add_feed(handling="cloudflare")
    scraper.get.return_value = make_response(PAGE_HTML)
    assert client.get("/feeds/test").status_code == 200
    http_get.assert_not_called()


def test_skipped_page_is_logged(http_get, caplog):
    http_get.return_value = make_response(status=503)
    with caplog.at_level(logging.WARNING):
        assert HTMLPage({**FEED_CONFIG, "handling": None}).fetch() == []
    assert "HTTP status 503" in caplog.text


@pytest.mark.parametrize("path, message", [
    ("/feeds/missing", "Feed config not found"),
    ("/feeds/test", "No entries found"),
])
def test_missing_or_empty_feed_is_404(add_feed, client, http_get, path, message):
    add_feed(handling=None)
    http_get.return_value = make_response("<html></html>")
    response = client.get(path)
    assert response.status_code == 404
    assert message in response.text


def test_image_through_worker(add_feed, client, http_get, scraper):
    add_feed()
    http_get.return_value = make_response(b"\x89PNG", content_type="image/png")
    response = client.get("/imageproxy", query_string={"uri": IMAGE_URL}, headers={"User-Agent": "Feeds/2"})

    assert (response.status_code, response.data, response.mimetype) == (200, b"\x89PNG", "image/png")
    assert (response.cache_control.max_age, response.cache_control.no_cache) == (86400, None)
    assert http_get.call_args.args == (f"{WORKER_URL}/image",)
    sent = http_get.call_args.kwargs["headers"]
    assert sent["X-Atomizer-Source-URL"] == IMAGE_URL
    assert sent["User-Agent"] == "Feeds/2"
    scraper.get.assert_not_called()


@pytest.mark.parametrize("failure, status", [
    (worker_failure("upstream_challenge", 403), 502),
    (worker_failure("upstream_http_error", 404), 404),
    (worker_failure("upstream_http_error", 410), 410),
    (worker_failure("upstream_http_error", 520), 502),
    (worker_failure("upstream_too_large", 200), 413),
    (requests.Timeout("slow"), 502),
])
def test_image_worker_failure(add_feed, client, http_get, failure, status):
    add_feed()
    http_get.side_effect = [failure]
    response = client.get("/imageproxy", query_string={"uri": IMAGE_URL})
    assert response.status_code == status
    assert response.cache_control.max_age is None


def test_non_image_is_not_cached_by_browsers(add_feed, client, http_get):
    add_feed()
    http_get.return_value = make_response("<html></html>")
    response = client.get("/imageproxy", query_string={"uri": IMAGE_URL})
    assert response.cache_control.max_age is None


def test_purge_images():
    results = [make_response('{"purged": true}'), worker_failure("purge_failed")]
    with mock.patch("requests.post", side_effect=results) as post:
        worker = CFWorkerClient(WORKER_URL, TOKEN)
        worker.purge_images()
        post.assert_called_once_with(f"{WORKER_URL}/purge", headers={"Authorization": f"Bearer {TOKEN}"},
                                     timeout=15, allow_redirects=False)
        with pytest.raises(CFWorkerError, match="purge_failed"):
            worker.purge_images()


def test_image_whitelist_applies_before_worker(add_feed, client, http_get):
    add_feed()
    assert client.get("/imageproxy", query_string={"uri": "https://pages.test/a.png"}).status_code == 403
    http_get.assert_not_called()


def test_image_for_other_feeds_uses_cloudscraper(add_feed, client, http_get, scraper):
    add_feed(handling="cloudflare")
    scraper.get.return_value = make_response(b"\x89PNG", content_type="image/png")
    assert client.get("/imageproxy", query_string={"uri": IMAGE_URL}).status_code == 200
    http_get.assert_not_called()
    assert scraper.get.call_args.kwargs["headers"]["Referer"] == f"https://{IMAGE_HOST}"


@pytest.mark.parametrize("headers, status, expected", [
    ({"Content-Length": str(ImageProxy.MAX_IMAGE_SIZE + 1)}, 200, 413),
    ({}, 404, 404),
])
def test_direct_image_failure(add_feed, client, scraper, headers, status, expected):
    add_feed(handling=None)
    scraper.get.return_value = make_response(b"x", status=status, content_type="image/png", **headers)
    assert client.get("/imageproxy", query_string={"uri": IMAGE_URL}).status_code == expected


@pytest.mark.parametrize("ip_address", ["10.0.0.1", "192.168.1.1", "127.0.0.1"])
def test_image_host_on_a_private_address_is_refused(add_feed, client, http_get, scraper, monkeypatch, ip_address):
    add_feed()
    monkeypatch.setattr("socket.gethostbyname", lambda domain: ip_address)
    assert client.get("/imageproxy", query_string={"uri": IMAGE_URL}).status_code == 403
    http_get.assert_not_called()
    scraper.get.assert_not_called()


def test_image_host_that_does_not_resolve_is_refused(add_feed, client, http_get, monkeypatch):
    add_feed()
    monkeypatch.setattr("socket.gethostbyname", mock.Mock(side_effect=socket.gaierror))
    assert client.get("/imageproxy", query_string={"uri": IMAGE_URL}).status_code == 403
    http_get.assert_not_called()


def test_image_hosts_are_registered_at_startup():
    """Readers request stored image links after a restart, before any feed has been fetched."""
    with mock.patch.object(ImageProxy, "register_feeds") as register_feeds:
        runpy.run_path(atomizer_app.__file__)
    register_feeds.assert_called_once_with(atomizer_app.APP_CONFIG_FEEDS)
