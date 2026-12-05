"""Logging without personal data.

The server keeps no access log and never logs IP addresses or request bodies. Django attaches
the request to some records (``django.request`` errors); ``DropPrivateData`` strips it, and
``PrivateFormatter`` writes only the level, the logger and the message, with anything that
looks like an IP address blanked out, so a stray address in an exception message doesn't
reach the log either.
"""

import ipaddress
import logging
import re

# Candidates only; each is checked with ipaddress before it is blanked.
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_IPV6 = re.compile(r"(?<![0-9A-Za-z:])[0-9A-Fa-f:]*:[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*(?![0-9A-Za-z:])")
REDACTED = "[address]"
_PRIVATE_ATTRIBUTES = ("request", "server_time", "status_code")


def scrub(text: str) -> str:
    def replace(match: re.Match) -> str:
        found = match.group(0)
        candidate = found.rstrip(".")  # a full stop after an address isn't part of it
        try:
            ipaddress.ip_address(candidate)
        except ValueError:
            return found
        return REDACTED + found[len(candidate) :]

    return _IPV6.sub(replace, _IPV4.sub(replace, text))


class DropPrivateData(logging.Filter):
    """Removes the request (with its address, headers and body) from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        for name in _PRIVATE_ATTRIBUTES:
            if hasattr(record, name):
                delattr(record, name)
        return True


class PrivateFormatter(logging.Formatter):
    def __init__(self, *args, **kwargs):
        super().__init__("%(levelname)s %(name)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        return scrub(super().format(record))
