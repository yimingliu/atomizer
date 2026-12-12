import logging

import requests

logger = logging.getLogger(__name__)

# Longer than the Worker's own 12-second upstream timeout, so its error report arrives first.
WORKER_TIMEOUT = 15
FORWARDED_HEADERS = ("accept", "user-agent")


class CFWorkerError(Exception):
    """
    A request to the Worker failed. `reason` is the Worker's X-Atomizer-Error code, or one of
    "not_configured", "worker_unreachable" and "worker_http_<status>" when the Worker gave none.
    """
    def __init__(self, reason, upstream_status=None):
        super().__init__(f"Cloudflare Worker request failed: {reason}")
        self.reason = reason
        self.upstream_status = upstream_status


class CFWorkerClient(object):
    """Fetches URLs through the Worker in workers/fetch-proxy."""

    def __init__(self, url=None, token=None):
        self.url = url
        self.token = token

    def fetch(self, uri, headers=None, params=None):
        """
        :return: requests.Response holding the site's body and content type
        :raises CFWorkerError: on any failure, after logging it
        """
        return self._fetch("/fetch", uri, headers, params)

    def fetch_image(self, uri, headers=None):
        """Like fetch(), but answered from Cloudflare's cache when the image is stored there."""
        return self._fetch("/image", uri, headers)

    def purge_images(self):
        """Empty Cloudflare's image cache. Raises CFWorkerError on failure."""
        self._call(requests.post, "/purge", "image cache purge", {})

    def _fetch(self, path, uri, headers=None, params=None):
        worker_headers = {k: v for k, v in (headers or {}).items() if k.lower() in FORWARDED_HEADERS}
        worker_headers["X-Atomizer-Source-URL"] = requests.Request("GET", uri, params=params).prepare().url
        return self._call(requests.get, path, f"fetch of {uri}", worker_headers)

    def _call(self, send, path, action, headers):
        if not self.url or not self.token:
            logger.error("Worker %s failed: CF_WORKER_URL and CF_WORKER_TOKEN must be set in instance/config.py", action)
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
