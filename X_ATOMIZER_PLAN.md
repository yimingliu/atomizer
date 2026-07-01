# X Atomizer Plan — Following home timeline → Atom

## Context

Atomizer turns web pages / JSON APIs into Atom/RSS feeds through the `Page`/`Entry`
abstraction in [lib/atomizer.py](lib/atomizer.py). The X integration in
[lib/x_atomizer.py](lib/x_atomizer.py) is a stub: `XEntry.from_entry_dict` and
`XPage.parse_tweet` return empty objects, the app wiring is commented out
([app.py:53](app.py#L53)), and the hard-coded endpoint/headers target the old
`twitter.com` `HomeLatestTimeline` POST that no longer matches reality.

**Goal:** render each post in the **Following (chronological)** home timeline as an
Atom entry, with quote tweets and retweets nested and formatted inside the entry,
photos shown as images, and videos/GIFs shown as inline players.

### Live data shape (from `data/x.sample.txt`, now a real `HomeLatestTimeline` capture)

`GET https://x.com/i/api/graphql/<queryId>/HomeLatestTimeline` with `variables` and
`features` as URL-encoded JSON query params. The captured page held **91 entries:
20 retweets, 7 quotes, 26 photos, 5 videos, 1 animated_gif, 9 promoted**. Confirmed
structure:

- Body: `data.home.home_timeline_urt.instructions[]`; tweets live in the instruction
  whose `type == "TimelineAddEntries"` (the current stub wrongly assumes `[0]`).
- Entry: `content.entryType == "TimelineTimelineItem"`,
  `content.itemContent.itemType == "TimelineTweet"`, tweet at
  `content.itemContent.tweet_results.result`.
- Result `__typename` is `Tweet` or `TweetWithVisibilityResults` (unwrap `.tweet`);
  skip tombstones/unavailable.
- **Author moved** to `result.core.user_results.result.core`
  (`screen_name`, `name`); avatar at `...result.avatar.image_url`. `legacy.*` author
  fields are `None` — read the new shape with a `legacy` fallback.
- Text: `legacy.full_text`; longform posts use
  `note_tweet.note_tweet_results.result.text`.
- Media: `legacy.extended_entities.media[]`, `type` ∈ {photo, video, animated_gif}.
  Photos → `media_url_https`. Video/GIF → `video_info.variants[]` (pick highest
  `video/mp4`; GIF is a single muted mp4), poster = `media_url_https`. Each media's
  trailing t.co `url` also appears in `full_text` and must be stripped.
- **Quote**: `quoted_status_result.result` (+ `legacy.quoted_status_permalink`).
- **Retweet/repost**: outer tweet author is the reposter, `full_text` is
  `RT @orig: …`, original at `legacy.retweeted_status_result.result`. An original can
  itself carry media or a nested quote. (`socialContext` was empty in the sample —
  detect reposts via `retweeted_status_result`, not socialContext.)
- Link entities: `legacy.entities.urls[]` (`url` → `expanded_url`/`display_url`);
  mentions/hashtags in `legacy.entities`.
- Pagination: `cursor-top-*` / `cursor-bottom-*` entries carry `value`.
- Promoted: entryId contains `promoted` — skip.

### Cross-cutting design decisions

- **Architecture:** keep the `Page`/`Entry` pattern. Rewrite
  [lib/x_atomizer.py](lib/x_atomizer.py); make one small, backward-compatible base
  refactor; wire into `app.py`; add a curl-import CLI and tests.
- **Base refactor (compatible):** `to_feed` hard-codes
  `entry.generate_image_html(...) + "\n" + entry.content_html`
  ([lib/atomizer.py:215](lib/atomizer.py#L215)). Extract into
  `Entry.render_content(self, image_proxies=None)` returning today's exact string
  (no change for HTML/JSON feeds); `to_feed` calls it. `XEntry` overrides it to
  control layout (text → media → nested quote/RT) while still receiving the proxy
  map.
- **Credentials:** the login cookies (`auth_token`, `ct0`/csrf, bearer) live in the
  feed config JSON; a CLI helper parses a pasted curl (file arg **or** stdin) into
  that config. Re-paste a fresh **Following-tab** curl to rotate them. The
  `x-client-transaction-id` is **not** captured — it is generated at runtime (M2).
- **Video rendering:** inline HTML5 `<video controls poster>` with the best mp4
  `<source>` and a "Watch on X" link fallback.
- **Volume:** `variables.count` controls page size and can be raised (X effectively
  caps a page ~40–50). To never miss posts we raise `count` **and** follow
  `cursor-bottom` up to `max_posts` (default 100). Readers dedupe by entry id, so
  overlapping fetches close any gap when fewer than that arrive between polls.

---

## Milestones

Each milestone is independently shippable and testable. Fixtures come from
`data/x.sample.txt` (strip the curl preamble: parse from `s.find('{"data"')`).
Test style follows [tests/test_json_atomizer.py](tests/test_json_atomizer.py).

### M1 — Plumbing + text-only feed (MVP) ✅ shipped

Produce a valid Atom feed of text posts from the Following timeline.

- **Base:** add `Entry.render_content` and call it in `to_feed`
  ([lib/atomizer.py](lib/atomizer.py)).
- **`XPage`:** config-driven request — endpoint/`variables`/`features`/`headers`/
  `method` all from `config` (no hard-coded creds). **Method-aware:** Following
  (`HomeLatestTimeline`) is a **POST** with a JSON body
  `{variables, features, queryId}`; For You (`HomeTimeline`) is a **GET** with those
  as query params — `XPage` handles both. Force `Accept-Encoding: gzip, deflate`
  (drop `br`/`zstd`) and strip captured `Content-Length`. `parse_timeline` iterates
  **every** `TimelineAddEntries` instruction, skipping promoted / cursor /
  non-`TimelineTweet` entries.
- **`XEntry` / `parse_tweet`:** unwrap `TweetWithVisibilityResults`, skip
  tombstones; author from new `core` shape (legacy fallback); text from `note_tweet`
  when present else `legacy.full_text`; `_linkify` (expand t.co via `entities.urls`,
  linkify `@`/`#`, `\n`→`<br>`); permalink `https://x.com/<handle>/status/<rest_id>`;
  `created_at` via `dateutil.parser`; title `"<Name> (@handle): <~80 chars>"`.
- **App wiring:** import `x_atomizer`; enable branch at
  [app.py:53](app.py#L53) (`'twitter' in feed_type or feed_type == 'x'`).
- **curl-import CLI** `tools/x_curl_import.py` (standalone, no Flask): `shlex`-tokenize
  a pasted curl from file arg/stdin; extract base URI + queryId + operation +
  `variables`/`features` from **either the `--data-raw` POST body or the URL query**,
  all `-H` headers + cookie; emit a feed config
  (`feed_type`, `uri`, `headers`, `variables`, `features`, `count`, `max_posts`,
  `image_proxy_domains:["pbs.twimg.com"]`, `title`) to stdout or
  `config/feeds/<name>.json`.
- **Tests:** fixture → expected text-entry count, promoted skipped, author from
  `core`, permalink, title, t.co expansion. CLI test: sample curl → config dict.
- **Done when:** `python tools/x_curl_import.py --name x < curl.txt` then
  `/feeds/x` returns valid Atom with text posts.

### M2 — Photos

- Parse `photo` media; `render_content` emits an image block; strip media t.co URLs
  from text; route `pbs.twimg.com` through the existing `image_proxy_domains` →
  `/imageproxy` path (reuse `generate_image_html` proxy URL construction,
  [lib/atomizer.py:35](lib/atomizer.py#L35)); also set `self.image` for the whitelist.
  Mirror X's media look as closely as feed-embedded HTML allows: rounded-corner
  images, `alt` from `ext_alt_text`, and a CSS-grid gallery for 2–4 photos (inline
  styles, since readers strip `<style>`/classes).
- **Tests:** photo entry → `content_html` contains `<img src=...>`; trailing media
  t.co removed from text; proxied URL when `image_proxy_domains` set.

### M3 — Videos & GIFs

- Parse `video` / `animated_gif` `video_info.variants`; pick highest-bitrate
  `video/mp4`; poster = `media_url_https`. Render inline
  `<video controls poster=...><source src=best.mp4 type=video/mp4>
  <a href=tweet>Watch on X</a></video>`. GIF → looping/muted/autoplay video.
- **Tests:** video entry → `<video>`/`<source>` with the top-bitrate mp4; gif entry
  renders a video element.

### M4 — Quote tweets nested

- Parse `quoted_status_result.result` into a nested `XEntry`; render
  `<blockquote class="x-quote">` with quoted author link, text, and its media. One
  level deep (deeper quotes render as a link).
- **Tests:** quote entry → blockquote containing quoted author handle + quoted media;
  outer text still present.

### M5 — Retweets / reposts nested

- Detect `legacy.retweeted_status_result.result`; render a `🔁 @reposter reposted`
  header followed by the original's full content (author, text, media, and the
  original's own quote if present). Title becomes `"RT @orig: …"`. Use the original's
  timestamp/permalink for the entry id to avoid duplicate-looking ids on re-poll
  (decision point: id by outer repost vs original — default to original's permalink).
- **Tests:** retweet entry → repost header + original author + original media;
  retweet-of-a-quote renders the inner quote blockquote.

### M6 — Dynamic `x-client-transaction-id` (anti-bot header) ✅ shipped

Replace the captured header with runtime generation, using
[`XClientTransaction`](https://github.com/iSarabjitDhiman/XClientTransaction).
Implemented in [lib/x_transaction.py](lib/x_transaction.py) (`XTransactionSigner`) and
wired into `XPage._request_headers`; live-verified fetching with the captured id
removed. The captured header remains as a fallback.

- Add deps `XClientTransaction` + `bs4` to [requirements.txt](requirements.txt).
- New helper (e.g. `lib/x_transaction.py` or a `XPage` method): lazily build a
  `ClientTransaction` from a **guest** session — `generate_headers()` →
  `GET https://x.com/home` (bs4) → `get_ondemand_file_url(...)` →
  `GET ondemand.s` (text) → `ClientTransaction(home, ondemand)`. Cache it on the page
  instance; the public key material needs no login cookies.
- Per request, inject
  `x-client-transaction-id = ct.generate_transaction_id(method, urlparse(uri).path)`.
- **Refresh policy:** init once per fetch run; re-init on `403/404` (key rotation).
  **Graceful fallback** to a static `config['headers']['x-client-transaction-id']`
  (if present) when the library is missing or init fails, so M1 keeps working.
- **Tests:** mock `x.com/home` + `ondemand.s` → generator returns a non-empty id and
  is reused across calls; `fetch()` injects the header; fallback path when the lib is
  unavailable.

### M7 — Cursor pagination + volume controls ✅ shipped

- Override `fetch()`: loop injecting `variables.count` (default 40) and
  `variables.cursor` (omit page 1); after each page read `cursor-bottom` `value` for
  the next. **Stop** when collected ≥ `max_posts` (default 100), a page yields no new
  tweets, no bottom cursor, or a `max_pages` safety cap. Sort by date desc.
  (Independent of M2–M6; can be pulled forward — directly serves "don't miss posts".)
- **Tests:** mock two `requests` responses → paginates then stops; respects
  `max_posts`; de-dupes overlap by rest_id.

### M8 — Robustness, docs, rotation ✅ shipped

- Skip `TweetTombstone`/unavailable gracefully (already via `_unwrap_result`) and make
  per-entry parsing defensive so one malformed entry can't fail the page. Actionable
  errors on `401/403/429` (point at re-capturing the curl / rate-limit guidance) via
  `_fetch_error_message`. Updated [README.md](README.md) with X mode + the curl-import
  workflow, the transaction-id/rotation note, and the read-budget guidance. (No
  `config/feeds/tw.json` to remove — feed configs are git-ignored, not tracked.)
- **Tests:** tombstone + malformed entries skipped without crashing; `403`/`429`
  raise actionable messages.

### M9 — Feed state store + HTTP conditional caching (general, not X-specific)

**Context.** The app is stateless, so every reader poll re-fetches the source and
regenerates the feed. That means we can't honor `If-None-Match`/`If-Modified-Since`
(never return `304`), can't cap upstream fetches, and re-read the same posts each poll
— which burns X's per-day read budget and wastes bandwidth for HTML/JSON feeds. A
tiny, **DB-free per-feed state store** (a JSON file in Flask's `instance/`, atomic
writes, shared across Passenger workers, no server) unlocks standard HTTP caching for
*every* feed type, with the X `sortIndex` watermark as one consumer. Single-user
deployment (Passenger + nginx): `instance/` must be writable by the app user.

Shippable in sub-milestones:

#### M9a — State store foundation
- `lib/feed_state.py`: `FeedStateStore(instance_path)` with `get(feed_id)` /
  `set(feed_id, data)`, backed by `instance/feed_state.json` (atomic `os.replace`;
  returns `{}` on missing/corrupt). Namespaced per feed so features coexist:
  `{feed_id: {"http": {...}, "x": {...}}}`. Large cached feed bodies live as separate
  blobs under `instance/cache/{feed_id}` to keep the metadata file small.
- **Tests:** get/set round-trip; atomic write leaves no torn file; missing/corrupt → `{}`.

#### M9b — Outbound conditional caching + response TTL (reader-facing) — the budget win
- In [app.py](app.py) `make_feed`, wrap generation:
  - **Content-derived strong `ETag`** = hash over sorted entry ids + their `updated`
    times (not the raw body). Requires `to_feed` to set the feed-level `updated`
    deterministically to the max entry date (feedgen currently defaults it to "now",
    which would make the ETag volatile).
  - Response headers `ETag`, `Last-Modified` (max entry date), `Cache-Control: max-age`.
  - Honor request `If-None-Match`/`If-Modified-Since` → `304 Not Modified`.
  - **Min-refresh TTL** (`ttl_seconds` per feed): within the window serve the cached
    body (or `304` on ETag match) **without hitting upstream** — caps X reads
    regardless of poll frequency. Default off (no `ttl_seconds`) = today's behavior.
- State: `http.etag`, `http.last_modified`, `http.fetched_at`; body in `instance/cache/`.
- **Tests:** identical content → stable ETag across regenerations; `If-None-Match`
  match → 304; within TTL → cached served and upstream `fetch()` not called (mock);
  past TTL → refetch.

#### M9c — Inbound conditional GET (source-facing; HTML/JSON)
- Base `Page.fetch_page` sends `If-None-Match`/`If-Modified-Since` from stored source
  validators; on source `304`, reuse the cached feed (and `304` the reader). Store the
  source `ETag`/`Last-Modified` from each `200`. GET sources only; X GraphQL POST has
  no ETag → skipped.
- **Tests:** source `304` → cached feed reused, no re-parse; validators round-tripped.

#### M9d — X incremental fetch (watermark) — X consumer of the store
- Capture each entry's `sortIndex` (X's canonical timeline order) in `XPage`; expose
  the run's max as `newest_marker`. `make_feed` passes the stored watermark as
  `config['since']`; `XPage.fetch` stops paging once an entry's `sortIndex <= since`,
  pulling only genuinely-new posts (+ current-page overlap), cutting read consumption.
  Save the new max after a successful run. Robust for reposts (unlike `rest_id`/date).
- **Tests:** paging stops at the watermark; watermark advances; first run (no
  watermark) = full behavior.

#### Critical files (M9)
- `lib/feed_state.py` (new); [app.py](app.py) (caching, `304`, state read/save);
  [lib/atomizer.py](lib/atomizer.py) (deterministic feed `updated`, inbound conditional
  GET, `newest_marker` hook); [lib/x_atomizer.py](lib/x_atomizer.py) (`sortIndex`
  capture + since-stop); [README.md](README.md) (`ttl_seconds`, `incremental`).

#### Verification (M9)
- `curl -H 'If-None-Match: <etag>'` → `304`. Poll within TTL → upstream not hit
  (mock/log). X watermark → second poll fetches fewer pages.

---

## Critical files

- [lib/x_atomizer.py](lib/x_atomizer.py) — full rewrite (`XPage`, `XEntry`).
- [lib/atomizer.py](lib/atomizer.py) — add `Entry.render_content`; call in `to_feed`.
- `lib/x_transaction.py` — new; runtime `x-client-transaction-id` generator (M6).
- [app.py](app.py) — import + enable twitter/x branch.
- `tools/x_curl_import.py` — new curl→config CLI.
- [requirements.txt](requirements.txt) — add `XClientTransaction`, `bs4`.
- `tests/test_x_atomizer.py` — new tests (per milestone).
- `config/feeds/x.json` — generated by the importer; replaces `config/feeds/tw.json`.

## Reuse

- `Page.fetch_page`/`requests`, `ensure_tz_utc`, `to_feed`, RSS/podcast switches.
- `Entry` base fields + `image_proxy_domains` → `/imageproxy`
  ([app.py:106](app.py#L106), `generate_image_html` at
  [lib/atomizer.py:35](lib/atomizer.py#L35)).
- `dateutil.parser` for `created_at` (as in the JSON/HTML atomizers).

## Verification (end-to-end)

1. `pytest tests/test_x_atomizer.py` — offline, fixtures from the sample.
2. DevTools → copy the **Following** timeline request as cURL →
   `python tools/x_curl_import.py --name x < curl.txt` → writes `config/feeds/x.json`.
3. `python app.py`, open `http://127.0.0.1:8000/feeds/x`; confirm valid Atom with
   text, embedded photos, inline `<video>`, and nested quote/retweet blockquotes.

## Risks / notes

- **`x-client-transaction-id`** is per-request and signed; a captured static value
  works only transiently. **M6 solves this** by generating it at runtime
  ([XClientTransaction](https://github.com/iSarabjitDhiman/XClientTransaction)) from
  the public `x.com/home` + `ondemand.s` key material, re-initialized on `403`.
- Live calls use your real cookies; raising `count`/pagination increases
  rate-limit/ban exposure — defaults stay conservative (count 40, max_posts 100).
- Auth-token lifetime (your rotation question) is intentionally out of scope here.
