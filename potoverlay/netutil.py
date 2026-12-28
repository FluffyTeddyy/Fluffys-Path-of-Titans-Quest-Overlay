"""Small stdlib-only HTTPS URL and redirect helpers shared by runtime update checks and tools."""
from __future__ import annotations

import urllib.parse
import urllib.request


def check_https_host(url: str, allowed_host: str, verb: str = "unexpected URL") -> str:
    """Allow only HTTPS requests to `allowed_host` (never http://, file://, or another host)."""
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https" or (u.hostname or "").lower() != allowed_host.lower():
        raise ValueError(f"refusing {verb}: {url!r}")
    return url


class SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse any redirect that leaves HTTPS or `allowed_host`."""

    def __init__(self, allowed_host: str):
        self.allowed_host = allowed_host

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        check_https_host(target, self.allowed_host, verb="redirect to")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def host_opener(allowed_host: str) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(SameHostRedirect(allowed_host))
