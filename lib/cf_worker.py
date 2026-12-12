import logging
from collections.abc import Callable, Mapping
from typing import Any

import requests

logger = logging.getLogger(__name__)

# Longer than the Worker's own 12-second upstream timeout, so its error report arrives first.
WORKER_TIMEOUT = 15
FORWARDED_HEADERS = ("accept", "user-agent")

Headers = Mapping[str, str | None]


class CFWorkerError(Exception):
    """
    A request to the Worker failed. `reason` is the Worker's X-Atomizer-Error code, or one of
    "not_configured", "invalid_url", "worker_unreachable", "worker_http_<status>" and
    "purge_not_confirmed" when the Worker gave none.
    """
    def __init__(self, reason: str, upstream_status: int | None = None) -> None:
        super().__init__(f"Cloudflare Worker request failed: {reason}")
        self.reason = reason
        self.upstream_status = upstream_status


class CFWorkerClient:
    """Fetches URLs through the Worker in workers/fetch-proxy."""

    def __init__(self, url: str | None = None, token: str | None = None) -> None:
        self.url = url
        self.token = token

    def fetch(self, uri: str, headers: Headers | None = None,
              params: Mapping[str, Any] | None = None) -> requests.Response:
        """
        :return: requests.Response holding the site's body and content type
        :raises CFWorkerError: on any failure, after logging it
        """
        return self._fetch("/fetch", uri, headers, params)

    def fetch_image(self, uri: str, headers: Headers | None = None) -> requests.Response:
        """Like fetch(), but answered from Cloudflare's cache when the image is stored there."""
        return self._fetch("/image", uri, headers)

    def purge_images(self) -> None:
        """Empty Cloudflare's image cache. Raises CFWorkerError on failure."""
        response = self._call(requests.post, "/purge", "image cache purge", {})
        try:
            confirmed = response.json().get("purged") is True
        except (ValueError, AttributeError):
            confirmed = False
        if not confirmed:
            raise CFWorkerError("purge_not_confirmed")

    def _fetch(self, path: str, uri: str, headers: Headers | None,
               params: Mapping[str, Any] | None = None) -> requests.Response:
        worker_headers = {k: v for k, v in (headers or {}).items() if k.lower() in FORWARDED_HEADERS}
        try:
            worker_headers["X-Atomizer-Source-URL"] = requests.Request("GET", uri, params=params).prepare().url
        except requests.RequestException as e:
            logger.error("Worker fetch of %s failed: %s", uri, e)
            raise CFWorkerError("invalid_url") from e
        return self._call(requests.get, path, f"fetch of {uri}", worker_headers)

    def _call(self, send: Callable[..., requests.Response], path: str, action: str,
              headers: Headers) -> requests.Response:
        if not self.url or not self.token:
            logger.error("Worker %s failed: set CF_WORKER_URL and CF_WORKER_TOKEN in instance/config.py", action)
            raise CFWorkerError("not_configured")
        try:
            response = send(f"{self.url.rstrip('/')}{path}",
                            headers={**headers, "Authorization": f"Bearer {self.token}"},
                            timeout=WORKER_TIMEOUT, allow_redirects=False)
        except requests.RequestException as e:
            logger.error("Worker %s failed: %s", action, e)
            raise CFWorkerError("worker_unreachable") from e

        if response.status_code != 200:
            reason = response.headers.get("X-Atomizer-Error") or f"worker_http_{response.status_code}"
            upstream_status = response.headers.get("X-Atomizer-Upstream-Status")
            logger.error("Worker %s failed: %s (upstream status %s)", action, reason, upstream_status)
            raise CFWorkerError(reason, int(upstream_status) if upstream_status else None)
        return response
