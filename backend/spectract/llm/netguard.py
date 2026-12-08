"""Outbound-request guard for user-supplied LLM endpoints (SSRF protection).

A custom OpenAI-compatible base URL is typed in by a user, so on a hosted deployment it must not reach the server's
own network: loopback, private ranges, link-local, cloud metadata services and other non-public addresses are
refused. The check runs twice:

* when the URL is saved (a clear error message in Settings), and
* again on every request, inside the HTTP transport, against the addresses the name resolves to at that moment.
  The connection then goes to exactly the address that was checked (the original host name stays in the Host
  header and in TLS SNI / certificate verification), so a DNS answer that changes between check and connect
  (DNS rebinding) cannot redirect the request.

Redirects are never followed. Only http and https are accepted.

On-prem / air-gapped installs talk to a model server on the local network: set SPECTRACT_ALLOW_PRIVATE_LLM_URLS=true
to allow private, loopback and link-local addresses. Cloud metadata endpoints, multicast and unspecified addresses
stay blocked even then.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import urlsplit

import httpx

ALLOW_PRIVATE_ENV = "SPECTRACT_ALLOW_PRIVATE_LLM_URLS"

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# Instance metadata services (AWS/GCP/Azure/OpenStack, AWS ECS task metadata, Alibaba, Oracle, AWS IPv6 IMDS).
METADATA_ADDRESSES = {ipaddress.ip_address(a) for a in (
    "169.254.169.254", "169.254.170.2", "169.254.170.23", "100.100.100.200", "192.0.0.192", "fd00:ec2::254",
)}
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class UnsafeURL(ValueError):
    """The URL or the address it resolves to is not allowed."""


def private_allowed() -> bool:
    """Read on every call so a running server and the tests see the current value."""
    return os.environ.get(ALLOW_PRIVATE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _embedded_ipv4(ip: IPAddress) -> ipaddress.IPv4Address | None:
    """IPv4 address carried inside an IPv6 one (::ffff:a.b.c.d, NAT64, 6to4); judged as the IPv4 it reaches."""
    if not isinstance(ip, ipaddress.IPv6Address):
        return None
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip.sixtofour is not None:
        return ip.sixtofour
    return None


def blocked_reason(ip: IPAddress, allow_private: bool | None = None) -> str | None:
    """Why this address may not be contacted, or None if it may."""
    allow = private_allowed() if allow_private is None else allow_private
    inner = _embedded_ipv4(ip)
    if inner is not None:
        reason = blocked_reason(inner, allow)
        return f"{reason} (embedded in {ip})" if reason else None
    if ip in METADATA_ADDRESSES:
        return "a cloud metadata address"
    if ip.is_unspecified:
        return "an unspecified address"
    if ip.is_multicast:
        return "a multicast address"
    if allow:
        return None
    if ip.is_loopback:
        return "a loopback address"
    if ip.is_link_local:
        return "a link-local address"
    if ip.is_private:
        return "a private address"
    if ip.is_reserved:
        return "a reserved address"
    if isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local:
        return "a site-local address"
    if not ip.is_global:
        return "a non-public address"
    return None


def resolve(host: str, port: int) -> list[IPAddress]:
    """All addresses a host name resolves to (an IP literal resolves to itself)."""
    try:
        return [ipaddress.ip_address(host.strip("[]"))]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeURL(f"cannot resolve host {host!r}: {exc}") from exc
    out: list[IPAddress] = []
    for info in infos:
        addr = ipaddress.ip_address(info[4][0].split("%")[0])
        if addr not in out:
            out.append(addr)
    if not out:
        raise UnsafeURL(f"host {host!r} has no addresses")
    return out


def check_host(host: str, port: int, allow_private: bool | None = None) -> list[IPAddress]:
    """Resolve and check every address; any blocked address rejects the host (no mixed public/private answers)."""
    if not host:
        raise UnsafeURL("the URL has no host")
    addresses = resolve(host, port)
    allow = private_allowed() if allow_private is None else allow_private
    for addr in addresses:
        reason = blocked_reason(addr, allow)
        if reason:
            hint = "" if allow else f" (on-prem installs: set {ALLOW_PRIVATE_ENV}=true)"
            raise UnsafeURL(f"{host} resolves to {addr}, {reason}; not allowed{hint}")
    return addresses


def check_url(url: str, allow_private: bool | None = None) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise UnsafeURL("only http and https URLs are allowed")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    check_host(parts.hostname or "", port, allow_private)


class GuardedTransport(httpx.HTTPTransport):
    """Checks the destination on every request and connects to the checked address only."""

    def __init__(self, allow_private: bool | None = None, **kwargs) -> None:
        super().__init__(**kwargs)
        self.allow_private = allow_private

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.scheme not in ("http", "https"):
            raise UnsafeURL("only http and https URLs are allowed")
        port = url.port or (443 if url.scheme == "https" else 80)
        address = check_host(url.host, port, self.allow_private)[0]
        if str(address) != url.host:
            # Pin the connection to the checked address. httpx already set the Host header from the original URL;
            # SNI and certificate verification keep using the host name.
            request.url = url.copy_with(host=str(address))
            if url.scheme == "https":
                request.extensions = {**request.extensions, "sni_hostname": url.host}
        return super().handle_request(request)


def guarded_client(timeout: float, headers: dict[str, str], allow_private: bool | None = None) -> httpx.Client:
    # trust_env=False: proxy variables would route around the transport; follow_redirects=False: a redirect could
    # point anywhere, so it is an error.
    return httpx.Client(timeout=timeout, headers=headers, transport=GuardedTransport(allow_private),
                        follow_redirects=False, trust_env=False)
