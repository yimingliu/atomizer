import json
import logging
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import cloudscraper
import requests

from lib.cf_worker import CFWorkerClient, CFWorkerError

logger = logging.getLogger(__name__)


class ImageProxyError(Exception):
    """An image could not be served. `status` is the HTTP status to answer with."""

    def __init__(self, status: int, description: str) -> None:
        super().__init__(description)
        self.status = status
        self.description = description


@dataclass(frozen=True)
class ProxiedImage:
    content: bytes
    mimetype: str

    @classmethod
    def from_response(cls, response: requests.Response) -> "ProxiedImage":
        return cls(response.content, response.headers.get("Content-Type", "application/octet-stream"))

    @property
    def is_image(self) -> bool:
        return self.mimetype.lower().startswith("image/")


class ImageProxy:
    """Fetches images from the hosts that feeds list in `image_proxy_domains`, and from no others."""

    MAX_IMAGE_SIZE = 32 * 1024 * 1024
    PRIVATE_IP_PREFIXES = ("10.", "192.168.")

    def __init__(self, cf_worker: CFWorkerClient) -> None:
        self.cf_worker = cf_worker
        self.allowed_domains: set[str] = set()
        self.worker_domains: set[str] = set()

    def register_feed(self, feed_config: dict[str, Any]) -> None:
        domains = set(feed_config.get("image_proxy_domains") or [])
        self.allowed_domains |= domains
        if feed_config.get("handling") == "cf-worker":
            self.worker_domains |= domains

    def register_feeds(self, directory: str) -> None:
        for path in Path(directory).glob("*.json"):
            self.register_feed(json.loads(path.read_text()))

    def fetch(self, url: str, user_agent: str | None) -> ProxiedImage:
        domain = urlparse(url).netloc
        if not self._is_allowed(domain):
            raise ImageProxyError(403, "Domain not allowed")
        if domain in self.worker_domains:
            return self._fetch_through_worker(url, user_agent)
        return self._fetch_directly(url, user_agent)

    def _is_allowed(self, domain: str) -> bool:
        if domain not in self.allowed_domains:
            logger.error("%s Not on whitelist", domain)
            return False
        try:
            ip_address = socket.gethostbyname(domain)
        except socket.gaierror:
            logger.error("Failed to resolve domain %s", domain)
            return False
        if ip_address.startswith(self.PRIVATE_IP_PREFIXES) or ip_address == "127.0.0.1":
            logger.error("banned IP %s %s", domain, ip_address)
            return False
        return True

    def _fetch_through_worker(self, url: str, user_agent: str | None) -> ProxiedImage:
        try:
            response = self.cf_worker.fetch_image(url, headers={"User-Agent": user_agent})
        except CFWorkerError as e:
            if e.reason == "upstream_too_large":
                raise ImageProxyError(413, "Image size exceeds the maximum allowed limit") from e
            # A missing image is the site's answer; anything else is a gateway failure
            status = e.upstream_status if e.upstream_status in (404, 410) else 502
            raise ImageProxyError(status, str(e)) from e
        return ProxiedImage.from_response(response)

    def _fetch_directly(self, url: str, user_agent: str | None) -> ProxiedImage:
        parsed = urlparse(url)
        headers = {"Referer": f"{parsed.scheme}://{parsed.netloc}", "User-Agent": user_agent}
        response = cloudscraper.create_scraper().get(url, headers=headers)

        content_length = response.headers.get("Content-Length")
        if content_length and int(content_length) > self.MAX_IMAGE_SIZE:
            logger.error("Image size exceeds maximum allowed limit: %s / %s", content_length, self.MAX_IMAGE_SIZE)
            raise ImageProxyError(413, "Image size exceeds the maximum allowed limit")
        if response.status_code != 200:
            logger.error("Failed to fetch image due to remote-side error: %s", response.status_code)
            raise ImageProxyError(response.status_code, "Failed to fetch image")
        return ProxiedImage.from_response(response)
