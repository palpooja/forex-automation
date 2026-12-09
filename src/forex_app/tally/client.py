"""HTTP client for TallyPrime's XML interface. Refuses a non-local Tally unless
explicitly allowed, so client data never crosses the network by accident."""
from __future__ import annotations

from urllib.parse import urlparse

import requests

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class TallyError(RuntimeError):
    pass


class TallyTimeout(TallyError):
    """Tally accepted the request but did not answer in time (e.g. a very large export)."""


class TallyClient:
    def __init__(self, url: str, timeout: int = 120, allow_remote: bool = False, encoding: str = "utf-8"):
        host = urlparse(url).hostname
        if host not in LOCAL_HOSTS and not allow_remote:
            raise TallyError(f"Tally URL {url} is not local. A remote Tally needs tally.allow_remote = true "
                             "and an IT-approved firewall rule.")
        self.url = url
        self.timeout = timeout
        self.encoding = encoding

    def is_free(self, timeout: int = 5) -> bool:
        try:
            requests.get(self.url, timeout=timeout)
            return True
        except requests.RequestException:
            return False

    def post(self, xml: str) -> str:
        try:
            resp = requests.post(self.url, data=xml.encode(self.encoding),
                                 headers={"Content-Type": f"text/xml; charset={self.encoding}"}, timeout=self.timeout)
            resp.raise_for_status()
        except requests.ReadTimeout:
            raise TallyTimeout(f"Tally at {self.url} did not answer within {self.timeout}s - raise "
                               "tally.timeout_seconds in settings.toml for a large company") from None
        except requests.RequestException as ex:
            raise TallyError(f"Cannot reach Tally at {self.url}. Is Tally open with the XML server "
                             f"enabled? ({ex})") from None
        raw = resp.content
        if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            text = raw.decode("utf-16")
        else:
            text = raw.decode("utf-8")
        if "<LINEERROR>" in text:
            start = text.find("<LINEERROR>")
            raise TallyError("Tally returned an error: " + text[start:start + 300])
        return text
