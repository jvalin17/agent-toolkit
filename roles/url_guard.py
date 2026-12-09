"""Fetch a web page only from a public address.

learn.py fetches whatever URL it is handed, and a URL can come from a prompt,
a README or a web page the agent read. Without a check, `http://169.254.169.254/`
(cloud credentials), `http://localhost:8080/admin` or a database on the local
network is fetched like any article and its contents saved and sent to a model.

Every hop is checked: the URL given, and each redirect it leads to.

Limit: the address is looked up here and again by the HTTP client, so a host
whose DNS answer changes between the two lookups is not caught.
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Any, Callable, List
from urllib.parse import urljoin, urlsplit

ALLOWED_SCHEMES = ("http", "https")
REDIRECT_CODES = (301, 302, 303, 307, 308)
MAX_REDIRECTS = 5


class BlockedUrl(ValueError):
    """The URL does not point at a public web address."""


def resolve_host(host: str) -> List[str]:
    """Every address the host name resolves to."""
    return sorted({info[4][0] for info in socket.getaddrinfo(host, None)})


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    # An IPv6 address can carry an IPv4 one inside it; that inner address is what is reached.
    inner = getattr(ip, "ipv4_mapped", None) or getattr(ip, "sixtofour", None)
    teredo = getattr(ip, "teredo", None)
    if teredo:
        return all(_is_public(str(part)) for part in teredo)
    ip = inner or ip
    # is_global alone lets multicast through on some Python versions.
    return ip.is_global and not (
        ip.is_multicast or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified
    )


def check_public_url(url: str, resolve: Callable[[str], List[str]] = resolve_host) -> None:
    """Raise BlockedUrl unless `url` is http(s) to a host whose every address is public."""
    parts = urlsplit(url)
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise BlockedUrl(f"Only http and https URLs are fetched (got: {url[:80]})")
    if parts.username is not None or parts.password is not None:
        raise BlockedUrl("A URL with a user name or password in it is not fetched")
    host = parts.hostname
    if not host:
        raise BlockedUrl(f"The URL has no host: {url[:80]}")
    try:
        addresses = resolve(host)
    except OSError as error:
        raise BlockedUrl(f"Could not look up {host}: {error}") from error
    if not addresses:
        raise BlockedUrl(f"{host} has no address")
    for address in addresses:
        try:
            public = _is_public(address)
        except ValueError:
            public = False
        if not public:
            raise BlockedUrl(
                f"{host} resolves to {address}, which is not a public address. "
                "Local, private and link-local addresses are not fetched."
            )


def fetch_public(url: str, get: Callable[..., Any], timeout: float,
                 resolve: Callable[[str], List[str]] = resolve_host) -> Any:
    """GET `url`, following redirects by hand so each hop is checked first."""
    for _ in range(MAX_REDIRECTS + 1):
        check_public_url(url, resolve)
        response = get(url, follow_redirects=False, timeout=timeout)
        if response.status_code not in REDIRECT_CODES:
            return response
        location = response.headers.get("location")
        if not location:
            return response
        url = urljoin(url, location)
    raise BlockedUrl(f"More than {MAX_REDIRECTS} redirects")
