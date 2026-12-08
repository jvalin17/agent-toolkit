"""url_guard — learn.py fetches public web pages and nothing else."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "roles"))

import learn
import url_guard
from url_guard import BlockedUrl, _is_public, check_public_url, fetch_public, resolve_host

PUBLIC = "93.184.216.34"


def _resolves_to(*addresses):
    return lambda host: list(addresses)


class _Response:
    def __init__(self, status_code=200, location=None, text="<p>Retry budgets</p>"):
        self.status_code = status_code
        self.headers = {"location": location} if location else {}
        self.text = text
        self.content = text.encode()


class TestCheckPublicUrl:
    def test_a_public_https_page_is_allowed(self):
        check_public_url("https://martinfowler.com/articles/retry.html", _resolves_to(PUBLIC))

    @pytest.mark.parametrize("address", [
        "127.0.0.1", "10.0.4.17", "172.16.9.1", "192.168.1.20", "169.254.169.254", "0.0.0.0", "100.64.0.1",
        "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "::ffff:10.0.0.5", "224.0.0.1", "fe80::1%en0",
    ])
    def test_a_host_that_resolves_to_a_non_public_address_is_refused(self, address):
        with pytest.raises(BlockedUrl, match="not a public address"):
            check_public_url("https://articles.example.org/retry", _resolves_to(address))

    @pytest.mark.parametrize("address", ["2002:a9fe:a9fe::", "2002:7f00:1::1", "2001:0:4136:e378:8000:63bf:f5ff:fffe"])
    def test_an_ipv6_address_that_wraps_a_non_public_ipv4_one_is_refused(self, address):
        """6to4 and Teredo carry an IPv4 address inside them (the last one carries 10.0.0.1)."""
        with pytest.raises(BlockedUrl):
            check_public_url("https://articles.example.org/retry", _resolves_to(address))

    def test_one_private_address_among_public_ones_is_enough_to_refuse(self):
        with pytest.raises(BlockedUrl):
            check_public_url("https://articles.example.org/retry", _resolves_to(PUBLIC, "10.0.0.5"))

    @pytest.mark.parametrize("url", [
        "http://127.0.0.1:8080/admin", "http://[::1]/", "http://169.254.169.254/latest/meta-data/",
        "http://localhost/", "http://2130706433/", "http://0x7f.1/",
    ])
    def test_a_local_address_written_in_the_url_is_refused_with_the_real_resolver(self, url):
        with pytest.raises(BlockedUrl):
            check_public_url(url)

    @pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.org/x", "gopher://example.org/", "example.org/x", ""])
    def test_anything_but_http_and_https_is_refused(self, url):
        with pytest.raises(BlockedUrl, match="Only http and https"):
            check_public_url(url, _resolves_to(PUBLIC))

    def test_a_url_carrying_a_password_is_refused(self):
        with pytest.raises(BlockedUrl, match="user name or password"):
            check_public_url("https://ana:hunter2@example.org/", _resolves_to(PUBLIC))

    def test_a_host_that_cannot_be_looked_up_is_refused(self):
        def fails(host):
            raise OSError("no such host")

        with pytest.raises(BlockedUrl, match="Could not look up"):
            check_public_url("https://no-such-host.example/", fails)

    def test_a_host_with_no_address_is_refused(self):
        with pytest.raises(BlockedUrl):
            check_public_url("https://example.org/", _resolves_to())


class TestFetchPublic:
    def test_a_redirect_to_a_private_address_is_refused_before_it_is_fetched(self):
        asked = []

        def get(url, **kwargs):
            asked.append((url, kwargs["follow_redirects"]))
            return _Response(302, "http://169.254.169.254/latest/meta-data/")

        def resolve(host):
            return ["169.254.169.254"] if host.startswith("169.") else [PUBLIC]

        with pytest.raises(BlockedUrl):
            fetch_public("https://articles.example.org/retry", get, 30, resolve)
        assert asked == [("https://articles.example.org/retry", False)]

    def test_a_public_redirect_is_followed_including_a_relative_one(self):
        pages = {"https://example.org/a": _Response(301, "/b"), "https://example.org/b": _Response(200)}

        response = fetch_public("https://example.org/a", lambda url, **_: pages[url], 30, _resolves_to(PUBLIC))

        assert response.text == "<p>Retry budgets</p>"

    def test_a_redirect_loop_ends(self):
        with pytest.raises(BlockedUrl, match="redirects"):
            fetch_public("https://example.org/a", lambda url, **_: _Response(302, "/a"), 30, _resolves_to(PUBLIC))


class TestLearnUsesTheGuard:
    @pytest.mark.parametrize("source_type", ["url", "paper"])
    def test_learn_does_not_fetch_a_private_address(self, tmp_path, source_type):
        with patch.object(learn, "httpx") as httpx, patch.object(url_guard, "resolve_host", _resolves_to("10.0.0.5")):
            with pytest.raises(BlockedUrl):
                learn.fetch(source_type, "http://intranet.example/wiki", tmp_path)
        httpx.get.assert_not_called()
        assert list(tmp_path.iterdir()) == []

    def test_learn_does_not_clone_from_a_private_address(self, tmp_path):
        with patch.object(learn.subprocess, "run") as run, patch.object(url_guard, "resolve_host", _resolves_to("192.168.1.20")):
            with pytest.raises(BlockedUrl):
                learn.fetch("repo", "https://git.intranet.example/team/app.git", tmp_path)
        run.assert_not_called()

    def test_git_is_told_not_to_follow_redirects_when_cloning(self, tmp_path):
        with patch.object(learn.subprocess, "run") as run, patch.object(url_guard, "resolve_host", _resolves_to(PUBLIC)):
            learn.fetch("repo", "https://github.com/acme/retry-lib", tmp_path)
        command = run.call_args.args[0]
        assert command[:3] == ["git", "-c", "http.followRedirects=false"] and "clone" in command

    def test_learn_still_fetches_a_public_article(self, tmp_path):
        with patch.object(learn, "httpx") as httpx, patch.object(url_guard, "resolve_host", _resolves_to(PUBLIC)):
            httpx.get.return_value = _Response(200)
            result = learn.fetch("url", "https://martinfowler.com/articles/retry.html", tmp_path)
        assert "Retry budgets" in result.path.read_text()
        assert httpx.get.call_args.kwargs["follow_redirects"] is False


class TestEachFunctionByName:
    def test_resolve_host_gives_every_address_once(self):
        answers = [(2, 1, 6, "", ("93.184.216.34", 0)), (2, 2, 17, "", ("93.184.216.34", 0)),
                   (30, 1, 6, "", ("2606:2800:220:1:248:1893:25c8:1946", 0, 0, 0))]
        with patch.object(url_guard.socket, "getaddrinfo", return_value=answers):
            assert resolve_host("example.org") == ["2606:2800:220:1:248:1893:25c8:1946", "93.184.216.34"]

    def test_resolve_host_reads_a_numeric_host_without_the_network(self):
        assert resolve_host("127.0.0.1") == ["127.0.0.1"]

    @pytest.mark.parametrize("address, public", [
        ("93.184.216.34", True), ("2606:2800:220:1:248:1893:25c8:1946", True),
        ("10.1.2.3", False), ("::ffff:192.168.0.1", False), ("2002:0a00:0001::", False), ("224.0.0.251", False),
    ])
    def test_is_public_tells_public_addresses_from_the_rest(self, address, public):
        assert _is_public(address) is public

    def test_check_public_url_returns_nothing_for_a_public_page(self):
        assert check_public_url("http://example.org:8080/a?b=c", _resolves_to(PUBLIC)) is None

    def test_fetch_public_passes_the_timeout_and_never_lets_the_client_follow_redirects(self):
        seen = {}

        def get(url, **kwargs):
            seen.update(kwargs, url=url)
            return _Response(200)

        fetch_public("https://example.org/a", get, 12, _resolves_to(PUBLIC))

        assert seen == {"url": "https://example.org/a", "follow_redirects": False, "timeout": 12}
