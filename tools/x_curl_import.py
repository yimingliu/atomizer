#!/usr/bin/env python3
"""
Build an atomizer X feed config from a browser "Copy as cURL" command.

In the browser DevTools Network tab, find the ``HomeLatestTimeline`` (Following) or
``HomeTimeline`` (For You) request, right-click -> Copy -> Copy as cURL, and feed it
to this script via a file argument or stdin::

    python tools/x_curl_import.py --name x curl.txt
    pbpaste | python tools/x_curl_import.py --name x

With ``--name`` the config is written to ``config/feeds/<name>.json``; otherwise it is
printed to stdout. Re-run with a fresh curl to rotate the login cookies.
"""
import argparse
import json
import os
import shlex
import sys
from urllib.parse import urlparse, parse_qs

# curl flags that consume the following token but that we map onto a header.
_HEADER_VALUE_FLAGS = {'-A': 'User-Agent', '--user-agent': 'User-Agent',
                       '-e': 'Referer', '--referer': 'Referer'}
# Flags whose following token is a body/data payload we ignore (GraphQL GET puts
# variables/features in the URL).
_DATA_FLAGS = {'-d', '--data', '--data-raw', '--data-binary', '--data-urlencode',
               '--data-ascii'}
# Boolean flags that take no value.
_BOOL_FLAGS = {'--compressed', '-s', '--silent', '-L', '--location', '-i', '--include',
               '-k', '--insecure', '-g', '--globoff', '-v', '--verbose', '-#', '--progress-bar'}


def _json_query_param(query, name):
    values = parse_qs(query).get(name)
    if not values:
        return None
    return json.loads(values[0])


def parse_curl(curl_str, title=None):
    """Parse a curl command string into an atomizer X feed config dict."""
    start = curl_str.find('curl ')
    if start != -1:
        curl_str = curl_str[start:]
    # Join shell line-continuations so shlex sees one command.
    curl_str = curl_str.replace('\\\n', ' ')
    tokens = shlex.split(curl_str)
    if tokens and tokens[0] == 'curl':
        tokens = tokens[1:]

    url = None
    method = None
    cookie = None
    data_body = None
    headers = {}
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ('-H', '--header') and i + 1 < len(tokens):
            i += 1
            raw = tokens[i]
            if ':' in raw:
                key, value = raw.split(':', 1)
                headers[key.strip()] = value.strip()
        elif tok in ('-X', '--request') and i + 1 < len(tokens):
            i += 1
            method = tokens[i]
        elif tok in ('-b', '--cookie') and i + 1 < len(tokens):
            i += 1
            cookie = tokens[i]
        elif tok in _HEADER_VALUE_FLAGS and i + 1 < len(tokens):
            headers[_HEADER_VALUE_FLAGS[tok]] = tokens[i + 1]
            i += 1
        elif tok in _DATA_FLAGS and i + 1 < len(tokens):
            i += 1
            data_body = tokens[i]
        elif tok in _BOOL_FLAGS:
            pass
        elif tok.startswith('-'):
            pass  # unknown flag; best effort
        elif url is None:
            url = tok
        i += 1

    if not url:
        raise ValueError("No URL found in curl command")

    parsed = urlparse(url)
    base_uri = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"

    # GraphQL timelines come in two shapes: GET with variables/features in the query
    # string (For You), or POST with a JSON body (Following). Prefer the POST body
    # when present, falling back to query params.
    body = {}
    if data_body:
        try:
            body = json.loads(data_body)
        except json.JSONDecodeError as e:
            print(f"WARNING: could not parse curl --data body as JSON, falling back "
                  f"to URL query params for variables/features: {e}", file=sys.stderr)
            body = {}
    variables = body.get('variables') or _json_query_param(parsed.query, 'variables') or {}
    features = body.get('features') or _json_query_param(parsed.query, 'features') or {}
    field_toggles = body.get('fieldToggles')
    if field_toggles is None:
        field_toggles = _json_query_param(parsed.query, 'fieldToggles')

    if not method:
        method = 'POST' if data_body else 'GET'

    query_id = operation = None
    path_parts = parsed.path.strip('/').split('/')
    if 'graphql' in path_parts:
        gi = path_parts.index('graphql')
        if len(path_parts) > gi + 2:
            query_id, operation = path_parts[gi + 1], path_parts[gi + 2]
    query_id = body.get('queryId') or query_id

    if cookie and not any(k.lower() == 'cookie' for k in headers):
        headers['Cookie'] = cookie

    config = {
        "feed_type": "twitter",
        "uri": base_uri,
        "operation": operation,
        "query_id": query_id,
        "method": (method or 'GET').upper(),
        "title": title or (f"X — {operation}" if operation else "X timeline"),
        "headers": headers,
        "variables": variables,
        "features": features,
        "count": 40,
        "max_posts": 100,
        # X media (pbs.twimg.com) hotlinks fine, so no image proxy by default. Add
        # "image_proxy_domains": ["pbs.twimg.com"] manually to proxy for privacy.
    }
    if field_toggles is not None:
        config["field_toggles"] = field_toggles
    return config


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build an X feed config from a curl command.")
    parser.add_argument('curl_file', nargs='?',
                        help="File containing the curl command (default: stdin)")
    parser.add_argument('--name', help="Write to config/feeds/<name>.json instead of stdout")
    parser.add_argument('--out', help="Explicit output path (overrides --name)")
    parser.add_argument('--title', help="Feed title")
    args = parser.parse_args(argv)

    if args.curl_file:
        with open(args.curl_file, 'r') as fh:
            curl_str = fh.read()
    else:
        curl_str = sys.stdin.read()

    config = parse_curl(curl_str, title=args.title)
    rendered = json.dumps(config, ensure_ascii=False, indent=2)

    out_path = args.out
    if not out_path and args.name:
        out_path = os.path.join(_repo_root(), 'config', 'feeds', f"{args.name}.json")
    if out_path:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, 'w') as fh:
            fh.write(rendered + "\n")
        print(f"Wrote {out_path}", file=sys.stderr)
    else:
        print(rendered)
    return 0


if __name__ == '__main__':
    sys.exit(main())
