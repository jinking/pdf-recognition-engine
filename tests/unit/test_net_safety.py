from __future__ import annotations

import ipaddress

import pytest
import requests

from pdf_recognition_engine.net_safety import (
    UnsafeProviderURL,
    _PinnedHTTPSConnectionPool,
    _resolve_public_https_url,
    read_limited_response,
    request_public_https,
    validate_public_https_url,
)
from pdf_recognition_engine.providers.base import ProviderError


def test_provider_url_rejects_private_or_non_https_destinations() -> None:
    with pytest.raises(UnsafeProviderURL):
        validate_public_https_url("http://93.184.216.34/file")
    with pytest.raises(UnsafeProviderURL):
        validate_public_https_url("https://127.0.0.1/file")


def test_provider_hostname_pins_only_public_results_from_mixed_dns(monkeypatch) -> None:
    monkeypatch.setattr(
        "pdf_recognition_engine.net_safety.socket.getaddrinfo",
        lambda host, port, type: [
            (None, None, None, None, ("93.184.216.34", port)),
            (None, None, None, None, ("10.0.0.2", port)),
            (None, None, None, None, ("224.0.0.1", port)),
            (None, None, None, None, ("64:ff9b::c0a8:0102", port, 0, 0)),
            (None, None, None, None, ("::c0a8:0102", port, 0, 0)),
            (None, None, None, None, ("::ffff:0:0:c0a8:0102", port, 0, 0)),
        ],
    )
    host, addresses = _resolve_public_https_url("https://provider.example/result")

    assert host == "provider.example"
    assert addresses == ("93.184.216.34",)


def test_provider_hostname_with_no_public_dns_results_is_rejected(monkeypatch) -> None:
    monkeypatch.setattr(
        "pdf_recognition_engine.net_safety.socket.getaddrinfo",
        lambda host, port, type: [(None, None, None, None, ("10.0.0.2", port))],
    )
    with pytest.raises(UnsafeProviderURL):
        validate_public_https_url("https://provider.example/result")


def test_blocked_ip_network_is_rejected_when_passed_from_settings(monkeypatch) -> None:
    monkeypatch.setattr(
        "pdf_recognition_engine.net_safety.socket.getaddrinfo",
        lambda host, port, type: [(None, None, None, None, ("93.184.216.34", port))],
    )
    with pytest.raises(UnsafeProviderURL):
        validate_public_https_url(
            "https://provider.example/result",
            blocked_networks=(ipaddress.ip_network("93.184.216.0/24"),),
        )


def test_allowed_provider_ip_network_accepts_a_local_fake_ip_range(monkeypatch) -> None:
    monkeypatch.setattr(
        "pdf_recognition_engine.net_safety.socket.getaddrinfo",
        lambda host, port, type: [(None, None, None, None, ("198.18.0.32", port))],
    )
    host, addresses = _resolve_public_https_url(
        "https://provider.example/result",
        allowed_networks=(ipaddress.ip_network("198.18.0.0/15"),),
    )

    assert host == "provider.example"
    assert addresses == ("198.18.0.32",)


def test_loopback_is_rejected_even_when_the_range_is_allowed(monkeypatch) -> None:
    monkeypatch.setattr(
        "pdf_recognition_engine.net_safety.socket.getaddrinfo",
        lambda host, port, type: [(None, None, None, None, ("127.0.0.1", port))],
    )
    with pytest.raises(UnsafeProviderURL):
        validate_public_https_url(
            "https://provider.example/result",
            allowed_networks=(ipaddress.ip_network("127.0.0.0/8"),),
        )


def test_nat64_prefix_stays_blocked_when_another_range_is_allowed(monkeypatch) -> None:
    monkeypatch.setattr(
        "pdf_recognition_engine.net_safety.socket.getaddrinfo",
        lambda host, port, type: [(None, None, None, None, ("64:ff9b::c0a8:0102", port, 0, 0))],
    )
    with pytest.raises(UnsafeProviderURL):
        validate_public_https_url(
            "https://provider.example/result",
            allowed_networks=(ipaddress.ip_network("198.18.0.0/15"),),
        )


def test_network_policy_is_not_read_from_process_environment(monkeypatch) -> None:
    monkeypatch.setattr(
        "pdf_recognition_engine.net_safety.socket.getaddrinfo",
        lambda host, port, type: [(None, None, None, None, ("198.18.0.32", port))],
    )
    monkeypatch.setenv("PDF_ENGINE_ALLOWED_PROVIDER_IP_NETWORKS", "198.18.0.0/15")

    with pytest.raises(UnsafeProviderURL):
        validate_public_https_url("https://provider.example/result")


def test_allowlist_does_not_open_rfc1918_destinations(monkeypatch) -> None:
    monkeypatch.setattr(
        "pdf_recognition_engine.net_safety.socket.getaddrinfo",
        lambda host, port, type: [(None, None, None, None, ("10.0.0.8", port))],
    )

    with pytest.raises(UnsafeProviderURL):
        validate_public_https_url(
            "https://provider.example/result",
            allowed_networks=(ipaddress.ip_network("10.0.0.0/8"),),
        )


def test_pinned_https_connection_uses_the_validated_address(monkeypatch) -> None:
    connected = []

    def connect(address, timeout, source_address=None, socket_options=None):
        connected.append(address)
        if address[0] == "2001:4860:4860::8888":
            raise OSError("no IPv6 route")
        return object()

    monkeypatch.setattr(
        "pdf_recognition_engine.net_safety.create_connection",
        connect,
    )
    pool = _PinnedHTTPSConnectionPool(
        host="provider.example",
        port=443,
        pinned_ips=("2001:4860:4860::8888", "93.184.216.34"),
    )
    connection = pool._new_conn()

    connection._new_conn()

    assert connection.host == "provider.example"
    assert connected == [("2001:4860:4860::8888", 443), ("93.184.216.34", 443)]
    pool.close()


def test_public_https_request_binds_the_session_to_its_pinned_adapter(monkeypatch) -> None:
    sessions = []

    class Response:
        closed = False

        def close(self):
            self.closed = True

    class Session:
        def __init__(self):
            self.trust_env = True
            self.mounted = {}
            self.closed = False
            self.response = Response()
            sessions.append(self)

        def mount(self, prefix, adapter):
            self.mounted[prefix] = adapter

        def request(self, method, url, **kwargs):
            self.request_args = (method, url, kwargs)
            return self.response

        def close(self):
            self.closed = True

    monkeypatch.setattr("pdf_recognition_engine.net_safety.requests.Session", Session)
    monkeypatch.setattr(
        "pdf_recognition_engine.net_safety.socket.getaddrinfo",
        lambda host, port, type: [(None, None, None, None, ("93.184.216.34", port))],
    )

    response = request_public_https("GET", "https://provider.example/result")

    assert sessions[0].trust_env is False
    assert sessions[0].mounted["https://"].pinned_ips == ("93.184.216.34",)
    assert sessions[0].request_args[2]["stream"] is True
    assert sessions[0].request_args[2]["allow_redirects"] is False
    response.close()
    assert sessions[0].response.closed is True
    assert sessions[0].closed is True


def test_limited_stream_rejects_oversized_payload() -> None:
    class Response:
        headers = {}

        def iter_content(self, chunk_size):
            yield b"1234"
            yield b"5678"

    with pytest.raises(ProviderError, match="byte limit"):
        read_limited_response(Response(), 6, "test")


def test_limited_stream_error_uses_the_callers_retry_policy() -> None:
    class Response:
        headers = {}

        def iter_content(self, chunk_size):
            yield b"partial"
            raise requests.ConnectionError("stream interrupted")

    with pytest.raises(ProviderError) as safe_to_retry:
        read_limited_response(Response(), 64, "test", retryable=True)
    with pytest.raises(ProviderError) as unsafe_to_retry:
        read_limited_response(Response(), 64, "test", retryable=False)

    assert safe_to_retry.value.retryable is True
    assert unsafe_to_retry.value.retryable is False
