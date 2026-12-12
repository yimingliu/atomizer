from flask import Flask, request, abort, send_file, url_for
from flask.helpers import get_debug_flag
import os, os.path
import io
import re
import json
from lib import html_atomizer, json_atomizer, x_atomizer
from lib.cf_worker import CFWorkerClient, CFWorkerError
from urllib.parse import urlparse
import cloudscraper
import socket
import logging

# Machine-local settings and secrets live in instance/config.py (git-ignored).
# instance_relative_config makes from_pyfile resolve against instance/ rather than the
# app root; silent=True keeps the app bootable on a deploy that has no instance config.
app = Flask(__name__, instance_relative_config=True)
app.config.from_pyfile('config.py', silent=True)
APP_ROOT = os.path.dirname(os.path.abspath(__file__))   # refers to application_top
APP_STATIC = os.path.join(APP_ROOT, 'public')
APP_CONFIG = os.path.join(APP_ROOT, 'config')
APP_CONFIG_FEEDS = os.path.join(APP_ROOT, 'config', 'feeds')

app.config['IMAGEPROXY_WHITELIST'] = set()
app.config['CF_WORKER_IMAGE_DOMAINS'] = set()
cf_worker = CFWorkerClient(app.config.get('CF_WORKER_URL'), app.config.get('CF_WORKER_TOKEN'))
MAX_PROXY_IMAGE_SIZE = 32 * 1024 * 1024
# Readers keep their copy this long even after the Worker's image cache is purged, so keep it short
IMAGE_BROWSER_MAX_AGE = 24 * 60 * 60
app.logger.setLevel(logging.INFO)

from werkzeug.utils import secure_filename

# Development is anything with the Flask debug flag set (FLASK_DEBUG, where "0"/"false"/
# "no" count as off) or a direct `python app.py` run -- which enables debug at the bottom
# of this file, i.e. after this check would otherwise have run. Under Passenger neither
# holds, so production reports normally.
IS_DEV = get_debug_flag() or __name__ == '__main__'

if app.config.get('SENTRY_DSN') and not IS_DEV:
    import sentry_sdk
    from sentry_sdk.integrations.flask import FlaskIntegration

    sentry_sdk.init(
        dsn=app.config['SENTRY_DSN'],
        integrations=[FlaskIntegration()]
    )
    app.logger.info("Sentry error reporting enabled")
elif app.config.get('SENTRY_DSN'):
    app.logger.info("Sentry error reporting disabled (development mode)")

def register_image_domains(feed_config):
    domains = set(feed_config.get("image_proxy_domains") or [])
    app.config['IMAGEPROXY_WHITELIST'] |= domains
    if feed_config.get("handling") == "cf-worker":
        app.config['CF_WORKER_IMAGE_DOMAINS'] |= domains

def populate_whitelist():
    for file in os.listdir(APP_CONFIG_FEEDS):
        if file.endswith(".json"):
            with open(os.path.join(APP_CONFIG_FEEDS, file), 'r') as f:
                register_image_domains(json.load(f))

populate_whitelist()

def load_from_config_file(config_path):
    config = json.load(open(config_path, 'r'))
    feed = html_atomizer.HTMLPage
    feed_type = config.get('feed_type') or ''
    if 'json' in feed_type:
        feed = json_atomizer.JSONPage
    elif 'twitter' in feed_type or feed_type == 'x':
        feed = x_atomizer.XPage
    return feed.load_from_config(config, cf_worker=cf_worker)

def make_feed(feed_id, request):
    feed_id = secure_filename(feed_id)
    feed_config_filepath = os.path.join(APP_CONFIG_FEEDS, feed_id+".json")
    if not os.path.isfile(feed_config_filepath):
        app.logger.error(f"Feed config not found: {feed_config_filepath}")
        abort(404, description="Feed config not found")

    feed = load_from_config_file(feed_config_filepath)
    register_image_domains(feed.config)
    if not feed:
        app.logger.error(f"Invalid feed from config file: {feed_config_filepath}")
        abort(400)
    feed.fetch()
    if not feed.entries:
        app.logger.error(f"No entries found in specified feed")
        if feed.cf_worker_error:
            abort(502, description=str(feed.cf_worker_error))
        abort(404, description="No entries found in specified feed")
    return feed.to_feed(request.url, image_proxy_uri=url_for('proxy_image', _external=True))

@app.route('/')
def hello_world():
    return 'Hello World!'

@app.route('/feeds/<feed_id>')
def get_atom_feed(feed_id):
    return make_feed(feed_id, request)

def is_allowed_proxy(domain):
    # Ensure domain is in the whitelist
    if domain not in app.config['IMAGEPROXY_WHITELIST']:
        app.logger.error(f"{domain} Not on whitelist")
        return False

    # Resolve the domain to an IP address and check it's not private
    try:
        ip_address = socket.gethostbyname(domain)
        # Prevent private IP ranges (IPv4)
        if ip_address.startswith(("10.", "192.168.")) or ip_address == "127.0.0.1":
            app.logger.error(f"banned IP {domain} {ip_address}")
            return False
        # You might also want to check for IPv6 private ranges here
    except socket.gaierror:
        # If domain resolution fails, block the request
        app.logger.error(f"Failed to resolve domain {domain}")
        return False

    return True

def send_image(response):
    mimetype = response.headers.get('Content-Type', 'application/octet-stream')
    max_age = IMAGE_BROWSER_MAX_AGE if mimetype.lower().startswith('image/') else None
    return send_file(io.BytesIO(response.content), mimetype=mimetype, max_age=max_age)

def send_image_from_worker(image_url):
    try:
        response = cf_worker.fetch_image(image_url, headers={"User-Agent": request.headers.get("User-Agent")})
    except CFWorkerError as e:
        if e.reason == "upstream_too_large":
            abort(413, description="Image size exceeds the maximum allowed limit")
        # A missing image is the site's answer; anything else is a gateway failure
        status = e.upstream_status if e.upstream_status in (404, 410) else 502
        abort(status, description=str(e))
    return send_image(response)

@app.route('/imageproxy')
def proxy_image():
    image_url = request.args.get('uri')
    if not image_url:
        app.logger.error(f"No URL parameter given {request.url}")
        abort(400, description="URL parameter is required")
    if not re.match(r'^https?://', image_url):
        app.logger.error(f"Invalid URL format: {image_url}")
        abort(400, description="Invalid URL format")

    # Parse the domain from the image URL
    parsed_url = urlparse(image_url)
    domain = parsed_url.netloc

    # Check if the domain is in the whitelist
    if not is_allowed_proxy(domain):
        app.logger.error(f"Domain not allowed: {domain}")
        abort(403, description="Domain not allowed")

    if domain in app.config['CF_WORKER_IMAGE_DOMAINS']:
        return send_image_from_worker(image_url)

    # Fetch the image with the referer header from the url
    base_url = f"{parsed_url.scheme}://{parsed_url.netloc}"
    headers = {'Referer': base_url, "User-Agent": request.headers.get("User-Agent")}
    scraper = cloudscraper.create_scraper()
    response = scraper.get(image_url, headers=headers)

    content_length = response.headers.get('Content-Length')
    if content_length and int(content_length) > MAX_PROXY_IMAGE_SIZE:
        app.logger.error(f"Image size exceeds maximum allowed limit: {content_length} / {MAX_PROXY_IMAGE_SIZE}")
        abort(413, description="Image size exceeds the maximum allowed limit")

    if response.status_code != 200:
        app.logger.error(f"Failed to fetch image due to remote-side error: {response.status_code}")
        abort(response.status_code, description=f"Failed to fetch image")

    # Return the image content
    return send_image(response)

if __name__ == '__main__':
    app.run(debug=True)
