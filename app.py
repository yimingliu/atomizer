from flask import Flask, request, abort, send_file, url_for
from flask.helpers import get_debug_flag
from flask.logging import default_handler
import os, os.path
import io
import re
import json
from lib import html_atomizer, json_atomizer, x_atomizer
from lib.cf_worker import CFWorkerClient
from lib.image_proxy import ImageProxy, ImageProxyError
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

cf_worker = CFWorkerClient(app.config.get('CF_WORKER_URL'), app.config.get('CF_WORKER_TOKEN'))
image_proxy = ImageProxy(cf_worker)
image_proxy.register_feeds(APP_CONFIG_FEEDS)
# Readers keep their copy this long even after the Worker's image cache is purged, so keep it short
IMAGE_BROWSER_MAX_AGE = 24 * 60 * 60
app.logger.setLevel(logging.INFO)
# Gives messages logged by lib/ the same timestamps as the app's own
logging.getLogger('lib').addHandler(default_handler)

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
    image_proxy.register_feed(feed.config)
    if not feed:
        app.logger.error(f"Invalid feed from config file: {feed_config_filepath}")
        abort(400)
    feed.fetch()
    if not feed.entries:
        app.logger.error(f"No entries found in specified feed")
        if feed.cf_worker_error:
            abort(502, description=feed.cf_worker_error)
        abort(404, description="No entries found in specified feed")
    return feed.to_feed(request.url, image_proxy_uri=url_for('proxy_image', _external=True))

@app.route('/')
def hello_world():
    return 'Hello World!'

@app.route('/feeds/<feed_id>')
def get_atom_feed(feed_id):
    return make_feed(feed_id, request)

@app.route('/imageproxy')
def proxy_image():
    image_url = request.args.get('uri')
    if not image_url:
        app.logger.error(f"No URL parameter given {request.url}")
        abort(400, description="URL parameter is required")
    if not re.match(r'^https?://', image_url):
        app.logger.error(f"Invalid URL format: {image_url}")
        abort(400, description="Invalid URL format")

    try:
        image = image_proxy.fetch(image_url, request.headers.get("User-Agent"))
    except ImageProxyError as e:
        abort(e.status, description=e.description)
    max_age = IMAGE_BROWSER_MAX_AGE if image.is_image else None
    return send_file(io.BytesIO(image.content), mimetype=image.mimetype, max_age=max_age)

if __name__ == '__main__':
    app.run(debug=True)
