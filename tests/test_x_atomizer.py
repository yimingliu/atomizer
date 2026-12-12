import datetime
import json
import os
import re
from unittest import mock
from urllib.parse import parse_qs, urlparse

import parsel

from lib.x_atomizer import XPage, XEntry
from lib.x_transaction import XTransactionSigner
from tools.x_curl_import import parse_curl

FIXTURE = os.path.join(os.path.dirname(__file__), 'fixtures', 'x_home_timeline.json')

BASE_CONFIG = {
    "feed_type": "twitter",
    "uri": "https://x.com/i/api/graphql/Q/HomeLatestTimeline",
    "title": "X Test Feed",
    "headers": {},
    "variables": {},
    "features": {},
}


def _parse_fixture():
    page = XPage(dict(BASE_CONFIG))
    with open(FIXTURE) as fh:
        page.entries = page.parse_timeline(json.load(fh))
    return page


def test_parses_only_organic_tweets():
    page = _parse_fixture()
    # Fixture holds 11 tweets (1 promoted) + 2 cursors -> 10 organic entries.
    assert len(page.entries) == 10
    links = [e.link for e in page.entries]
    assert all('/status/' in link for link in links)
    assert not any('promoted' in link for link in links)


def test_author_and_permalink_from_core_shape():
    page = _parse_fixture()
    by_handle = {e.screen_name: e for e in page.entries}
    bob = by_handle['bob']
    assert bob.author == "Bob Example"
    assert bob.author_uri == "https://x.com/bob"
    assert bob.link == "https://x.com/bob/status/1000000000000000002"
    assert isinstance(bob.date, datetime.datetime)
    assert bob.date.tzinfo is not None


def test_visibility_wrapped_tweet_is_unwrapped():
    page = _parse_fixture()
    by_handle = {e.screen_name: e for e in page.entries}
    assert 'mallory' in by_handle
    assert by_handle['mallory'].link == "https://x.com/mallory/status/1000000000000000010"


def test_title_is_post_text_without_author():
    page = _parse_fixture()
    bob = next(e for e in page.entries if e.screen_name == 'bob')
    # the reader shows the author separately, so the title is just the post text
    assert bob.title.startswith('Read our holiday schedule here')
    assert '@bob' not in bob.title
    assert bob.author == 'Bob Example'  # author identity lives in the Atom author field


def test_tco_url_is_expanded_and_linkified():
    page = _parse_fixture()
    bob = next(e for e in page.entries if e.screen_name == 'bob')
    assert 'https://www.example.com/schedules/holiday-service' in bob.text_html
    assert 'example.com/schedules/holi' in bob.text_html
    # the t.co shortlink itself must not leak into the rendered text
    assert 't.co/' not in bob.text_html


def test_mentions_are_linkified():
    page = _parse_fixture()
    carol = next(e for e in page.entries if e.screen_name == 'carol')
    assert '<a href="https://x.com/dave">@dave</a>' in carol.text_html


def test_hashtags_are_linkified():
    page = _parse_fixture()
    carol = next(e for e in page.entries if e.screen_name == 'carol')
    assert '<a href="https://x.com/hashtag/ExampleConf">#ExampleConf</a>' in carol.text_html


def test_html_entities_in_text_are_decoded_then_escaped():
    # X full_text arrives HTML-encoded; we must not double-escape or show "&amp;".
    entry = XEntry(rest_id='1', screen_name='x', name='X',
                   date=datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc),
                   text='Tom &amp; Jerry &lt;3')
    assert entry.text_html == 'Tom &amp; Jerry &lt;3'  # single, correct entities
    assert entry._plain_text() == 'Tom & Jerry <3'     # real characters in the title
    assert '&amp;' not in entry._plain_text()


def test_newlines_become_breaks():
    page = _parse_fixture()
    carol = next(e for e in page.entries if e.screen_name == 'carol')
    assert '<br>' in carol.text_html


def test_longform_note_text_is_preferred():
    page = _parse_fixture()
    nina = next(e for e in page.entries if e.screen_name == 'nina')
    assert 'full longform note body' in nina.text_html
    assert 'truncated' not in nina.text_html.split('full longform')[0]


def test_media_tco_link_is_stripped_from_text():
    page = _parse_fixture()
    erin = next(e for e in page.entries if e.screen_name == 'erin')
    assert 'Check out this view' in erin.text_html
    assert 't.co/' not in erin.text_html


def test_entries_sorted_newest_first():
    page = _parse_fixture()
    dates = [e.date for e in page.entries]
    assert dates == sorted(dates, reverse=True)


def test_to_feed_emits_valid_atom():
    page = _parse_fixture()
    atom = page.to_feed("https://feeds.example.com/feeds/x").decode('utf-8')
    selector = parsel.Selector(text=atom, type='xml',
                               namespaces={'a': 'http://www.w3.org/2005/Atom'})
    titles = selector.xpath('//a:feed/a:entry/a:title/text()').getall()
    assert len(titles) == 10
    # the expanded link survives into the rendered <content>
    assert 'example.com/schedules/holiday-service' in atom


# --- photos (M2) -------------------------------------------------------------

def _photo(n, alt=''):
    return {'type': 'photo', 'url': f'https://pbs.twimg.com/media/PHOTO{n}.jpg',
            'alt': alt, 'link': f'https://x.com/u/status/1/photo/{n}'}


def _entry_with_photos(photos):
    return XEntry(rest_id='1', screen_name='u', name='U',
                  date=datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc),
                  text='hello', media=photos)


def test_single_photo_renders_rounded_img():
    page = _parse_fixture()
    erin = next(e for e in page.entries if e.screen_name == 'erin')
    content = erin.render_content()
    assert '<img ' in content
    assert 'https://pbs.twimg.com/media/FAKEPHOTO1.jpg' in content
    assert 'border-radius:' in content


def test_photo_alt_text_is_rendered():
    entry = _entry_with_photos([_photo(1, alt='a scenic mountain view')])
    assert 'alt="a scenic mountain view"' in entry.render_content()


def test_multi_photo_grid_layout():
    entry = _entry_with_photos([_photo(i) for i in range(1, 5)])
    content = entry.render_content()
    assert 'display:grid' in content
    assert content.count('<img ') == 4


def test_three_photo_layout_tall_left_cell_is_on_anchor():
    entry = _entry_with_photos([_photo(i) for i in range(1, 4)])
    content = entry.render_content()
    # the row span must sit on the grid item (the <a>), not the <img>.
    assert re.search(r'<a [^>]*grid-row:1 / span 2', content)
    assert not re.search(r'<img [^>]*grid-row', content)


def test_photos_routed_through_image_proxy_keep_their_query_string():
    page = _parse_fixture()
    erin = next(e for e in page.entries if e.screen_name == 'erin')
    photo = next(m for m in erin.media if m['type'] == 'photo')
    photo['url'] = 'https://pbs.twimg.com/media/FAKEPHOTO1?format=jpg&name=large'
    content = erin.render_content(
        image_proxies={'pbs.twimg.com': 'https://feeds.example.com/imageproxy'})
    src = parsel.Selector(content).xpath('//img/@src').get()
    assert src.startswith('https://feeds.example.com/imageproxy?')
    assert parse_qs(urlparse(src).query) == {'uri': [photo['url']]}


# --- videos & GIFs (M3) ------------------------------------------------------

def test_video_renders_player_with_highest_bitrate_mp4():
    page = _parse_fixture()
    frank = next(e for e in page.entries if e.screen_name == 'frank')
    content = frank.render_content()
    assert '<video ' in content
    assert 'controls' in content
    assert 'autoplay' not in content  # videos must not autoplay (only GIFs do)
    assert 'type="video/mp4"' in content
    assert 'poster=' in content
    # the top-bitrate variant wins over the low one (and the HLS manifest)
    assert 'HIGH.mp4' in content
    assert 'LOW.mp4' not in content
    assert '.m3u8' not in content


def test_video_uses_aspect_ratio():
    page = _parse_fixture()
    frank = next(e for e in page.entries if e.screen_name == 'frank')
    assert 'aspect-ratio:16 / 9' in frank.render_content()


def test_animated_gif_autoplays_muted_and_loops():
    page = _parse_fixture()
    grace = next(e for e in page.entries if e.screen_name == 'grace')
    content = grace.render_content()
    assert '<video ' in content
    for attr in ('autoplay', 'loop', 'muted', 'playsinline'):
        assert attr in content
    assert 'GIF.mp4' in content
    # GIFs have no scrubber/controls, like X
    assert 'controls' not in content


def test_video_media_tco_stripped_from_text():
    page = _parse_fixture()
    frank = next(e for e in page.entries if e.screen_name == 'frank')
    assert 'New trailer is live' in frank.text_html
    assert 't.co/' not in frank.text_html


def test_best_mp4_picks_highest_bitrate():
    variants = [
        {'content_type': 'video/mp4', 'bitrate': 256000, 'url': 'low.mp4'},
        {'content_type': 'application/x-mpegURL', 'url': 'playlist.m3u8'},
        {'content_type': 'video/mp4', 'bitrate': 2176000, 'url': 'high.mp4'},
    ]
    assert XPage._best_mp4(variants) == 'high.mp4'


def test_best_mp4_none_when_no_mp4():
    assert XPage._best_mp4([{'content_type': 'application/x-mpegURL', 'url': 'p.m3u8'}]) is None


# --- quote tweets (M4) -------------------------------------------------------

def test_quote_tweet_renders_nested_card():
    page = _parse_fixture()
    heidi = next(e for e in page.entries if e.screen_name == 'heidi')
    content = heidi.render_content()
    assert "<blockquote class='x-quote'" in content
    assert '@ivan' in content
    assert 'The original take everyone is quoting.' in content
    # the quoted tweet's own photo renders inside the card
    assert 'FAKEPHOTO9.jpg' in content


def test_quote_link_stripped_from_outer_text():
    page = _parse_fixture()
    heidi = next(e for e in page.entries if e.screen_name == 'heidi')
    assert heidi.text_html == 'Strongly agree with this'
    assert 't.co/quote1' not in heidi.text_html
    # the quoted permalink must not be duplicated as an inline link in the outer text
    assert 'x.com/ivan/status' not in heidi.text_html


def test_quote_is_one_level_deep():
    page = _parse_fixture()
    heidi = next(e for e in page.entries if e.screen_name == 'heidi')
    assert heidi.quoted is not None
    assert heidi.quoted.quoted is None  # the nested card carries no further quote card


# --- retweets / reposts (M5) -------------------------------------------------

def test_repost_renders_original_attributed_to_reposter():
    page = _parse_fixture()
    repost = next(e for e in page.entries if e.reposted_by)
    content = repost.render_content()
    assert repost.reposted_by == 'Judy Example'
    # classic RT: title names the ORIGINAL author; the reposter is the entry author
    assert repost.title.startswith('RT @kevin: ')
    assert 'Original content worth reposting' in repost.title
    assert repost.author == 'Judy Example'             # reposter in the author field
    assert repost.author_uri == 'https://x.com/judy'
    # identity (link -> Atom id -> de-dup key) is the repost event, not the original
    assert repost.link == 'https://x.com/judy/status/1000000000000000009'
    assert repost.link != 'https://x.com/kevin/status/1000000000000000021'
    # the rendered content is still the original (kevin): title/screen_name name it
    assert repost.screen_name == 'kevin'
    # no body repost header (the RT notation in the title covers it)
    assert 'x-repost' not in content
    assert 'Original content worth reposting' in content
    assert 'FAKEPHOTO2.jpg' in content     # original's media
    assert 'RT @kevin' not in content      # no raw RT stub leaks through


def test_repost_surfaces_at_repost_time_not_original_time():
    page = _parse_fixture()
    repost = next(e for e in page.entries if e.reposted_by)
    # judy reposted Jun 24; kevin authored Jun 22 -> entry uses the repost time
    assert repost.date == datetime.datetime(2026, 6, 24, 10, 0, tzinfo=datetime.timezone.utc)


def test_repost_of_a_quote_renders_inner_card():
    page = _parse_fixture()
    repost = next(e for e in page.entries if e.reposted_by)
    assert repost.quoted is not None
    content = repost.render_content()
    assert "<blockquote class='x-quote'" in content
    assert '@ivan' in content


def _tweet_result(rest_id, screen, text):
    return {"__typename": "Tweet", "rest_id": rest_id,
            "core": {"user_results": {"result": {"core": {"screen_name": screen, "name": screen}}}},
            "legacy": {"full_text": text, "id_str": rest_id,
                       "created_at": "Wed Jun 24 12:00:00 +0000 2026", "entities": {}}}


def _tweet_entry(entry_id, result):
    return {"entryId": entry_id, "content": {"entryType": "TimelineTimelineItem",
            "itemContent": {"itemType": "TimelineTweet", "tweet_results": {"result": result}}}}


def test_parse_timeline_dedupes_by_link():
    # the same tweet appearing twice (e.g. directly and via a repost) -> one entry
    result = _tweet_result("999", "alice", "hello")
    timeline = {"data": {"home": {"home_timeline_urt": {"instructions": [
        {"type": "TimelineAddEntries",
         "entries": [_tweet_entry("tweet-999a", result), _tweet_entry("tweet-999b", result)]}]}}}}
    entries = XPage(dict(BASE_CONFIG)).parse_timeline(timeline)
    assert len(entries) == 1


def test_repost_and_direct_original_are_distinct_events():
    # a repost is keyed on the repost event, so it does NOT collapse into the original
    original = _tweet_result("111", "alice", "hello world")
    repost = _tweet_result("222", "bob", "RT @alice: hello world")
    repost["legacy"]["retweeted_status_result"] = {"result": original}
    timeline = {"data": {"home": {"home_timeline_urt": {"instructions": [
        {"type": "TimelineAddEntries",
         "entries": [_tweet_entry("tweet-111", original), _tweet_entry("tweet-222", repost)]}]}}}}
    entries = XPage(dict(BASE_CONFIG)).parse_timeline(timeline)
    links = {e.link for e in entries}
    assert len(entries) == 2
    assert 'https://x.com/alice/status/111' in links   # the direct original
    assert 'https://x.com/bob/status/222' in links     # bob's repost event


# --- transaction id (M6) -----------------------------------------------------

class _FakeResp:
    def __init__(self, status_code=200, json_data=None):
        self.status_code = status_code
        self.text = ''
        self._json = json_data if json_data is not None else {
            "data": {"home": {"home_timeline_urt": {"instructions": []}}}}

    def json(self):
        return self._json


class _FakeSigner:
    def __init__(self, tid, operational=True):
        self._tid = tid
        self._operational = operational
        self.reset_calls = 0

    def transaction_id(self, method, path):
        return self._tid

    def is_operational(self):
        return self._operational

    def reset(self):
        self.reset_calls += 1


def _post_page(headers_sink, responses):
    def fake_post(url, headers=None, **kwargs):
        headers_sink.append(headers)
        return responses.pop(0)
    return fake_post


def test_generated_transaction_id_is_injected():
    page = XPage(dict(BASE_CONFIG, method='POST',
                      headers={'x-client-transaction-id': 'STATIC'}))
    page.signer = _FakeSigner('DYNAMIC')
    sent = []
    with mock.patch('lib.x_atomizer.requests.post',
                    side_effect=_post_page(sent, [_FakeResp()])):
        page.fetch()
    assert sent[0]['x-client-transaction-id'] == 'DYNAMIC'


def test_static_transaction_id_used_when_generation_unavailable():
    page = XPage(dict(BASE_CONFIG, method='POST',
                      headers={'x-client-transaction-id': 'STATIC'}))
    page.signer = _FakeSigner(None, operational=False)
    sent = []
    with mock.patch('lib.x_atomizer.requests.post',
                    side_effect=_post_page(sent, [_FakeResp()])):
        page.fetch()
    assert sent[0]['x-client-transaction-id'] == 'STATIC'


def test_fetch_rebuilds_and_retries_once_on_403():
    page = XPage(dict(BASE_CONFIG, method='POST', headers={}))
    signer = _FakeSigner('DYNAMIC')
    page.signer = signer
    sent = []
    responses = [_FakeResp(status_code=403), _FakeResp(status_code=200)]
    with mock.patch('lib.x_atomizer.requests.post',
                    side_effect=_post_page(sent, responses)):
        page.fetch()
    assert signer.reset_calls == 1   # rebuilt after the 403
    assert len(sent) == 2            # retried exactly once


def test_signer_returns_none_when_client_cannot_build():
    signer = XTransactionSigner()
    with mock.patch.object(XTransactionSigner, '_build_client', return_value=None):
        assert signer.transaction_id('POST', '/i/api/graphql/x/HomeLatestTimeline') is None
        assert signer.is_operational() is False


def test_signer_returns_none_when_generation_raises():
    class _BadClient:
        def generate_transaction_id(self, method, path):
            raise RuntimeError("boom")

    signer = XTransactionSigner()
    with mock.patch.object(XTransactionSigner, '_build_client', return_value=_BadClient()):
        assert signer.transaction_id('POST', '/x') is None
        assert signer.is_operational() is True  # client built; only generation failed


# --- cursor pagination (M7) --------------------------------------------------

def _timeline_page(tweet_results, bottom_cursor=None):
    entries = [_tweet_entry(f"tweet-{r['rest_id']}", r) for r in tweet_results]
    if bottom_cursor is not None:
        entries.append({"entryId": f"cursor-bottom-{bottom_cursor}",
                        "content": {"entryType": "TimelineTimelineCursor",
                                    "cursorType": "Bottom", "value": bottom_cursor}})
    return {"data": {"home": {"home_timeline_urt": {"instructions": [
        {"type": "TimelineAddEntries", "entries": entries}]}}}}


def _paginating_page(pages):
    """A fake requests.post that returns successive pages and records the cursor sent."""
    sent_cursors = []
    state = {"i": 0}

    def fake_post(url, headers=None, json=None, **kwargs):
        sent_cursors.append((json or {}).get('variables', {}).get('cursor'))
        page = pages[state["i"]]
        state["i"] += 1
        return _FakeResp(json_data=page)
    return fake_post, sent_cursors


def test_fetch_follows_bottom_cursor_and_respects_max_posts():
    page = XPage(dict(BASE_CONFIG, method='POST', count=2, max_posts=3))
    page.signer = _FakeSigner(None, operational=False)
    pages = [
        _timeline_page([_tweet_result("1", "a", "one"), _tweet_result("2", "b", "two")], "CUR1"),
        _timeline_page([_tweet_result("3", "c", "three"), _tweet_result("4", "d", "four")], "CUR2"),
    ]
    fake_post, sent_cursors = _paginating_page(pages)
    with mock.patch('lib.x_atomizer.requests.post', side_effect=fake_post):
        entries = page.fetch()
    assert sent_cursors == [None, "CUR1"]   # page 1 unpaged; page 2 uses the bottom cursor
    assert len(entries) == 3                # collected 4, trimmed to max_posts


def test_fetch_dedupes_overlap_across_pages():
    page = XPage(dict(BASE_CONFIG, method='POST', count=2, max_posts=10))
    page.signer = _FakeSigner(None, operational=False)
    pages = [
        _timeline_page([_tweet_result("1", "a", "one"), _tweet_result("2", "b", "two")], "CUR1"),
        # page 2 repeats tweet 2 and has no further cursor -> stop after it
        _timeline_page([_tweet_result("2", "b", "two"), _tweet_result("3", "c", "three")], None),
    ]
    fake_post, _ = _paginating_page(pages)
    with mock.patch('lib.x_atomizer.requests.post', side_effect=fake_post):
        entries = page.fetch()
    links = [e.link for e in entries]
    assert len(entries) == 3            # 1, 2, 3 -- the overlapping 2 is not doubled
    assert len(set(links)) == 3


def test_fetch_stops_when_no_bottom_cursor():
    page = XPage(dict(BASE_CONFIG, method='POST', count=5, max_posts=50))
    page.signer = _FakeSigner(None, operational=False)
    pages = [_timeline_page([_tweet_result("1", "a", "only page")], None)]
    fake_post, sent_cursors = _paginating_page(pages)
    with mock.patch('lib.x_atomizer.requests.post', side_effect=fake_post):
        entries = page.fetch()
    assert len(sent_cursors) == 1       # single request; no cursor -> no more pages
    assert len(entries) == 1


# --- robustness (M8) ---------------------------------------------------------

def test_tombstone_entries_are_skipped():
    good = _tweet_result("1", "alice", "hello")
    tombstone = {"__typename": "TweetTombstone", "tombstone": {"text": {"text": "unavailable"}}}
    timeline = {"data": {"home": {"home_timeline_urt": {"instructions": [
        {"type": "TimelineAddEntries", "entries": [
            _tweet_entry("tweet-1", good), _tweet_entry("tweet-2", tombstone)]}]}}}}
    entries = XPage(dict(BASE_CONFIG)).parse_timeline(timeline)
    assert len(entries) == 1
    assert entries[0].screen_name == "alice"


def test_malformed_entry_is_skipped_not_fatal():
    good = _tweet_result("1", "alice", "hello")
    bad = _tweet_result("2", "bob", "boom")
    bad["legacy"]["created_at"] = "garbage-not-a-date"   # dateutil.parse raises
    timeline = {"data": {"home": {"home_timeline_urt": {"instructions": [
        {"type": "TimelineAddEntries", "entries": [
            _tweet_entry("tweet-1", good), _tweet_entry("tweet-2", bad)]}]}}}}
    entries = XPage(dict(BASE_CONFIG)).parse_timeline(timeline)
    assert len(entries) == 1
    assert entries[0].screen_name == "alice"


def _fetch_expecting_error(status_code):
    page = XPage(dict(BASE_CONFIG, method='POST', headers={}))
    page.signer = _FakeSigner(None, operational=False)   # no rebuild/retry
    with mock.patch('lib.x_atomizer.requests.post',
                    side_effect=_post_page([], [_FakeResp(status_code=status_code)])):
        try:
            page.fetch()
        except Exception as exc:
            return str(exc)
    raise AssertionError("fetch should have raised")


def test_403_raises_actionable_error():
    message = _fetch_expecting_error(403)
    assert '403' in message
    assert 'x_curl_import' in message   # points at re-capturing the curl


def test_429_error_mentions_rate_limit():
    message = _fetch_expecting_error(429)
    assert '429' in message
    assert 'rate-limited' in message.lower()


# --- curl importer -----------------------------------------------------------

SAMPLE_CURL = (
    "Bonaparte:~ user$ curl "
    "'https://x.com/i/api/graphql/ABC123/HomeLatestTimeline"
    "?variables=%7B%22count%22%3A20%2C%22withCommunity%22%3Atrue%7D"
    "&features=%7B%22rweb_tipjar_consumption_enabled%22%3Afalse%7D"
    "&fieldToggles=%7B%22withArticleRichContentState%22%3Afalse%7D' "
    "-X 'GET' "
    "-H 'Authorization: Bearer SECRET' "
    "-H 'x-csrf-token: csrftoken' "
    "-H 'Cookie: auth_token=aaa; ct0=csrftoken' "
    "--compressed"
)


def test_parse_curl_extracts_endpoint_and_params():
    config = parse_curl(SAMPLE_CURL)
    assert config['feed_type'] == 'twitter'
    assert config['uri'] == 'https://x.com/i/api/graphql/ABC123/HomeLatestTimeline'
    assert config['query_id'] == 'ABC123'
    assert config['operation'] == 'HomeLatestTimeline'
    assert config['method'] == 'GET'
    assert config['variables'] == {"count": 20, "withCommunity": True}
    assert config['features'] == {"rweb_tipjar_consumption_enabled": False}
    assert config['field_toggles'] == {"withArticleRichContentState": False}


def test_parse_curl_collects_headers_and_cookie():
    config = parse_curl(SAMPLE_CURL)
    headers = config['headers']
    assert headers['Authorization'] == 'Bearer SECRET'
    assert headers['x-csrf-token'] == 'csrftoken'
    assert 'auth_token=aaa' in headers['Cookie']
    # X media hotlinks fine, so the importer does not proxy images by default.
    assert 'image_proxy_domains' not in config


def test_parse_curl_cookie_flag_merges_into_headers():
    curl = ("curl 'https://x.com/i/api/graphql/Z/HomeLatestTimeline?variables=%7B%7D&features=%7B%7D' "
            "-b 'auth_token=zzz; ct0=tok'")
    config = parse_curl(curl)
    assert 'auth_token=zzz' in config['headers']['Cookie']


POST_CURL = (
    "curl 'https://x.com/i/api/graphql/g9N/HomeLatestTimeline' "
    "-H 'Content-Type: application/json' "
    "-H 'Authorization: Bearer SECRET' "
    "--data-raw '{\"variables\":{\"count\":20,\"includePromotedContent\":true},"
    "\"features\":{\"rweb_tipjar_consumption_enabled\":false},\"queryId\":\"g9N\"}'"
)


def test_parse_curl_handles_post_body():
    config = parse_curl(POST_CURL)
    assert config['method'] == 'POST'
    assert config['uri'] == 'https://x.com/i/api/graphql/g9N/HomeLatestTimeline'
    assert config['variables'] == {"count": 20, "includePromotedContent": True}
    assert config['features'] == {"rweb_tipjar_consumption_enabled": False}
    assert config['query_id'] == 'g9N'


def test_post_payload_injects_count_and_query_id():
    config = parse_curl(POST_CURL)
    config['count'] = 40
    page = XPage(config)
    payload = page._build_payload(cursor="CURSOR123")
    assert payload['queryId'] == 'g9N'
    assert payload['variables']['count'] == 40
    assert payload['variables']['cursor'] == 'CURSOR123'
    assert payload['variables']['includePromotedContent'] is True
