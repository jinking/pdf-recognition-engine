"""Validation helpers for remote URLs returned by document providers."""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.util.connection import create_connection

from .providers.base import ProviderError


class UnsafeProviderURL(ValueError):
    """Raised when a provider URL could address a local or non-public host."""


_BLOCKED_IP_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "64:ff9b::/96",  # Well-known NAT64 prefix.
        "64:ff9b:1::/48",  # Local-use NAT64 prefix.
        "2001::/32",  # Teredo.
        "2002::/16",  # 6to4.
        "::ffff:0:0/96",  # IPv4-mapped IPv6.
        "::/96",  # Deprecated IPv4-compatible IPv6.
        "::ffff:0:0:0/96",  # IPv4-translated IPv6.
    )
)
_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")


def _matches_network(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    return any(
        address.version == network.version and address in network for network in networks
    )


def _is_public_unicast_address(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    blocked_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
    allowed_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (),
) -> bool:
    # Loopback, link-local, unspecified and multicast targets are never acceptable,
    # even when the operator explicitly allows a range.
    if (
        address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or address.is_multicast
    ):
        return False
    if _matches_network(address, (*_BLOCKED_IP_NETWORKS, *blocked_networks)):
        return False
    if _matches_network(address, allowed_networks) and address in _FAKE_IP_NETWORK:
        # RFC 2544 benchmark addresses are used by local fake-IP resolvers. Keep
        # other private and reserved destinations blocked even when configured.
        return True
    return address.is_global and not address.is_reserved


def _resolve_public_https_url(
    value: str,
    *,
    blocked_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (),
    allowed_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (),
) -> tuple[str, tuple[str, ...]]:
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise UnsafeProviderURL("provider URL could not be parsed") from exc
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise UnsafeProviderURL("provider URL must use HTTPS and include a hostname")
    if parsed.username or parsed.password or parsed.fragment:
        raise UnsafeProviderURL("provider URL contains unsupported userinfo or fragment data")
    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise UnsafeProviderURL("provider URL has an invalid port") from exc

    try:
        literal = ipaddress.ip_address(parsed.hostname)
        addresses = [literal]
    except ValueError:
        try:
            records = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise UnsafeProviderURL("provider URL hostname could not be resolved") from exc
        try:
            addresses = [ipaddress.ip_address(record[4][0]) for record in records]
        except (ValueError, IndexError) as exc:
            raise UnsafeProviderURL("provider URL resolved to an invalid IP address") from exc
    effective_blocked = blocked_networks
    effective_allowed = allowed_networks
    public_addresses = [
        address
        for address in addresses
        if _is_public_unicast_address(address, effective_blocked, effective_allowed)
    ]
    if not public_addresses:
        raise UnsafeProviderURL(
            "provider URL must resolve to at least one public or explicitly allowed IP address"
        )
    return parsed.hostname, tuple(dict.fromkeys(address.compressed for address in public_addresses))


def validate_public_https_url(
    value: str,
    *,
    blocked_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (),
    allowed_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (),
) -> str:
    hostname, _ = _resolve_public_https_url(
        value, blocked_networks=blocked_networks, allowed_networks=allowed_networks
    )
    return hostname


_SAFE_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$")


def safe_url_path_segment(value: str, *, name: str = "path segment") -> str:
    """Validate a provider supplied identifier before it is placed in a URL path.

    Providers echo identifiers such as job ids back to the caller, and the
    engine then interpolates them into a follow-up URL.  Unchecked
    interpolation would let a provider steer the engine at a different path,
    query string or authority, so the identifier is restricted to an
    unambiguous path segment.
    """

    if not isinstance(value, str) or not _SAFE_PATH_SEGMENT.match(value):
        raise UnsafeProviderURL(f"provider {name} is not a safe URL path segment")
    return value


class _PinnedHTTPSConnection(HTTPSConnection):
    def __init__(self, *args, pinned_ips: tuple[str, ...], **kwargs):
        self.pinned_ips = pinned_ips
        super().__init__(*args, **kwargs)

    def _new_conn(self):
        last_error = None
        for pinned_ip in self.pinned_ips:
            try:
                return create_connection(
                    (pinned_ip, self.port),
                    self.timeout,
                    source_address=self.source_address,
                    socket_options=self.socket_options,
                )
            except OSError as exc:
                last_error = exc
        if last_error:
            raise last_error
        raise OSError("no validated provider addresses were available")


class _PinnedHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _PinnedHTTPSConnection


class _PinnedHTTPSAdapter(HTTPAdapter):
    def __init__(self, pinned_ips: tuple[str, ...]):
        self.pinned_ips = pinned_ips
        self._pinned_pools: list[_PinnedHTTPSConnectionPool] = []
        super().__init__(max_retries=0, pool_connections=1, pool_maxsize=1)

    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        if proxies:
            raise UnsafeProviderURL("provider URL requests cannot use an unverified proxy")
        parsed = urlsplit(request.url)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise UnsafeProviderURL("provider URL must use HTTPS and include a hostname")
        pool = _PinnedHTTPSConnectionPool(
            host=parsed.hostname,
            port=parsed.port or 443,
            pinned_ips=self.pinned_ips,
            maxsize=1,
            block=True,
        )
        self._pinned_pools.append(pool)
        return pool

    def close(self) -> None:
        for pool in self._pinned_pools:
            pool.close()
        self._pinned_pools.clear()
        super().close()


class _SessionBoundResponse:
    def __init__(self, response: requests.Response, session: requests.Session):
        self._response = response
        self._session = session
        self._closed = False

    def __getattr__(self, name):
        return getattr(self._response, name)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._response.close()
        finally:
            self._session.close()


def request_public_https(
    method: str,
    value: str,
    *,
    blocked_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (),
    allowed_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (),
    **kwargs,
) -> _SessionBoundResponse:
    """Make a direct HTTPS request to a DNS-validated, pinned public IP."""
    _, addresses = _resolve_public_https_url(
        value, blocked_networks=blocked_networks, allowed_networks=allowed_networks
    )
    session = requests.Session()
    session.trust_env = False
    adapter = _PinnedHTTPSAdapter(addresses)
    session.mount("https://", adapter)
    kwargs.setdefault("stream", True)
    kwargs.setdefault("allow_redirects", False)
    try:
        response = session.request(method, value, **kwargs)
    except Exception:
        session.close()
        raise
    return _SessionBoundResponse(response, session)


def read_limited_response(
    response: object,
    maximum_bytes: int,
    provider: str,
    *,
    retryable: bool = True,
) -> bytes:
    """Read a streamed HTTP response while enforcing a hard byte cap."""
    headers = getattr(response, "headers", {})
    content_length = headers.get("Content-Length") or headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > maximum_bytes:
                raise ProviderError(provider, "result_too_large", "Provider result exceeds the configured byte limit")
        except ValueError:
            pass

    iterator = getattr(response, "iter_content", None)
    if not callable(iterator):
        raise ProviderError(provider, "stream_unavailable", "Provider response did not support bounded streaming")
    payload = bytearray()
    try:
        for chunk in iterator(chunk_size=64 * 1024):
            if not chunk:
                continue
            if len(payload) + len(chunk) > maximum_bytes:
                raise ProviderError(provider, "result_too_large", "Provider result exceeds the configured byte limit")
            payload.extend(chunk)
    except requests.RequestException as exc:
        raise ProviderError(provider, "result_stream_error", "Provider result stream was interrupted", retryable) from exc
    return bytes(payload)
