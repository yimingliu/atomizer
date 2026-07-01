#!/usr/bin/env python3
"""
Generate ``x_home_timeline.json`` — a SYNTHETIC X HomeLatestTimeline response used by
the test suite.

All handles, names, post text, ids, and media URLs are fabricated; no real timeline
data is committed. The JSON structure mirrors the live GraphQL payload (the field
paths ``XPage`` reads: ``core.user_results.result.core.{screen_name,name}``,
``legacy.{full_text,created_at,entities,extended_entities,quoted_status_result,
retweeted_status_result}``, ``note_tweet...``, ``video_info.variants``, etc.) so the
parser is exercised against realistically-shaped data.

Run ``python tests/fixtures/build_x_fixture.py`` to regenerate after editing.
"""
import json
import os

# Descending timestamps so the newest entry is first after the parser sorts.
_TIMES = [
    "Wed Jun 24 18:00:00 +0000 2026",
    "Wed Jun 24 17:00:00 +0000 2026",
    "Wed Jun 24 16:00:00 +0000 2026",
    "Wed Jun 24 15:00:00 +0000 2026",
    "Wed Jun 24 14:00:00 +0000 2026",
    "Wed Jun 24 13:00:00 +0000 2026",
    "Wed Jun 24 12:00:00 +0000 2026",
    "Wed Jun 24 11:00:00 +0000 2026",
    "Wed Jun 24 10:00:00 +0000 2026",
    "Wed Jun 24 09:00:00 +0000 2026",
]


def user(screen_name, name, uid):
    return {
        "__typename": "User",
        "rest_id": uid,
        "id": f"VXNlcjp{uid}",
        "core": {
            "created_at": "Mon Jan 02 00:00:00 +0000 2017",
            "name": name,
            "screen_name": screen_name,
        },
        "avatar": {"image_url": f"https://pbs.twimg.com/profile_images/{uid}/avatar_normal.jpg"},
        "is_blue_verified": False,
        "legacy": {},
    }


def photo(n):
    return {
        "type": "photo",
        "media_url_https": f"https://pbs.twimg.com/media/FAKEPHOTO{n}.jpg",
        "url": f"https://t.co/photo{n}",
        "expanded_url": f"https://x.com/erin/status/1000000000000000005/photo/{n}",
        "display_url": f"pic.x.com/photo{n}",
        "ext_alt_text": None,
        "original_info": {"width": 1200, "height": 800},
        "sizes": {"large": {"w": 1200, "h": 800}},
    }


def video():
    return {
        "type": "video",
        "media_url_https": "https://pbs.twimg.com/amplify_video_thumb/3000/img/POSTER.jpg",
        "url": "https://t.co/video1",
        "expanded_url": "https://x.com/frank/status/1000000000000000006/video/1",
        "display_url": "pic.x.com/video1",
        "video_info": {
            "aspect_ratio": [16, 9],
            "duration_millis": 30000,
            "variants": [
                {"content_type": "application/x-mpegURL", "url": "https://video.twimg.com/amplify_video/3000/pl/PLAYLIST.m3u8"},
                {"content_type": "video/mp4", "bitrate": 256000, "url": "https://video.twimg.com/amplify_video/3000/vid/240x135/LOW.mp4"},
                {"content_type": "video/mp4", "bitrate": 2176000, "url": "https://video.twimg.com/amplify_video/3000/vid/1280x720/HIGH.mp4"},
            ],
        },
    }


def gif():
    return {
        "type": "animated_gif",
        "media_url_https": "https://pbs.twimg.com/tweet_video_thumb/GIFPOSTER.jpg",
        "url": "https://t.co/gif1",
        "expanded_url": "https://x.com/grace/status/1000000000000000007/photo/1",
        "display_url": "pic.x.com/gif1",
        "video_info": {
            "aspect_ratio": [1, 1],
            "variants": [
                {"content_type": "video/mp4", "url": "https://video.twimg.com/tweet_video/GIF.mp4"},
            ],
        },
    }


def tweet(tweet_id, author, text, created, urls=None, mentions=None, hashtags=None,
          media=None, quoted=None, retweeted=None, note_text=None, quoted_permalink=None):
    legacy = {
        "created_at": created,
        "full_text": text,
        "id_str": tweet_id,
        "user_id_str": author["rest_id"],
        "conversation_id_str": tweet_id,
        "favorite_count": 0,
        "retweet_count": 0,
        "reply_count": 0,
        "quote_count": 0,
        "bookmark_count": 0,
        "lang": "en",
        "is_quote_status": bool(quoted),
        "entities": {
            "urls": urls or [],
            "user_mentions": mentions or [],
            "hashtags": hashtags or [],
            "symbols": [],
        },
    }
    if media:
        legacy["extended_entities"] = {"media": media}
        legacy["entities"]["media"] = media
    if quoted:
        legacy["quoted_status_id_str"] = quoted["rest_id"]
        legacy["quoted_status_permalink"] = quoted_permalink or {}
    if retweeted:
        legacy["retweeted_status_result"] = {"result": retweeted}

    result = {
        "__typename": "Tweet",
        "rest_id": tweet_id,
        "core": {"user_results": {"result": author}},
        "legacy": legacy,
        "source": "<a href=\"https://x.com\">X Web App</a>",
        "views": {"count": "0"},
    }
    if quoted:
        result["quoted_status_result"] = {"result": quoted}
    if note_text is not None:
        result["note_tweet"] = {
            "is_expandable": True,
            "note_tweet_results": {"result": {
                "id": "Tm90ZT0=",
                "text": note_text,
                "entity_set": {"urls": [], "user_mentions": [], "hashtags": [], "symbols": []},
            }},
        }
    return result


def tweet_entry(entry_id, result):
    return {
        "entryId": entry_id,
        "sortIndex": entry_id.split("-")[-1],
        "content": {
            "entryType": "TimelineTimelineItem",
            "itemContent": {"itemType": "TimelineTweet", "tweet_results": {"result": result}},
        },
    }


def cursor_entry(entry_id, cursor_type, value):
    return {
        "entryId": entry_id,
        "content": {"entryType": "TimelineTimelineCursor", "cursorType": cursor_type, "value": value},
    }


def build():
    alice = user("alice", "Alice Example", "2000000000000000001")
    bob = user("bob", "Bob Example", "2000000000000000002")
    carol = user("carol", "Carol Example", "2000000000000000003")
    nina = user("nina", "Nina Example", "2000000000000000004")
    erin = user("erin", "Erin Example", "2000000000000000005")
    frank = user("frank", "Frank Example", "2000000000000000006")
    grace = user("grace", "Grace Example", "2000000000000000007")
    heidi = user("heidi", "Heidi Example", "2000000000000000008")
    ivan = user("ivan", "Ivan Example", "2000000000000000009")
    judy = user("judy", "Judy Example", "2000000000000000010")
    kevin = user("kevin", "Kevin Example", "2000000000000000011")
    mallory = user("mallory", "Mallory Example", "2000000000000000012")
    sponsor = user("sponsor", "Sponsor Example", "2000000000000000099")

    link_entity = {
        "url": "https://t.co/abc123",
        "expanded_url": "https://www.example.com/schedules/holiday-service",
        "display_url": "example.com/schedules/holi…",
        "indices": [22, 45],
    }

    # 1 plain text
    t_alice = tweet("1000000000000000001", alice,
                    "Just shipped a new release today and could not be happier.",
                    _TIMES[0])
    # 2 text with an expandable t.co link
    t_bob = tweet("1000000000000000002", bob,
                  "Read our holiday schedule here https://t.co/abc123",
                  _TIMES[1], urls=[link_entity])
    # 3 mention + hashtag + newline
    t_carol = tweet("1000000000000000003", carol,
                    "Big thanks to @dave for the help!\n\nMore at #ExampleConf",
                    _TIMES[2],
                    mentions=[{"screen_name": "dave", "name": "Dave Example",
                               "id_str": "2000000000000000050", "indices": [14, 19]}],
                    hashtags=[{"text": "ExampleConf", "indices": [43, 55]}])
    # 4 longform note tweet (full_text is the truncated lead-in)
    t_nina = tweet("1000000000000000004", nina,
                   "A short lead-in that is truncated in legacy full_text…",
                   _TIMES[3],
                   note_text=("This is the full longform note body that exceeds the classic "
                              "length limit and should be preferred over the truncated "
                              "full_text when present."))
    # 5 photo
    t_erin = tweet("1000000000000000005", erin,
                   "Check out this view https://t.co/photo1",
                   _TIMES[4], media=[photo(1)])
    # 6 video
    t_frank = tweet("1000000000000000006", frank,
                    "New trailer is live https://t.co/video1",
                    _TIMES[5], media=[video()])
    # 7 animated gif
    t_grace = tweet("1000000000000000007", grace,
                    "this made me laugh https://t.co/gif1",
                    _TIMES[6], media=[gif()])
    # 8 quote tweet (quotes ivan, who has a photo)
    ivan_tweet = tweet("1000000000000000020", ivan,
                       "The original take everyone is quoting.",
                       _TIMES[7], media=[photo(9)])
    quote_link = {"url": "https://t.co/quote1",
                  "expanded_url": "https://x.com/ivan/status/1000000000000000020",
                  "display_url": "x.com/ivan/status/100…", "indices": [25, 48]}
    t_heidi = tweet("1000000000000000008", heidi,
                    "Strongly agree with this https://t.co/quote1",
                    _TIMES[7], urls=[quote_link], quoted=ivan_tweet,
                    quoted_permalink={"display": "x.com/ivan/status…",
                                      "expanded": "https://x.com/ivan/status/1000000000000000020",
                                      "url": "https://t.co/quote1"})
    # 9 retweet: judy reposts kevin. kevin's original is older than the repost, has a
    # photo, and itself quotes ivan -> exercises repost-of-a-quote + repost-time.
    kevin_quote_link = {"url": "https://t.co/kq", "indices": [40, 63],
                        "expanded_url": "https://x.com/ivan/status/1000000000000000020",
                        "display_url": "x.com/ivan/status/100…"}
    kevin_tweet = tweet("1000000000000000021", kevin,
                        "Original content worth reposting https://t.co/kq",
                        "Mon Jun 22 09:00:00 +0000 2026", media=[photo(2)],
                        urls=[kevin_quote_link], quoted=ivan_tweet,
                        quoted_permalink={"display": "x.com/ivan/status…",
                                          "expanded": "https://x.com/ivan/status/1000000000000000020",
                                          "url": "https://t.co/kq"})
    t_judy = tweet("1000000000000000009", judy,
                   "RT @kevin: Original content worth reposting https://t.co/kq",
                   _TIMES[8], retweeted=kevin_tweet,
                   mentions=[{"screen_name": "kevin", "name": "Kevin Example",
                              "id_str": kevin["rest_id"], "indices": [3, 9]}])
    # 10 visibility-wrapped tweet (exercises TweetWithVisibilityResults unwrap)
    t_mallory_inner = tweet("1000000000000000010", mallory,
                            "A post wrapped in visibility results.", _TIMES[9])
    t_mallory = {"__typename": "TweetWithVisibilityResults", "tweet": t_mallory_inner}

    # promoted (must be skipped)
    t_sponsor = tweet("1000000000000000088", sponsor,
                      "Buy our product now!", _TIMES[0])

    entries = [
        cursor_entry("cursor-top-1000000000000000100", "Top", "TOPCURSORVALUE"),
        tweet_entry("tweet-1000000000000000001", t_alice),
        tweet_entry("tweet-1000000000000000002", t_bob),
        tweet_entry("tweet-1000000000000000003", t_carol),
        tweet_entry("tweet-1000000000000000004", t_nina),
        tweet_entry("tweet-1000000000000000005", t_erin),
        tweet_entry("tweet-1000000000000000006", t_frank),
        tweet_entry("tweet-1000000000000000007", t_grace),
        tweet_entry("tweet-1000000000000000008", t_heidi),
        tweet_entry("tweet-1000000000000000009", t_judy),
        tweet_entry("tweet-1000000000000000010", t_mallory),
        tweet_entry("promoted-tweet-1000000000000000088", t_sponsor),
        cursor_entry("cursor-bottom-1000000000000000099", "Bottom", "BOTTOMCURSORVALUE"),
    ]
    return {"data": {"home": {"home_timeline_urt": {
        "instructions": [{"type": "TimelineAddEntries", "entries": entries}]}}}}


def main():
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "x_home_timeline.json")
    with open(out_path, "w") as fh:
        json.dump(build(), fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    print(f"Wrote {out_path}")


if __name__ == "__main__":
    main()
