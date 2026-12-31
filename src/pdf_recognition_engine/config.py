"""Environment-backed settings and safe provider configuration errors."""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


class ConfigurationError(RuntimeError):
    """Raised when a provider cannot be configured without guessing values."""

    def __init__(self, provider: str, missing: tuple[str, ...], message: str | None = None):
        self.provider = provider
        self.missing = missing
        summary = message or f"{provider} configuration is incomplete: {', '.join(missing)}"
        super().__init__(summary)


@dataclass(frozen=True)
class Settings:
    paddle_access_token: str | None = field(default=None, repr=False)
    paddle_job_url: str = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
    paddle_auth_scheme: str = "bearer"
    paddle_text_model: str = "PP-OCRv6"
    paddle_structure_model: str = "PP-StructureV3"
    paddle_vl_model: str = "PaddleOCR-VL-1.8"
    mineru_api_key: str | None = field(default=None, repr=False)
    mineru_endpoint: str | None = "https://mineru.net/api/v4"
    mineru_mode: str = "vlm"
    render_dpi: int = 200
    output_dir: Path = Path("output")
    cache_dir: Path = Path(".cache")
    request_timeout: float = 120.0
    poll_timeout: float = 1800.0
    max_provider_retries: int = 2
    retry_backoff_seconds: float = 1.0
    min_request_interval_seconds: float = 0.2
    max_provider_concurrency: int = 1
    max_result_bytes: int = 256 * 1024 * 1024
    blocked_provider_ip_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    allowed_provider_ip_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        if environ is None:
            merged_env = _read_dotenv(Path.cwd() / ".env")
            merged_env.update(os.environ)
            env: Mapping[str, str] = merged_env
        else:
            env = environ
        return cls(
            paddle_access_token=_optional(env, "PADDLEOCR_ACCESS_TOKEN"),
            paddle_job_url=env.get(
                "PADDLEOCR_JOB_URL",
                "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs",
            ),
            paddle_auth_scheme=env.get("PADDLEOCR_AUTH_SCHEME", "bearer"),
            paddle_text_model=env.get("PADDLEOCR_TEXT_MODEL", "PP-OCRv6"),
            paddle_structure_model=env.get("PADDLEOCR_STRUCTURE_MODEL", "PP-StructureV3"),
            paddle_vl_model=env.get("PADDLEOCR_VL_MODEL", "PaddleOCR-VL-1.8"),
            mineru_api_key=_optional(env, "MINERU_API_KEY"),
            mineru_endpoint=_optional(env, "MINERU_ENDPOINT") or "https://mineru.net/api/v4",
            mineru_mode=env.get("MINERU_MODE", "vlm"),
            render_dpi=_positive_int(env, "PDF_ENGINE_RENDER_DPI", 200),
            output_dir=Path(env.get("PDF_ENGINE_OUTPUT_DIR", "output")),
            cache_dir=Path(env.get("PDF_ENGINE_CACHE_DIR", ".cache")),
            request_timeout=_positive_float(env, "PDF_ENGINE_REQUEST_TIMEOUT", 120.0),
            poll_timeout=_positive_float(env, "PDF_ENGINE_POLL_TIMEOUT", 1800.0),
            max_provider_retries=_positive_int(env, "PDF_ENGINE_MAX_PROVIDER_ATTEMPTS", 2),
            retry_backoff_seconds=_positive_float(env, "PDF_ENGINE_RETRY_BACKOFF_SECONDS", 1.0),
            min_request_interval_seconds=_nonnegative_float(
                env, "PDF_ENGINE_MIN_REQUEST_INTERVAL_SECONDS", 0.2
            ),
            max_provider_concurrency=_positive_int(env, "PDF_ENGINE_MAX_PROVIDER_CONCURRENCY", 1),
            max_result_bytes=_positive_int(env, "PDF_ENGINE_MAX_RESULT_BYTES", 256 * 1024 * 1024),
            blocked_provider_ip_networks=_ip_networks(
                env, "PDF_ENGINE_BLOCKED_IP_NETWORKS"
            ),
            allowed_provider_ip_networks=_ip_networks(
                env, "PDF_ENGINE_ALLOWED_PROVIDER_IP_NETWORKS"
            ),
        )

    def require_paddle(self) -> None:
        missing = []
        if not self.paddle_access_token:
            missing.append("PADDLEOCR_ACCESS_TOKEN")
        if not self.paddle_text_model:
            missing.append("PADDLEOCR_TEXT_MODEL")
        if not self.paddle_structure_model:
            missing.append("PADDLEOCR_STRUCTURE_MODEL")
        if missing:
            raise ConfigurationError("PaddleOCR", tuple(missing))

    def require_mineru(self) -> None:
        missing = []
        if not self.mineru_endpoint:
            missing.append("MINERU_ENDPOINT (account-specific API host)")
        if not self.mineru_api_key:
            missing.append("MINERU_API_KEY")
        if missing:
            raise ConfigurationError("MinerU", tuple(missing))


def _ip_networks(
    env: Mapping[str, str], name: str
) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    raw = env.get(name, "")
    networks = []
    for value in raw.split(","):
        value = value.strip()
        if not value:
            continue
        try:
            networks.append(ipaddress.ip_network(value, strict=False))
        except ValueError as exc:
            raise ConfigurationError("engine", (name,), f"{name} contains an invalid CIDR") from exc
    return tuple(networks)


def _optional(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name, "").strip()
    return value or None


def _read_dotenv(path: Path) -> dict[str, str]:
    """Read simple KEY=VALUE entries without evaluating shell expressions."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ConfigurationError("engine", (".env",), "Could not read the local environment file") from exc
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, separator, raw_value = line.partition("=")
        name = name.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            continue
        raw_value = raw_value.strip()
        if raw_value[:1] in {"'", '"'}:
            quote = raw_value[0]
            closing = raw_value.find(quote, 1)
            value = raw_value[1:closing] if closing > 0 else raw_value[1:]
        else:
            comment = re.search(r"\s+#", raw_value)
            value = raw_value[:comment.start()].rstrip() if comment else raw_value
        values[name] = value.strip()
    return values


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    try:
        value = int(env.get(name, default))
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("engine", (name,), f"{name} must be a positive integer") from exc
    if value < 1:
        raise ConfigurationError("engine", (name,), f"{name} must be a positive integer")
    return value


def _positive_float(env: Mapping[str, str], name: str, default: float) -> float:
    try:
        value = float(env.get(name, default))
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("engine", (name,), f"{name} must be positive") from exc
    if value <= 0:
        raise ConfigurationError("engine", (name,), f"{name} must be positive")
    return value


def _nonnegative_float(env: Mapping[str, str], name: str, default: float) -> float:
    try:
        value = float(env.get(name, default))
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("engine", (name,), f"{name} must be non-negative") from exc
    if value < 0:
        raise ConfigurationError("engine", (name,), f"{name} must be non-negative")
    return value
