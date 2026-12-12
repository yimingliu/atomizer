import requests
import datetime
import logging
from feedgen.feed import FeedGenerator
import cloudscraper
from urllib.parse import quote, urlparse
from lib.cf_worker import CFWorkerClient, CFWorkerError

logger = logging.getLogger(__name__)

MAX_PAGE_FETCHES = 100

class Entry(object):
    """
    Represents an individual entry in a feed
    """
    def __init__(self, link, title, date, author="", author_uri="", author_email="", summary=None, image=None, enclosures=None):
        self.link = link
        self.date = date
        self.title = title
        self.summary = summary
        self.image = [x for x in image if x and x != ""] if image else []
        self.author = author
        self.enclosures = enclosures or []
        self.author_uri = author_uri
        self.author_email = author_email

    def __repr__(self):
        return self.__dict__.__repr__()

    @property
    def summary_html(self):
        return "<br>".join(self.summary)

    @property
    def image_html(self):
        return self.generate_image_html()

    def generate_image_html(self, image_proxies=None):
        """
        Given a list of image URLs, return a string of HTML img tags for inclusion in a content block
        Optionally, pass a dict of domain: proxy_uri to proxy the images so they can be displayed in the feed.
        This is largely to avoid hotlinking issues with images.
        :param image_proxies: dict of domain: proxy_uri
        :return: str
        """
        if not self.image:
            return ""
        image_tags = "\n".join(["<img src='%s' />" % self.proxy_url(x, image_proxies) for x in self.image])
        return f"<div class='post_image'>{image_tags}</div>"

    @staticmethod
    def proxy_url(url: str, image_proxies: dict[str, str] | None = None) -> str:
        """
        Route an image through the image proxy configured for its host, if any. The URL is encoded
        so that its own query string reaches the proxy intact.
        """
        proxy = (image_proxies or {}).get(urlparse(url).netloc)
        return f"{proxy}?uri={quote(url, safe=':/')}" if proxy else url

    @property
    def content_html(self):
        return f"<div class='post_text'>{self.summary_html}</div>"

    def render_content(self, image_proxies=None):
        """
        Build the full HTML content block for this entry, as embedded in the feed's
        <content> element. The default lays out media (images) followed by the text
        body; subclasses may override to produce richer layouts (e.g. nested quotes).
        :param image_proxies: optional dict of domain: proxy_uri (see generate_image_html)
        :return: str
        """
        return self.generate_image_html(image_proxies=image_proxies) + "\n" + self.content_html


class Page(object):

    def __init__(self, config, cf_worker=None):
        self.entries = []
        self.config = config
        self.cf_worker = cf_worker or CFWorkerClient()
        self.cf_worker_error = None
        self.uri = self.config['uri']
        self.title = self.uri
        self.image = None
        self.itunes_category = None
        self.itunes_explicit = None
        self.feed_author = self.config.get("author_default")

    @property
    def canonical_uri(self):
        return self.uri if not self.is_list_like(self.uri) else self.uri[0]

    @property
    def is_podcast_output(self):
        return self.config.get("output_type") == "podcast"

    @property
    def is_rss_output(self):
        return self.config.get("output_type") == "rss"

    @classmethod
    def load_from_config(cls, config_dict, cf_worker=None):
        return cls(config_dict, cf_worker=cf_worker)

    @staticmethod
    def is_list_like(obj):
        return isinstance(obj, list) or isinstance(obj, tuple)

    def fetch(self):
        entries = []
        multi_uris = self.is_list_like(self.uri)
        uris = self.uri if multi_uris else [self.uri]
        for uri in uris:
            entries.extend(self.fetch_uri(uri))
        if entries and multi_uris:
            entries.sort(key=lambda x: x.date, reverse=True)
        self.entries = entries
        return self.entries

    def fetch_uri(self, uri):
        headers = self.config.get('headers', {})
        params = self.config.get('params', {})
        offset_param = self.config.get("offset_param")
        per_page = int(self.config.get("per_page")) if self.config.get("per_page") else None
        entries = []
        max_loop = MAX_PAGE_FETCHES if offset_param and per_page else 1
        if self.config.get('USER_AGENT') and 'User-Agent' not in headers:
            headers['User-Agent'] = self.config.get('USER_AGENT')
        for i in range(max_loop):
            # print(f"Fetching {uri} page {i}")
            if offset_param and per_page:
                params[offset_param] = i * per_page
            try:
                response = self.fetch_page(uri, headers, params)
            except CFWorkerError as e:
                self.cf_worker_error = str(e)
                break
            if response.status_code < 300:
                page_entries = self.parse_entries_from_response(response)
                if not page_entries:
                    break
                entries.extend(page_entries)
            else:
                logger.warning("Skipping %s: HTTP status %s", uri, response.status_code)
        return entries

    def parse_entries_from_response(self, response):
        raise NotImplementedError("Subclasses must implement this method")

    def fetch_page(self, uri, headers, params):
        if self.config.get("handling") == "cloudflare":
            response = self.get_cloudflare(uri, headers=headers, params=params)
        elif self.config.get("handling") == "cf-worker":
            response = self.cf_worker.fetch(uri, headers=headers, params=params)
        else:
            response = requests.get(uri, headers=headers, params=params, timeout=120)
        return response

    @staticmethod
    def get_cloudflare(uri, **kwargs):
        scraper = cloudscraper.create_scraper()
        try:
            response = scraper.get(uri, **kwargs)
        except Exception as e:
            print("Error fetching %s: %s" % (uri, e))
            return None
        return response

    @staticmethod
    def ensure_tz_utc(dt):
        """
        Given a datetime object, return converted UTC time if it already has a timezone.  Otherwise assume
        it's a UTC time to begin with and attach a timezone to the object before returning it
        """
        if not dt:
            return None
        if dt.tzinfo:
            if dt.tzinfo != datetime.timezone.utc:
                return dt.astimezone(datetime.timezone.utc)
            else:
                return dt
        else:
            return dt.replace(tzinfo=datetime.timezone.utc)

    def to_feed(self, deployment_uri, use_summary=False, image_proxy_uri=None):
        fg = FeedGenerator()
        fg.id(deployment_uri)
        fg.title(self.title)
        fg.author({"name": "Atomizer/1.0"})
        fg.generator("Atomizer")
        fg.link(href=self.canonical_uri, rel='alternate', type="text/html")
        fg.link(href=deployment_uri, rel='self')
        fg.description(self.title)
        if self.image:
            fg.image(self.image, title=self.title, link=self.canonical_uri)
        if self.is_podcast_output:
            fg.load_extension('podcast')
            if self.itunes_category:
                fg.podcast.itunes_category(self.itunes_category)
            if self.itunes_explicit is not None:
                fg.podcast.itunes_explicit(self.itunes_explicit)
            if self.image:
                fg.podcast.itunes_image(self.image)
            if self.feed_author:
                fg.podcast.itunes_author(self.feed_author)
        for entry in self.entries:
            feed_item = fg.add_entry(order='append')
            feed_item.id(entry.link)
            feed_item.title(entry.title)
            feed_item.updated(self.ensure_tz_utc(entry.date))
            author = {"name": entry.author}
            if entry.author_email:
                author['email'] = entry.author_email
            if entry.author_uri:
                author['uri'] = entry.author_uri
            feed_item.author(author)
            feed_item.published(self.ensure_tz_utc(entry.date))
            feed_item.link(link={"href": entry.link, "rel": "alternate", "type": "text/html"})
            if entry.enclosures:
                for enclosure in entry.enclosures:
                    if not enclosure.get("href"):
                        continue
                    enclosure_url = enclosure['href']
                    enclosure_type = enclosure.get("type", "")
                    enclosure_length = enclosure.get("length", 0)
                    if self.config.get("use_enclosure_length") and not enclosure_length:
                        cached_enclosure = self.get_cached_enclosure(entry.link) or {}
                        if cached_enclosure.get('url') != enclosure_url:
                            print(f"WARNING: Cached enclosure URL {cached_enclosure.get('url')} does not match current {enclosure_url}. Missing cache?")
                        enclosure_length = cached_enclosure.get("length") or self.get_file_length(enclosure['href'])
                    feed_item.enclosure(url=enclosure_url, length=enclosure_length, type=enclosure_type)
            if use_summary and entry.summary:
                feed_item.summary(entry.summary_html)
            image_proxies = None
            if self.config.get('image_proxy_domains') and image_proxy_uri:
                image_proxies = {x: image_proxy_uri for x in self.config['image_proxy_domains']}
            content_html = entry.render_content(image_proxies=image_proxies)
            feed_item.content(content=content_html, type="html")
        if self.is_rss_output or self.is_podcast_output:
            return fg.rss_str(pretty=True)
        return fg.atom_str(pretty=True)

    @staticmethod
    def get_file_length(url):
        try:
            response = requests.head(url, timeout=30, allow_redirects=True)
            if response.status_code < 300:
                return int(response.headers.get('Content-Length', 0))
        except Exception as e:
            print(f"Error getting file length for {url}: {e}")
        return 0

    def get_cached_enclosure(self, url):
        return self.config.get("cache", {}).get("enclosures", {}).get(url)




