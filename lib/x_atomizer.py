"""
X (Twitter) home-timeline atomizer.

Fetches the GraphQL ``HomeLatestTimeline`` (Following / chronological) or
``HomeTimeline`` (For You) endpoint using credentials captured from a logged-in
browser session (see ``tools/x_curl_import.py``) and renders each post as a feed
entry.

``XPage`` fetches and parses the timeline JSON; ``XEntry`` holds a post's structured
data and renders it. Milestone 1 covers text rendering (t.co link expansion and
@mention/#hashtag linkification). Photos, videos, nested quotes and retweets, runtime
transaction-id generation, and cursor pagination are layered on in later milestones;
``XEntry._body_html`` and ``XPage.fetch`` are the extension points.
"""
import datetime
import html
import json
import re
from urllib.parse import urlencode, urlparse

import dateutil.parser
import requests

from lib.atomizer import Entry, Page
from lib.x_transaction import XTransactionSigner

X_BASE = "https://x.com"


class XEntry(Entry):
    """A single X post: structured post data plus its HTML rendering."""

    # @mentions: 1-15 word chars, not preceded by a word char (avoids emails) or '/'.
    _MENTION_RE = re.compile(r'(?<![\w@/])@(\w{1,15})')
    # #hashtags: unicode word chars, not part of a longer token.
    _HASHTAG_RE = re.compile(r'(?<![\w&/])#(\w+)')

    # Approximate X's media presentation in feed-embedded HTML. Readers commonly
    # strip <style>/classes and sometimes inline styles, so these are best-effort:
    # if dropped, images simply fall back to stacked, full-size renders.
    _MEDIA_MAX_WIDTH = "520px"          # X timeline media column is ~510px
    _MEDIA_RADIUS = "16px"             # X's rounded media corners
    _MEDIA_BORDER = "1px solid #cfd9de"  # X's faint media border (light mode)

    def __init__(self, rest_id, screen_name, name, date, text='',
                 url_entities=None, stripped_urls=None, media=None, quoted=None):
        self.rest_id = rest_id
        self.screen_name = screen_name
        self.name = name
        # X's full_text HTML-encodes &, <, > (e.g. "&amp;"). Decode to the real
        # characters once; rendering re-escapes for HTML and the plain title is clean.
        self.text = html.unescape(text or '')
        self.url_entities = url_entities or []
        # t.co URLs to drop from the rendered text (media + quoted-tweet links,
        # which are shown as their own blocks rather than inline).
        self.stripped_urls = stripped_urls or []
        self.media = media or []
        self.quoted = quoted
        # Set by the parser when this (original) post reached the timeline via a
        # repost: the display name of the reposter, shown as a "reposted" header.
        self.reposted_by = None
        self.text_html = self._render_text()
        super().__init__(
            link=self.permalink,
            title=self._build_title(),
            date=date,
            author=name or screen_name or '',
            author_uri=f"{X_BASE}/{screen_name}" if screen_name else '',
            summary=[self.text_html] if self.text_html else [],
            image=[m['url'] for m in self.media if m.get('type') == 'photo' and m.get('url')],
        )

    @property
    def permalink(self):
        if self.screen_name:
            return f"{X_BASE}/{self.screen_name}/status/{self.rest_id}"
        return f"{X_BASE}/i/status/{self.rest_id}"

    def _render_text(self):
        """HTML-escape text, linkify mentions/hashtags, expand t.co URLs, strip media."""
        out = html.escape(self.text)
        # Mentions/hashtags first: at this point t.co tokens are still bare URLs (no
        # @/#), and no anchor tags have been inserted yet, so substitution is
        # unambiguous.
        out = self._MENTION_RE.sub(
            lambda m: f'<a href="{X_BASE}/{m.group(1)}">@{m.group(1)}</a>', out)
        out = self._HASHTAG_RE.sub(
            lambda m: f'<a href="{X_BASE}/hashtag/{m.group(1)}">#{m.group(1)}</a>', out)
        stripped = set(self.stripped_urls)
        for url in self.url_entities:
            tco = url.get('url')
            if not tco or tco in stripped:  # media/quote links are removed below
                continue
            expanded = html.escape(url.get('expanded_url') or tco)
            display = html.escape(url.get('display_url') or url.get('expanded_url') or tco)
            out = out.replace(tco, f'<a href="{expanded}">{display}</a>')
        for tco in self.stripped_urls:
            out = out.replace(tco, '')
        return out.strip().replace('\n', '<br>')

    def _plain_text(self):
        """Plain-text rendering (display URLs, no media links) for use in the title."""
        out = self.text
        stripped = set(self.stripped_urls)
        for url in self.url_entities:
            tco = url.get('url')
            if tco and tco not in stripped:
                out = out.replace(tco, url.get('display_url') or url.get('expanded_url') or '')
        for tco in self.stripped_urls:
            out = out.replace(tco, '')
        return ' '.join(out.split())

    def _build_title(self):
        plain = self._plain_text()
        snippet = plain[:80].rstrip()
        if len(plain) > 80:
            snippet += '…'
        # The feed reader shows the post's author separately, so the title is just the
        # text. With no text, describe the media rather than repeat the author.
        return snippet or self._media_summary() or self.permalink

    def _media_summary(self):
        photos = [m for m in self.media if m.get('type') == 'photo']
        if photos:
            return f"({len(photos)} photo{'s' if len(photos) > 1 else ''})"
        if any(m.get('type') == 'video' for m in self.media):
            return "(video)"
        if any(m.get('type') == 'gif' for m in self.media):
            return "(GIF)"
        if self.quoted:
            return "(quote)"
        return ""

    def mark_reposted(self, reposter_screen_name, reposter_name, repost_rest_id=None,
                      repost_date=None):
        """Re-key this entry to the repost event (the rendered content stays the
        original post's).

        A repost is a timeline event of the reposter's, not an edit of the original, so
        the entry's *identity* becomes the repost: author/author_uri -> the reposter,
        title -> ``RT @orig: …``, date -> repost time, and link -> the reposter's
        status URL. Because the link drives both the Atom ``<id>`` and the de-dup key,
        distinct reposts stay distinct events instead of collapsing into the original.
        """
        self.reposted_by = reposter_name or reposter_screen_name or ''
        self.title = (f"RT @{self.screen_name}: {self.title}" if self.screen_name
                      else f"RT: {self.title}")
        if self.reposted_by:
            self.author = self.reposted_by
        if reposter_screen_name:
            self.author_uri = f"{X_BASE}/{reposter_screen_name}"
        if repost_rest_id:
            self.link = (f"{X_BASE}/{reposter_screen_name}/status/{repost_rest_id}"
                         if reposter_screen_name
                         else f"{X_BASE}/i/status/{repost_rest_id}")
        if repost_date:
            self.date = repost_date

    def _body_html(self, image_proxies=None):
        """Assemble the post body: text, media, quote card.

        Reposts are flagged in the title (``RT:``), so the body needs no extra header.
        """
        parts = []
        if self.text_html:
            parts.append(f"<div class='x-text'>{self.text_html}</div>")
        media_html = self._render_media(image_proxies)
        if media_html:
            parts.append(media_html)
        if self.quoted:
            parts.append(self.quoted.render_quote_card(image_proxies))
        return "\n".join(parts)

    def render_content(self, image_proxies=None):
        return self._body_html(image_proxies=image_proxies)

    def _author_line(self, href=None):
        """`<strong>Name</strong> @handle`, optionally linked to ``href``."""
        name = html.escape(self.name or self.screen_name or "")
        handle = (f" <span style='color:#536471;'>@{html.escape(self.screen_name)}</span>"
                  if self.screen_name else "")
        inner = f"<strong>{name}</strong>{handle}"
        if href:
            return (f"<a href='{html.escape(href, quote=True)}' "
                    f"style='color:inherit;text-decoration:none;'>{inner}</a>")
        return inner

    def render_quote_card(self, image_proxies=None):
        """Render this post as X's nested 'quoted tweet' card (one level deep).

        Note: anchors can't nest, so only the author line links to the quoted post;
        the text/media inside are not wrapped in an outer <a>.
        """
        parts = [f"<div style='margin-bottom:0.2em;'>{self._author_line(self.permalink)}</div>"]
        if self.text_html:
            parts.append(f"<div class='x-text'>{self.text_html}</div>")
        media_html = self._render_media(image_proxies)
        if media_html:
            parts.append(media_html)
        return (f"<blockquote class='x-quote' style='border:{self._MEDIA_BORDER};"
                f"border-radius:{self._MEDIA_RADIUS};padding:0.6em 0.75em;"
                f"margin:0.5em 0 0;max-width:{self._MEDIA_MAX_WIDTH};'>"
                f"{''.join(parts)}</blockquote>")

    # -- media rendering ------------------------------------------------------

    def _proxy_url(self, url, image_proxies):
        """Route an image through the configured image proxy when its host matches.

        The image URL is URL-encoded into the ``uri`` query param so any query string
        it carries is preserved end-to-end (X doesn't need proxying — `pbs.twimg.com`
        hotlinks fine — but this stays correct for opt-in privacy proxying).
        """
        if image_proxies:
            netloc = urlparse(url).netloc
            if netloc in image_proxies:
                return f"{image_proxies[netloc]}?{urlencode({'uri': url})}"
        return url

    def _img_tag(self, photo, image_proxies, style):
        src = html.escape(self._proxy_url(photo['url'], image_proxies), quote=True)
        alt = html.escape(photo.get('alt') or '', quote=True)
        return f'<img src="{src}" alt="{alt}" loading="lazy" style="{style}" />'

    def _render_media(self, image_proxies=None):
        """Render attached media: a photo gallery and/or inline video/GIF players."""
        blocks = []
        photos = [m for m in self.media if m.get('type') == 'photo' and m.get('url')]
        if photos:
            blocks.append(self._render_photo_gallery(photos, image_proxies))
        for clip in (m for m in self.media if m.get('type') in ('video', 'gif')):
            block = self._render_video(clip, image_proxies)
            if block:
                blocks.append(block)
        return "\n".join(blocks)

    def _render_video(self, clip, image_proxies=None):
        """Inline player. Videos get controls; animated GIFs autoplay muted/looped
        like X. The MP4 (video.twimg.com) hotlinks directly; only the poster image
        is eligible for the image proxy."""
        mp4 = clip.get('mp4')
        if not mp4:
            return ""
        aspect = clip.get('aspect')
        aspect_style = (f"aspect-ratio:{aspect[0]} / {aspect[1]};"
                        if aspect and len(aspect) == 2 else "")
        style = (f"width:100%;height:auto;max-width:{self._MEDIA_MAX_WIDTH};"
                 f"border-radius:{self._MEDIA_RADIUS};border:{self._MEDIA_BORDER};"
                 f"display:block;background:#000;object-fit:contain;{aspect_style}")
        if clip['type'] == 'gif':
            attrs = "autoplay loop muted playsinline"
        else:
            attrs = 'controls preload="metadata"'
        poster_attr = ""
        if clip.get('poster'):
            poster = html.escape(self._proxy_url(clip['poster'], image_proxies), quote=True)
            poster_attr = f' poster="{poster}"'
        href = html.escape(clip.get('link') or self.permalink, quote=True)
        src = html.escape(mp4, quote=True)
        return (f"<div class='x-video' style='margin-top:0.5em;"
                f"max-width:{self._MEDIA_MAX_WIDTH};'>"
                f'<video {attrs}{poster_attr} style="{style}">'
                f'<source src="{src}" type="video/mp4" />'
                f'<a href="{href}">Watch on X</a></video></div>')

    def _photo_anchor(self, photo, image_proxies, img_style, anchor_style=""):
        """An <a> linking to the photo on X, wrapping its <img>."""
        href = html.escape(photo.get('link') or self.permalink, quote=True)
        anchor_style = f' style="{anchor_style}"' if anchor_style else ""
        return f'<a href="{href}"{anchor_style}>{self._img_tag(photo, image_proxies, img_style)}</a>'

    def _render_photo_gallery(self, photos, image_proxies):
        """Lay photos out like X: single natural image, or a 2/3/4-up rounded grid."""
        count = len(photos)
        if count == 1:
            img_style = (f"width:100%;height:auto;border-radius:{self._MEDIA_RADIUS};"
                         f"border:{self._MEDIA_BORDER};display:block;")
            anchor = self._photo_anchor(photos[0], image_proxies, img_style)
            return (f"<div class='x-photos' style='margin-top:0.5em;"
                    f"max-width:{self._MEDIA_MAX_WIDTH};'>{anchor}</div>")

        # 2-4 photos: a grid. The grid items are the <a> wrappers, so cell sizing and
        # placement (aspect-ratio, grid-row span) belong on the <a>; the <img> just
        # fills its anchor.
        fill = "width:100%;height:100%;object-fit:cover;display:block;"

        def cell(photo, anchor_style):
            return self._photo_anchor(photo, image_proxies, fill,
                                      f"display:block;overflow:hidden;{anchor_style}")

        if count == 2:
            grid = "grid-template-columns:1fr 1fr;"
            cells = "".join(cell(p, "aspect-ratio:1;") for p in photos[:2])
        elif count == 3:
            # X's 3-up: one tall image on the left, two stacked on the right. The tall
            # cell spans both rows; the square right cells set the row heights.
            grid = "grid-template-columns:1fr 1fr;"
            cells = (cell(photos[0], "grid-row:1 / span 2;")
                     + cell(photos[1], "aspect-ratio:1;")
                     + cell(photos[2], "aspect-ratio:1;"))
        else:  # 4 (X shows at most 4)
            grid = "grid-template-columns:1fr 1fr;"
            cells = "".join(cell(p, "aspect-ratio:1;") for p in photos[:4])
        return (f"<div class='x-photos' style='display:grid;gap:2px;{grid}"
                f"border-radius:{self._MEDIA_RADIUS};overflow:hidden;"
                f"border:{self._MEDIA_BORDER};margin-top:0.5em;"
                f"max-width:{self._MEDIA_MAX_WIDTH};'>{cells}</div>")


class XPage(Page):
    """Fetches and parses an X home timeline into :class:`XEntry` objects."""

    # Only advertise encodings ``requests`` can always decode (the captured curl may
    # ask for zstd/br, which would arrive un-decodable without extra libraries).
    SAFE_ACCEPT_ENCODING = "gzip, deflate"

    # Statuses that suggest the captured/expired transaction id was rejected; on the
    # first such response we rebuild the signer from fresh key material and retry once.
    _TID_RETRY_STATUSES = (401, 403, 404)

    def __init__(self, config, cf_worker=None):
        super().__init__(config, cf_worker=cf_worker)
        self.title = config.get('title') or self.title
        self.method = (config.get('method') or 'GET').upper()
        self.signer = XTransactionSigner()

    # -- fetching -------------------------------------------------------------

    def fetch(self):
        """Fetch the timeline, following cursor-bottom across pages.

        A raised ``count`` plus cursor pagination guards against missing posts when the
        timeline moves faster than one page between polls: we keep paging (deduping by
        link) until ``max_posts`` is reached, a page yields no new posts, there's no
        bottom cursor, or a page-count safety cap is hit.
        """
        max_posts = int(self.config.get('max_posts') or 100)
        count = int(self.config.get('count')
                    or (self.config.get('variables') or {}).get('count') or 20)
        max_pages = int(self.config.get('max_pages') or (max_posts // max(count, 1) + 3))

        collected = []
        seen = set()
        cursor = None
        for _ in range(max_pages):
            response = self._fetch_page_with_retry(cursor)
            if response.status_code >= 300:
                if not collected:
                    raise RuntimeError(self._fetch_error_message(response))
                break  # a later page failed; keep what we already have
            timeline_json = response.json()
            new_entries = [e for e in self._parse_entries(timeline_json) if e.link not in seen]
            seen.update(e.link for e in new_entries)
            collected.extend(new_entries)
            if not new_entries or len(collected) >= max_posts:
                break
            cursor = self._bottom_cursor(timeline_json)
            if not cursor:
                break
        self.entries = self._finalize(collected)[:max_posts]
        return self.entries

    def _fetch_page_with_retry(self, cursor=None):
        response = self._fetch_page(cursor)
        if response.status_code in self._TID_RETRY_STATUSES and self.signer.is_operational():
            # The transaction id may have been rejected after a key rotation; rebuild
            # from fresh home-page material and retry once.
            self.signer.reset()
            response = self._fetch_page(cursor)
        return response

    @staticmethod
    def _fetch_error_message(response):
        """An actionable message for a failed timeline request."""
        code = response.status_code
        snippet = (getattr(response, 'text', '') or '')[:300]
        if code in (401, 403):
            hint = ("X rejected the session or transaction id (they expire). Capture a "
                    "fresh 'Copy as cURL' from x.com and re-run tools/x_curl_import.py.")
        elif code == 429:
            hint = ("X rate-limited this request. Poll less often or lower max_posts, "
                    "then retry later.")
        else:
            hint = "Unexpected response from X."
        return f"Failed to fetch X timeline ({code}): {hint}\n{snippet}"

    def _request_headers(self):
        headers = dict(self.config.get('headers') or {})
        headers['Accept-Encoding'] = self.SAFE_ACCEPT_ENCODING
        # Body length is recomputed per request (cursor/count differ), so drop any
        # captured Content-Length to avoid a mismatch.
        for key in [k for k in headers if k.lower() == 'content-length']:
            del headers[key]
        # Prefer a freshly generated transaction id; keep any captured static one as a
        # fallback (used when the generator library is unavailable or bootstrap fails).
        transaction_id = self.signer.transaction_id(self.method, urlparse(self.uri).path)
        if transaction_id:
            for key in [k for k in headers if k.lower() == 'x-client-transaction-id']:
                del headers[key]
            headers['x-client-transaction-id'] = transaction_id
        return headers

    def _build_variables(self, cursor=None):
        variables = dict(self.config.get('variables') or {})
        if self.config.get('count'):
            variables['count'] = self.config['count']
        if cursor:
            variables['cursor'] = cursor
        return variables

    def _build_payload(self, cursor=None):
        """JSON body for the POST form of the GraphQL timeline endpoints."""
        payload = {
            'variables': self._build_variables(cursor),
            'features': self.config.get('features') or {},
        }
        if self.config.get('query_id'):
            payload['queryId'] = self.config['query_id']
        if self.config.get('field_toggles'):
            payload['fieldToggles'] = self.config['field_toggles']
        return payload

    def _build_params(self, cursor=None):
        """Query params for the GET form of the GraphQL timeline endpoints."""
        # X's GraphQL query params are compact JSON (no whitespace).
        def compact(obj):
            return json.dumps(obj, separators=(',', ':'))
        params = {
            'variables': compact(self._build_variables(cursor)),
            'features': compact(self.config.get('features') or {}),
        }
        if self.config.get('field_toggles'):
            params['fieldToggles'] = compact(self.config['field_toggles'])
        return params

    def _fetch_page(self, cursor=None):
        if self.method == 'POST':
            return requests.post(self.uri, headers=self._request_headers(),
                                 json=self._build_payload(cursor), timeout=120)
        return requests.get(self.uri, headers=self._request_headers(),
                            params=self._build_params(cursor), timeout=120)

    # -- parsing --------------------------------------------------------------

    def parse_timeline(self, timeline_json):
        """Parse a single timeline page into sorted, de-duped entries."""
        return self._finalize(self._parse_entries(timeline_json))

    def _parse_entries(self, timeline_json):
        """Parse one page's tweet entries (unsorted, not de-duped).

        A single malformed entry is skipped rather than failing the whole page.
        """
        entries = []
        for instruction in self._instructions(timeline_json):
            if instruction.get('type') != 'TimelineAddEntries':
                continue
            for entry in instruction.get('entries', []):
                try:
                    x_entry = self._parse_entry(entry)
                except Exception as e:
                    print(f"WARNING: skipping unparseable X timeline entry "
                          f"{entry.get('entryId')}: {e}")
                    x_entry = None
                if x_entry:
                    entries.append(x_entry)
        return entries

    @staticmethod
    def _finalize(entries):
        """Sort newest-first and de-dupe by link (repost link for reposts)."""
        entries.sort(key=lambda x: x.date, reverse=True)
        seen = set()
        unique = []
        for entry in entries:
            if entry.link in seen:
                continue
            seen.add(entry.link)
            unique.append(entry)
        return unique

    @staticmethod
    def _instructions(timeline_json):
        return (timeline_json.get('data', {})
                .get('home', {})
                .get('home_timeline_urt', {})
                .get('instructions', []))

    @staticmethod
    def _bottom_cursor(timeline_json):
        """The ``cursor-bottom`` value used to page to older posts, or None."""
        for instruction in XPage._instructions(timeline_json):
            entries = list(instruction.get('entries', []))
            if instruction.get('entry'):  # TimelineReplaceEntry carries a single entry
                entries.append(instruction['entry'])
            for entry in entries:
                content = entry.get('content', {})
                if (content.get('entryType') == 'TimelineTimelineCursor'
                        and content.get('cursorType') == 'Bottom'):
                    return content.get('value')
        return None

    def _parse_entry(self, entry):
        entry_id = entry.get('entryId', '')
        if 'promoted' in entry_id or 'cursor' in entry_id:
            return None
        content = entry.get('content', {})
        if content.get('entryType') != 'TimelineTimelineItem':
            return None
        item = content.get('itemContent', {})
        if item.get('itemType') != 'TimelineTweet':
            return None
        result = item.get('tweet_results', {}).get('result', {})
        return self.parse_tweet(result)

    def parse_tweet(self, result, include_quote=True):
        result = self._unwrap_result(result)
        if not result:
            return None
        legacy = result.get('legacy', {})

        # Reposts: the timeline tweet is a thin "RT @orig: …" wrapper around the real
        # post. Render the original (its author, text, media, and any quote),
        # attributed to the reposter and surfaced at the repost time. Fall through to
        # the raw wrapper only if the original is unavailable.
        reposted = (legacy.get('retweeted_status_result') or {}).get('result')
        if reposted:
            original = self.parse_tweet(reposted, include_quote=include_quote)
            if original:
                reposter_screen_name, reposter_name = self._author(result)
                repost_rest_id = result.get('rest_id') or legacy.get('id_str')
                repost_date = (dateutil.parser.parse(legacy['created_at'])
                               if legacy.get('created_at') else None)
                original.mark_reposted(reposter_screen_name, reposter_name,
                                       repost_rest_id, repost_date)
                return original
        rest_id = result.get('rest_id') or legacy.get('id_str')
        if not rest_id:
            return None
        screen_name, name = self._author(result)
        text, entities = self._text_and_entities(result)
        stripped = self._media_tco_urls(result)

        quoted = None
        if include_quote:
            quoted_result = (result.get('quoted_status_result') or {}).get('result')
            if quoted_result:
                # One level deep: the nested card itself carries no further quote card.
                quoted = self.parse_tweet(quoted_result, include_quote=False)
            if quoted:
                # The quoted-tweet t.co link is shown as the card, not inline text.
                quote_link = (legacy.get('quoted_status_permalink') or {}).get('url')
                if quote_link:
                    stripped.append(quote_link)

        created = legacy.get('created_at')
        date = (dateutil.parser.parse(created) if created
                else datetime.datetime.now(datetime.timezone.utc))
        return XEntry(
            rest_id=rest_id,
            screen_name=screen_name,
            name=name,
            date=date,
            text=text,
            url_entities=entities.get('urls') or [],
            stripped_urls=stripped,
            media=self._media(result),
            quoted=quoted,
        )

    @staticmethod
    def _unwrap_result(result):
        """Unwrap visibility wrappers and reject tombstones/unavailable tweets."""
        if not result:
            return None
        if result.get('__typename') == 'TweetWithVisibilityResults':
            result = result.get('tweet', {})
        if result.get('__typename') in ('TweetTombstone', 'TweetUnavailable'):
            return None
        if not result.get('legacy') and not result.get('core'):
            return None
        return result

    @staticmethod
    def _author(result):
        """Return ``(screen_name, name)`` for a tweet result.

        The current X payload nests these under ``core.user_results.result.core``;
        older payloads kept them in ``...result.legacy``, so fall back to that.
        """
        user = result.get('core', {}).get('user_results', {}).get('result', {})
        user_core = user.get('core') or {}
        user_legacy = user.get('legacy') or {}
        screen_name = user_core.get('screen_name') or user_legacy.get('screen_name')
        name = user_core.get('name') or user_legacy.get('name') or screen_name
        return screen_name, name

    @staticmethod
    def _text_and_entities(result):
        """Return ``(text, entities)``, preferring longform note-tweet text."""
        note = (result.get('note_tweet', {})
                .get('note_tweet_results', {})
                .get('result', {}))
        if note.get('text') is not None:
            return note.get('text') or '', note.get('entity_set') or {}
        legacy = result.get('legacy', {})
        return legacy.get('full_text') or '', legacy.get('entities') or {}

    @staticmethod
    def _media_tco_urls(result):
        """t.co URLs that point at attached media (rendered separately, so stripped)."""
        legacy = result.get('legacy', {})
        container = legacy.get('extended_entities') or legacy.get('entities') or {}
        return [m.get('url') for m in (container.get('media') or []) if m.get('url')]

    @staticmethod
    def _media(result):
        """Normalize attached media (photos, videos, animated GIFs) for rendering."""
        legacy = result.get('legacy', {})
        container = legacy.get('extended_entities') or legacy.get('entities') or {}
        items = []
        for media in container.get('media') or []:
            mtype = media.get('type')
            if mtype == 'photo' and media.get('media_url_https'):
                items.append({
                    'type': 'photo',
                    'url': media['media_url_https'],
                    'alt': media.get('ext_alt_text') or '',
                    'link': media.get('expanded_url'),
                })
            elif mtype in ('video', 'animated_gif'):
                video_info = media.get('video_info') or {}
                mp4 = XPage._best_mp4(video_info.get('variants') or [])
                if not mp4:
                    continue
                items.append({
                    'type': 'gif' if mtype == 'animated_gif' else 'video',
                    'mp4': mp4,
                    'poster': media.get('media_url_https'),
                    'aspect': video_info.get('aspect_ratio'),
                    'alt': media.get('ext_alt_text') or '',
                    'link': media.get('expanded_url'),
                })
        return items

    @staticmethod
    def _best_mp4(variants):
        """Pick the highest-bitrate progressive MP4 (ignoring HLS/DASH manifests)."""
        mp4s = [v for v in variants
                if v.get('content_type') == 'video/mp4' and v.get('url')]
        if not mp4s:
            return None
        return max(mp4s, key=lambda v: v.get('bitrate') or 0)['url']
