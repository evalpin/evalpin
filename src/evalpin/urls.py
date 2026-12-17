"""Checks and normal form of a provider ``base_url`` (#21).

This module imports nothing from ``evalpin``. The config loader uses ``base_url_problem``
to find errors. The key code uses ``normalize_base_url`` to build the request key.
"""

import ipaddress
import re
from typing import Final
from urllib.parse import urlsplit

_DEFAULT_PORTS: Final = {"http": 80, "https": 443}

PROBLEM_SCHEME_HOST: Final = "the URL must start with http:// or https:// and have a host."
PROBLEM_USERINFO: Final = (
    "the URL must not contain a user name or password. "
    'Put the key in the environment variable of "api_key_env".'
)
PROBLEM_QUERY: Final = "the URL must not have a query or a fragment."
PROBLEM_CONTROL: Final = "the URL must not contain spaces or control characters."
PROBLEM_PORT_HOST: Final = "the URL has an invalid port or host."
_DNS_NAME: Final = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.?"
)


def _host_is_valid(host: str) -> bool:
    """Return True for an IP address or an ASCII DNS name (an IDN host needs punycode)."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return _DNS_NAME.fullmatch(host.lower()) is not None
    return True


def _has_space_or_control(url: str) -> bool:
    return any(ch.isspace() or ord(ch) < 0x20 or ord(ch) in (0x7F, 0x85) for ch in url)


def base_url_problem(url: str) -> str | None:
    """Return the problem text of a bad base URL, or ``None`` if the URL is good."""
    if _has_space_or_control(url):
        return PROBLEM_CONTROL
    if "?" in url or "#" in url:
        return PROBLEM_QUERY
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError:
        return PROBLEM_PORT_HOST
    if "@" in parts.netloc:
        return PROBLEM_USERINFO
    if parts.scheme.lower() not in _DEFAULT_PORTS or not host:
        return PROBLEM_SCHEME_HOST
    if port == 0 or not _host_is_valid(host):
        return PROBLEM_PORT_HOST
    return None


def normalize_base_url(url: str) -> str:
    """Return the URL with lowercase scheme and host, no default port, and no trailing slash.

    Raise ``ValueError`` with the problem text if ``base_url_problem`` finds a problem.
    """
    problem = base_url_problem(url)
    if problem is not None:
        raise ValueError(problem)
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:  # IPv6 literal: urlsplit removes the brackets
        host = f"[{host}]"
    scheme = parts.scheme.lower()
    port = parts.port
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        host = f"{host}:{port}"
    return f"{scheme}://{host}{parts.path.rstrip('/')}"


def scheme_and_host(url: str) -> tuple[str, str]:
    """Return the lowercase scheme and host of a URL that has no problem."""
    parts = urlsplit(url)
    return parts.scheme.lower(), parts.hostname or ""


def is_loopback_host(host: str) -> bool:
    """Return True for ``localhost``, an address of 127.0.0.0/8, and ``::1``."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
