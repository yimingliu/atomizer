#!/usr/bin/env python3
"""
Empty the Cloudflare Worker's image cache, so every proxied image is fetched from its site again::

    python tools/purge_image_cache.py

Reads CF_WORKER_URL and CF_WORKER_TOKEN from ``instance/config.py``.
"""
import os
import sys

from flask import Config

APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP_ROOT)

from lib.cf_worker import CFWorkerClient, CFWorkerError  # noqa: E402


def main() -> int:
    config = Config(os.path.join(APP_ROOT, 'instance'))
    config.from_pyfile('config.py', silent=True)
    try:
        CFWorkerClient(config.get('CF_WORKER_URL'), config.get('CF_WORKER_TOKEN')).purge_images()
    except CFWorkerError as e:
        print(e, file=sys.stderr)
        return 1
    print("Image cache purged")
    return 0


if __name__ == '__main__':
    sys.exit(main())
