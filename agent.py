#!/usr/bin/env python3
"""
Dhairyam.tech Daily Agent (v4, 02-Dec-2026) — runs once a day on GitHub Actions (11:00 IST trigger).

ONLY 2 scripts a day, both Tenglish (Telugu in English letters) for the Dhairyam.tech page:

  SCRIPT 1 — CREATORS' TOPIC (~1 min 30 s)
     1. Checks the YouTube channels of the top tech / AI creators (TechLinked, Vaibhav Sisinty, Varun Mayya,
        AI Explained, Fireship, MKBHD, ... + Sheet tab "YT Creators") and searches YouTube every day for more
        big AI/tech creators. Only videos from the last 3 days.
     2. Keeps videos doing VERY well for that channel (views vs the channel's own normal, adjusted for age).
     3. Groups them by topic: the topic most creators are talking about wins.
     4. Gemini watches the best videos (transcript + main points). A video that is ENTIRELY a paid promotion
        is skipped (a short sponsor segment is fine, it is just ignored).
     5. Gemini checks big tech news sites / official blogs (Google Search) that the topic is real and booming.
     6. Writes the reel from the creators' main points + the confirmed facts, for a Telugu audience.

  SCRIPT 2 — BOOMING NEWS (as usual, ~60-70 s)
     1. Reads 30+ big tech / AI news sites and official blogs (RSS), last 24 h (48 h if nothing).
     2. Finds the story posted by the most DIFFERENT sites (5-6+, 10+ = huge).
     3. Opens those articles, keeps the points that are COMMON across them, turns them into keywords,
        and writes the script only from those common points.

Output: Email (both full scripts), Google Doc (today's 2 scripts), Sheet (Creatives = today, History = all days).
"""

import json
import os
import re
import smtplib
import statistics
import time
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape, unescape
from typing import Any

import feedparser
import requests
from google import genai
from google.genai import types
from google.oauth2 import service_account
from googleapiclient.discovery import build

# =============================================================================
# SECRETS (GitHub Actions secrets)
# =============================================================================
YOUTUBE_API_KEY = os.environ["YOUTUBE_API_KEY"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
GOOGLE_SERVICE_ACCOUNT_JSON = os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]
GMAIL_ADDRESS = os.environ["GMAIL_ADDRESS"]
GMAIL_APP_PASSWORD = os.environ["GMAIL_APP_PASSWORD"]
RECIPIENT_EMAIL = os.getenv("RECIPIENT_EMAIL") or GMAIL_ADDRESS

GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID") or "1GEwWnaDXbYmGelRp8X4Q-XsLo6uT6WQyc-_DOnC__Iw"
GOOGLE_SHEET_TAB = os.getenv("GOOGLE_SHEET_TAB") or "Creatives"
GOOGLE_HISTORY_TAB = os.getenv("GOOGLE_HISTORY_TAB") or "History"
GOOGLE_YT_CREATORS_TAB = os.getenv("GOOGLE_YT_CREATORS_TAB") or "YT Creators"
GOOGLE_DOC_ID = os.getenv("GOOGLE_DOC_ID") or "1siaaj87QPg1_M_h8F3tftZYDFthMvtCJjQiQwDhUgPs"
SHEET_URL = f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEET_ID}/edit"
DOC_URL = f"https://docs.google.com/document/d/{GOOGLE_DOC_ID}/edit"
DRY_RUN = os.getenv("DRY_RUN") == "1"   # test: no Sheet/Doc/email writes, prints everything


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name) or default)
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name) or default)
    except ValueError:
        return default


# =============================================================================
# RULES (change any of these as GitHub "Variables" without touching code)
# =============================================================================
YT_LOOKBACK_HOURS = env_int("YT_LOOKBACK_HOURS", 72)        # "posted in the last 2-3 days"
YT_MIN_PERF = env_float("YT_MIN_PERF", 0.9)                 # views vs channel's normal (age-adjusted)
YT_MIN_VIEWS = env_int("YT_MIN_VIEWS", 25_000)
YT_MIN_DURATION_SEC = env_int("YT_MIN_DURATION_SEC", 180)   # no Shorts
YT_DISCOVERY_MIN_SUBS = env_int("YT_DISCOVERY_MIN_SUBS", 200_000)
YT_WATCH_MAX = env_int("YT_WATCH_MAX", 4)                   # max videos Gemini watches per run
SCRIPT1_CHARS = (env_int("SCRIPT1_MIN_CHARS", 1_400), env_int("SCRIPT1_MAX_CHARS", 1_800))   # ~1 min 30 s
SCRIPT2_CHARS = (env_int("SCRIPT2_MIN_CHARS", 800), env_int("SCRIPT2_MAX_CHARS", 1_250))
NEWS_MIN_SITES = env_int("NEWS_MIN_SITES", 5)
NEWS_HUGE_SITES = env_int("NEWS_HUGE_SITES", 10)
ARTICLES_TO_READ = env_int("ARTICLES_TO_READ", 8)

IST = timezone(timedelta(hours=5, minutes=30))
NOW_UTC = datetime.now(timezone.utc)
NOW_IST = NOW_UTC.astimezone(IST)

# Reference creators (user, 02-Dec-2026): TechLinked + Vaibhav Sisinty + Varun Mayya, and the top AI / tech
# creators in the US, UK and India. Add more without code: Sheet tab "YT Creators", column A = channel URL,
# @handle or channel id.
YT_CREATORS = {
    "UCeeFfhMcJa1kjtfZAGskOCA": "TechLinked",
    "UClXAalunTPaX1YV185DWUeg": "Vaibhav Sisinty",
    "UCsQoiOrh7jzKmE8NBofhTnQ": "Varun Mayya",
    "UCNJ1Ymd5yFuUPtn21xtRbbw": "AI Explained",
    "UCqcbQf6yw5KzRoDDcZ_wBSw": "Wes Roth",
    "UCbY9xX3_jW5c2fjlZVBI4cg": "TheAIGRID",
    "UCawZsQWqfGSbCI5yjkdVkTA": "Matthew Berman",
    "UChpleBmo18P08aKCIgti38g": "Matt Wolfe",
    "UCsBjURrPoezykLs9EqgamOA": "Fireship",
    "UCbfYPyITQ-7l4upoX8nvctg": "Two Minute Papers",
    "UCBJycsmduvYEL83R_U4JriQ": "Marques Brownlee",
    "UCMiJRAwDNSNzuYeN2uWa0pA": "Mrwhosetheboss",
    "UC415bOPUcGSamy543abLmRA": "Cleo Abram",
    "UC4QZ_LsYcvcq7qOsOhpAX4A": "ColdFusion",
    "UCbRP3c757lWg9M-U7TyEkXA": "Theo - t3.gg",
    "UCY6N8zZhs2V7gNTUxPuKWoQ": "Ishan Sharma",
}
# Daily YouTube search for more big AI / tech creators (last 3 days, most viewed).
YT_DISCOVERY_QUERIES = ["AI news", "tech news this week", "new AI model", "AI tools update"]
YT_DISCOVERY_MAX = env_int("YT_DISCOVERY_MAX", 15)
NEWS_NETWORKS = re.compile(
    r"(?i)(cnn|bbc|fox|nbc|abc|cbs|msnbc|reuters|bloomberg|cnbc|al jazeera|sky news|wion|ndtv|india today|"
    r"aaj tak|times of india|republic|zee|abp|tv9|ntv|sakshi|etv|news18|hindustan times|firstpost|dw news|"
    r"france 24|wsj|podcast|news channel|news|tv|clips|jornalismo|business|network|stock|market|politic)")

# 30+ big tech / AI news sites and official blogs (all tested 02-Dec-2026).
NEWS_FEEDS = [
    ("TechCrunch", "https://techcrunch.com/feed/"),
    ("The Verge", "https://www.theverge.com/rss/index.xml"),
    ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index"),
    ("Wired", "https://www.wired.com/feed/rss"),
    ("MIT Technology Review", "https://www.technologyreview.com/feed/"),
    ("Engadget", "https://www.engadget.com/rss.xml"),
    ("ZDNet", "https://www.zdnet.com/news/rss.xml"),
    ("CNET", "https://www.cnet.com/rss/news/"),
    ("9to5Google", "https://9to5google.com/feed/"),
    ("9to5Mac", "https://9to5mac.com/feed/"),
    ("The Register", "https://www.theregister.com/headlines.atom"),
    ("Gizmodo", "https://gizmodo.com/feed"),
    ("Tom's Hardware", "https://www.tomshardware.com/feeds/all"),
    ("Android Authority", "https://www.androidauthority.com/feed/"),
    ("TechRadar", "https://www.techradar.com/rss"),
    ("The Next Web", "https://thenextweb.com/feed"),
    ("Mashable", "https://mashable.com/feeds/rss/tech"),
    ("Business Insider", "https://feeds.businessinsider.com/custom/all"),
    ("CNBC Tech", "https://www.cnbc.com/id/19854910/device/rss/rss.html"),
    ("BBC Technology", "https://feeds.bbci.co.uk/news/technology/rss.xml"),
    ("The Guardian Tech", "https://www.theguardian.com/technology/rss"),
    ("NYT Technology", "https://rss.nytimes.com/services/xml/rss/nyt/Technology.xml"),
    ("SiliconANGLE", "https://siliconangle.com/feed/"),
    ("The Decoder", "https://the-decoder.com/feed/"),
    ("MarkTechPost", "https://www.marktechpost.com/feed/"),
    ("Gadgets360", "https://feeds.feedburner.com/gadgets360-latest"),
    ("Livemint Tech", "https://www.livemint.com/rss/technology"),
    ("ET Tech", "https://economictimes.indiatimes.com/tech/rssfeeds/13357270.cms"),
    ("Indian Express Tech", "https://indianexpress.com/section/technology/feed/"),
    ("Analytics India Magazine", "https://analyticsindiamag.com/feed/"),
    ("Hindustan Times Tech", "https://www.hindustantimes.com/feeds/rss/technology/rssfeed.xml"),
    ("OpenAI News", "https://openai.com/news/rss.xml"),
    ("Google Blog", "https://blog.google/rss/"),
    ("Nvidia Blog", "https://blogs.nvidia.com/feed/"),
    ("Microsoft Blog", "https://blogs.microsoft.com/feed/"),
    ("Hugging Face Blog", "https://huggingface.co/blog/feed.xml"),
]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"


def log(msg: str) -> None:
    print(f"[{datetime.now(IST).strftime('%H:%M:%S')}] {msg}", flush=True)


# =============================================================================
# GEMINI (auto-picks a model that exists today, so a renamed model never breaks the run)
# =============================================================================
gemini_client = genai.Client(api_key=GEMINI_API_KEY)


def discover_gemini_models() -> list[str]:
    preferred = [m.strip() for m in (os.getenv("GEMINI_MODELS") or "").split(",") if m.strip()]
    found: list[str] = []
    try:
        for m in gemini_client.models.list():
            name = (m.name or "").replace("models/", "")
            actions = getattr(m, "supported_actions", None) or []
            if actions and "generateContent" not in actions:
                continue
            low = name.lower()
            if any(bad in low for bad in ("image", "tts", "live", "embed", "audio", "vision", "robotics", "nano")):
                continue
            if "gemini" in low and ("flash" in low or "pro" in low):
                found.append(name)
    except Exception as exc:
        log(f"[GEMINI WARN] could not list models: {exc}")

    def rank(n: str) -> tuple:
        nums = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)", n)[:1]] or [0.0]
        return (nums[0], "flash" in n and "lite" not in n, "preview" not in n and "exp" not in n)

    found.sort(key=rank, reverse=True)
    fallback = ["gemini-flash-latest", "gemini-2.5-flash", "gemini-2.5-pro"]
    models = list(dict.fromkeys(preferred + found[:6] + fallback))
    log(f"[GEMINI] model order: {models}")
    return models


GEMINI_MODELS = discover_gemini_models()
DEAD_MODELS: set[str] = set()   # models that hit 404 / daily quota in this run
# lite models research badly: used only as the LAST fallback when the good ones are out of quota
GOOD_MODELS = [m for m in GEMINI_MODELS if "lite" not in m] + [m for m in GEMINI_MODELS if "lite" in m]


def call_gemini(prompt: Any, want_json: bool = True, search: bool = False, models: list[str] | None = None,
                extra_config: dict[str, Any] | None = None) -> Any:
    """Call Gemini with model fallback. search=True lets Gemini use Google Search (research)."""
    last_err: Exception | None = None
    for model_name in models or GEMINI_MODELS:
        if model_name in DEAD_MODELS:
            continue                                        # out of quota / gone earlier this run: skip at once
        for attempt in range(2):
            try:
                config: dict[str, Any] = dict(extra_config or {})
                if search:
                    config["tools"] = [{"google_search": {}}]
                elif want_json:
                    config["response_mime_type"] = "application/json"
                resp = gemini_client.models.generate_content(model=model_name, contents=prompt, config=config)
                text = (resp.text or "").strip()
                if not want_json:
                    return text
                return json_from_text(text) if search else json.loads(re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip())
            except Exception as exc:
                last_err = exc
                log(f"[GEMINI WARN] {model_name} try {attempt + 1}: {str(exc)[:160]}")
                msg = str(exc)
                if "404" in msg or "NOT_FOUND" in msg:
                    DEAD_MODELS.add(model_name)
                    break                                   # model gone: next model
                if "429" in msg and attempt == 1:
                    DEAD_MODELS.add(model_name)             # 429 twice = daily quota used up: never retry it this run
                    log(f"[GEMINI] {model_name} out of quota, skipped for the rest of this run")
                    break
                time.sleep(25 if ("429" in msg or "503" in msg) else 4)   # busy / per-minute limit: wait
    raise RuntimeError(f"All Gemini models failed: {last_err}")


def json_from_text(text: str) -> dict[str, Any]:
    """Pull the first JSON object out of a Google-Search-grounded reply (JSON mode is not allowed with search)."""
    text = re.sub(r"```(?:json)?", "", text or "")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except ValueError:
        return {}


# =============================================================================
# HELPERS
# =============================================================================
def parse_iso8601_duration(duration_str: str) -> int:
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", duration_str or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def hours_since(dt: datetime | None) -> float:
    if not dt:
        return 24.0
    return max((NOW_UTC - dt).total_seconds() / 3600, 0.25)


def parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def entry_time(entry: Any) -> datetime | None:
    pp = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime(*pp[:6], tzinfo=timezone.utc) if pp else None


def yt_get(endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
    params = {**params, "key": YOUTUBE_API_KEY}
    r = requests.get(f"https://www.googleapis.com/youtube/v3/{endpoint}", params=params, timeout=20)
    data = r.json()
    if "error" in data:
        raise RuntimeError(data["error"].get("message", "YouTube API error"))
    return data


def safe(fn, *args, default=None):
    try:
        return fn(*args)
    except Exception as exc:
        log(f"[ERROR] {fn.__name__}: {exc}")
        return default


# =============================================================================
# SCRIPT 1: TOP CREATORS' TOPIC
# =============================================================================
def resolve_channel(ref: str) -> str:
    """Channel URL / @handle / id -> channel id (Sheet tab 'YT Creators')."""
    ref = ref.strip()
    m = re.search(r"(UC[\w-]{22})", ref)
    if m:
        return m.group(1)
    handle = re.sub(r"^.*youtube\.com/|/.*$", "", ref).lstrip("@")
    if not handle:
        return ""
    try:
        data = yt_get("channels", {"part": "id", "forHandle": "@" + handle})
        return (data.get("items") or [{}])[0].get("id", "")
    except Exception as exc:
        log(f"[YT WARN] cannot resolve {ref}: {exc}")
        return ""


def creator_channels(creds) -> dict[str, str]:
    chans = dict(YT_CREATORS)
    try:
        sheets = build("sheets", "v4", credentials=creds).spreadsheets()
        vals = sheets.values().get(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_YT_CREATORS_TAB}'!A1:A100").execute()
        for row in vals.get("values", []):
            if row and row[0].strip() and "channel" not in row[0].lower()[:8]:
                cid = resolve_channel(row[0])
                if cid:
                    chans.setdefault(cid, row[0].strip())
    except Exception as exc:
        log(f"[YT] no '{GOOGLE_YT_CREATORS_TAB}' tab ({str(exc)[:60]}); using the built-in creators")
    return chans


def discover_channels() -> dict[str, str]:
    """Search YouTube every day for big AI / tech creators who posted in the last 3 days."""
    after = (NOW_UTC - timedelta(hours=YT_LOOKBACK_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    found: dict[str, str] = {}
    for q in YT_DISCOVERY_QUERIES:
        try:
            data = yt_get("search", {"part": "snippet", "type": "video", "order": "viewCount", "maxResults": 25,
                                     "publishedAfter": after, "q": q, "relevanceLanguage": "en",
                                     "videoDuration": "medium", "videoCategoryId": "28"})   # Science & Technology
            for it in data.get("items", []):
                if not NEWS_NETWORKS.search(it["snippet"]["channelTitle"]):
                    found.setdefault(it["snippet"]["channelId"], it["snippet"]["channelTitle"])
        except Exception as exc:
            log(f"[YT SEARCH WARN] {q}: {exc}")
            if "quota" in str(exc).lower():
                break
    if not found:
        return {}
    big: dict[str, str] = {}
    ids = list(found)
    for i in range(0, len(ids), 50):
        data = yt_get("channels", {"part": "statistics", "id": ",".join(ids[i:i + 50])})
        for it in data.get("items", []):
            if int(it.get("statistics", {}).get("subscriberCount", 0)) >= YT_DISCOVERY_MIN_SUBS and len(big) < YT_DISCOVERY_MAX:
                big[it["id"]] = found[it["id"]]
    log(f"[YT] daily search found {len(found)} channels, {len(big)} with {YT_DISCOVERY_MIN_SUBS:,}+ subs")
    return big


def channel_feed(cid: str) -> list[dict[str, Any]]:
    """Last 15 uploads of a channel from YouTube's free RSS (views included, no API quota)."""
    p = feedparser.parse(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}", agent=UA)
    out = []
    for e in p.entries:
        vid = e.get("yt_videoid") or ""
        if not vid:
            continue
        stats = e.get("media_statistics") or {}
        out.append({"id": vid, "channel_id": cid, "channel": (e.get("author") or "").strip(),
                    "title": (e.get("title") or "").strip(), "description": (e.get("summary") or "")[:500],
                    "published": entry_time(e), "views": int(stats.get("views") or 0),
                    "url": f"https://www.youtube.com/watch?v={vid}"})
    return out


def video_details(ids: list[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(ids), 50):
        data = yt_get("videos", {"part": "contentDetails,statistics,paidProductPlacementDetails,snippet",
                                 "id": ",".join(ids[i:i + 50])})
        for it in data.get("items", []):
            st = it.get("statistics", {})
            out[it["id"]] = {
                "duration_sec": parse_iso8601_duration(it.get("contentDetails", {}).get("duration", "")),
                "views": int(st.get("viewCount", 0)), "likes": int(st.get("likeCount", 0)),
                "comments": int(st.get("commentCount", 0)),
                "paid_flag": bool((it.get("paidProductPlacementDetails") or {}).get("hasPaidProductPlacement")),
                "is_live": (it.get("snippet", {}).get("liveBroadcastContent") or "none") != "none",
                "description": (it.get("snippet", {}).get("description") or "")[:600],
            }
    return out


def collect_creator_videos(creds) -> tuple[list[dict[str, Any]], int]:
    """All long videos from the last 3 days, each with a performance score vs its own channel."""
    chans = creator_channels(creds)
    for cid, name in (safe(discover_channels, default={}) or {}).items():
        chans.setdefault(cid, name)
    log(f"[YT] checking {len(chans)} creator channels")
    feeds: dict[str, list[dict[str, Any]]] = {}
    for cid in chans:
        try:
            feeds[cid] = channel_feed(cid)
        except Exception as exc:
            log(f"[YT WARN] feed {chans[cid]}: {exc}")
    all_ids = [v["id"] for vids in feeds.values() for v in vids]
    details = video_details(all_ids) if all_ids else {}
    recent: list[dict[str, Any]] = []
    for cid, vids in feeds.items():
        long_vids = []
        for v in vids:
            d = details.get(v["id"])
            if not d or d["is_live"] or d["duration_sec"] < YT_MIN_DURATION_SEC:
                continue
            v.update({k: d[k] for k in ("duration_sec", "likes", "comments", "paid_flag")})
            v["views"] = max(v["views"], d["views"])
            v["description"] = d["description"] or v["description"]
            v["hours_live"] = round(hours_since(v["published"]), 1)
            long_vids.append(v)
        older = [v["views"] for v in long_vids if v["hours_live"] > YT_LOOKBACK_HOURS]
        normal = statistics.median(older) if len(older) >= 3 else (statistics.median([v["views"] for v in long_vids]) if long_vids else 0)
        posted = [v for v in long_vids if v["hours_live"] <= YT_LOOKBACK_HOURS]
        if posted:
            log(f"[YT] {chans[cid]}: {len(posted)} video(s) in last {YT_LOOKBACK_HOURS}h (normal {int(normal):,} views)")
        for v in posted:
            expected = max(normal * min(1.0, (v["hours_live"] / 48) ** 0.7), 1)
            v["channel_normal"] = int(normal)
            v["perf"] = round(v["views"] / expected, 2)
            v["strong"] = v["perf"] >= YT_MIN_PERF and v["views"] >= YT_MIN_VIEWS
            recent.append(v)
    log(f"[YT] {len(recent)} videos in last {YT_LOOKBACK_HOURS}h, {sum(v['strong'] for v in recent)} doing very well")
    return recent, len(chans)


def pick_creator_topic(videos: list[dict[str, Any]], recent_titles: list[str]) -> list[dict[str, Any]]:
    """Group videos by topic; the topic most creators talk about (with at least one strong video) wins."""
    videos = sorted(videos, key=lambda v: (v["strong"], v["perf"]), reverse=True)[:80]
    payload = [{"id": v["id"], "channel": v["channel"], "title": v["title"], "desc": v["description"][:150],
                "views": v["views"], "perf": v["perf"], "strong": v["strong"], "hours": v["hours_live"]}
               for v in videos]
    prompt = f"""You are the news editor of Dhairyam.tech (Telugu tech page, India).
These are videos posted in the last 3 days by top tech / AI YouTube creators. "perf" = views vs that channel's
normal (1.0 = normal, 2.0 = double). Group videos about the SAME news topic (same product / company / event).
Rules:
- A topic must be real TECH / AI NEWS or a new launch/update people care about, not a generic tutorial,
  not a pure product review, not a personal vlog, not an ad.
- Count distinct creators per topic. More creators + higher perf = more booming.
- Skip topics we already used recently: {recent_titles[:30]}
Return JSON: {{"topics": [{{"topic": "short headline", "video_ids": ["..."], "creators": N,
"why": "1 sentence: why it is booming"}}]}} sorted best first (max 5).
VIDEOS: {json.dumps(payload, ensure_ascii=False)}"""
    data = call_gemini(prompt, models=GOOD_MODELS)
    byid = {v["id"]: v for v in videos}
    topics = []
    for t in data.get("topics", []):
        vids = [byid[i] for i in t.get("video_ids", []) if i in byid]
        if not any(v["strong"] for v in vids):
            continue
        t["videos"] = sorted(vids, key=lambda v: (v["strong"], v["perf"]), reverse=True)
        t["creators"] = len({v["channel_id"] for v in vids})
        t["score"] = t["creators"] * 2 + sum(v["perf"] for v in vids if v["strong"])
        topics.append(t)
    topics.sort(key=lambda t: t["score"], reverse=True)
    for t in topics:
        log(f"[TOPIC] {t['topic']} | {t['creators']} creators | score {t['score']:.1f}")
    return topics


def watch_video(v: dict[str, Any]) -> dict[str, Any]:
    """Gemini watches the YouTube video: transcript points + is the whole video a paid promotion?"""
    prompt = f"""Watch this YouTube video ("{v['title']}" by {v['channel']}). Return JSON only:
{{"entire_video_is_paid_promotion": true/false  (true ONLY if the whole video exists to promote a sponsor's
  product/service; a normal news video with a short sponsor segment = false),
"sponsor_segment": "what the sponsor segment promoted, or empty",
"news_topic": "the main tech news / topic of the video",
"why_they_cover_it": "1-2 sentences: what is happening and why this creator is talking about it",
"main_points": ["8-12 key points they say, in order, with every exact name, number, date, price, %"],
"key_quotes_or_claims": ["claims that should be fact-checked"],
"transcript_summary": "a 150-250 word summary of everything said (skip the sponsor segment)"}}"""
    parts = types.Content(parts=[
        types.Part(file_data=types.FileData(file_uri=v["url"]), video_metadata=types.VideoMetadata(fps=0.2)),
        types.Part(text=prompt)])
    return call_gemini(parts, models=GOOD_MODELS,
                       extra_config={"media_resolution": types.MediaResolution.MEDIA_RESOLUTION_LOW})


def verify_on_blogs(topic: str, points: list[str]) -> tuple[dict[str, Any], list[str]]:
    """Google Search: do big tech news sites / official blogs confirm the topic and these points?"""
    prompt = f"""Use Google Search. Today is {NOW_IST:%d %B %Y}.
TOPIC: {topic}
POINTS SAID BY YOUTUBE CREATORS: {json.dumps(points[:14], ensure_ascii=False)}
Check big tech news sites and official company blogs (TechCrunch, The Verge, Ars Technica, Wired, Engadget,
CNBC, Reuters, Bloomberg, official blogs like openai.com, blog.google, anthropic.com, nvidia.com ...).
Reply with ONLY a JSON object:
{{"confirmed": true/false, "sites_covering": ["site names that wrote about it"],
"booming": "1 sentence: how big the story is on those sites",
"confirmed_points": ["points confirmed by the sites, with exact numbers/names/dates"],
"wrong_or_unconfirmed": ["points that are wrong or only claims"],
"extra_facts": ["2-4 important facts the creators did not say"],
"india_angle": "why it matters for Indians (money in rupees, apps, jobs) or empty"}}"""
    for model_name in GOOD_MODELS:
        if model_name in DEAD_MODELS:
            continue
        try:
            resp = gemini_client.models.generate_content(model=model_name, contents=prompt,
                                                         config={"tools": [{"google_search": {}}]})
            data = json_from_text(resp.text or "")
            sources: list[str] = []
            try:
                for ch in (resp.candidates[0].grounding_metadata.grounding_chunks or []):
                    if ch.web and ch.web.uri:
                        sources.append(f"{ch.web.title or ''} {ch.web.uri}".strip())
            except Exception:
                pass
            if data:
                log(f"[VERIFY] confirmed={data.get('confirmed')} sites={len(data.get('sites_covering', []))} "
                    f"sources={len(sources)} ({model_name})")
                return data, list(dict.fromkeys(sources))[:6]
        except Exception as exc:
            log(f"[VERIFY WARN] {model_name}: {str(exc)[:160]}")
            time.sleep(3)
    return {}, []


def run_script1_research(creds, recent_titles: list[str]) -> tuple[dict[str, Any] | None, str]:
    videos, n_chans = collect_creator_videos(creds)
    if not videos:
        return None, f"No creator posted a long video in the last {YT_LOOKBACK_HOURS} h ({n_chans} channels checked)"
    topics = pick_creator_topic(videos, recent_titles)
    if not topics:
        return None, "No booming tech topic with a strong video in the last 3 days"
    watched = 0
    for t in topics[:3]:
        good: list[dict[str, Any]] = []
        for v in t["videos"]:
            if watched >= YT_WATCH_MAX or len(good) >= 2:
                break
            watched += 1
            try:
                w = watch_video(v)
            except Exception as exc:
                log(f"[WATCH WARN] {v['title'][:50]}: {exc}")
                continue
            if w.get("entire_video_is_paid_promotion"):
                log(f"[WATCH] SKIP paid promotion: {v['channel']} - {v['title'][:60]}")
                v["skipped"] = "entire video is a paid promotion"
                continue
            v["watch"] = w
            good.append(v)
            log(f"[WATCH] {v['channel']}: {len(w.get('main_points', []))} points (sponsor: {w.get('sponsor_segment') or 'none'})")
        if not good:
            continue
        points = [p for v in good for p in v["watch"].get("main_points", [])]
        check, sources = verify_on_blogs(t["topic"], points)
        if check and not check.get("confirmed") and t is not topics[-1] and watched < YT_WATCH_MAX:
            log(f"[VERIFY] not confirmed by news sites, trying the next topic: {t['topic']}")
            continue
        t.update({"used_videos": good, "check": check, "sources": sources})
        rule = (f"{t['creators']} creator(s) on this topic in last {YT_LOOKBACK_HOURS} h; best video "
                f"{good[0]['views']:,} views = {good[0]['perf']}x its channel's normal; "
                f"news sites: {', '.join(check.get('sites_covering', [])[:6]) or 'not confirmed'}")
        return t, rule
    return None, "Top topics were paid promotions or could not be watched"


# =============================================================================
# SCRIPT 2: STORY ON THE MOST TECH SITES -> COMMON POINTS -> SCRIPT
# =============================================================================
def collect_site_news(hours: int) -> list[dict[str, Any]]:
    cutoff = NOW_UTC - timedelta(hours=hours)
    items: list[dict[str, Any]] = []
    live = 0
    for site, url in NEWS_FEEDS:
        try:
            p = feedparser.parse(url, agent=UA)
            n = 0
            for e in p.entries[:60]:
                pub = entry_time(e)
                if not pub or pub < cutoff:
                    continue
                title, link = (e.get("title") or "").strip(), (e.get("link") or "").strip()
                if title and link:
                    items.append({"id": f"a{len(items)}", "site": site, "title": title, "url": link,
                                  "summary": re.sub(r"<[^>]+>", " ", e.get("summary") or "")[:160].strip()})
                    n += 1
            live += n > 0
        except Exception as exc:
            log(f"[RSS WARN] {site}: {exc}")
    log(f"[NEWS] {hours}h: {len(items)} articles from {live}/{len(NEWS_FEEDS)} sites")
    return items


def cluster_stories(items: list[dict[str, Any]], avoid: list[str]) -> list[dict[str, Any]]:
    payload = [{"id": i["id"], "site": i["site"], "title": i["title"], "s": i["summary"][:100]} for i in items]
    prompt = f"""You are the news editor of Dhairyam.tech (Telugu tech/AI page, India).
Below are today's articles from {len(NEWS_FEEDS)} big tech news sites and official blogs.
Group the articles that are about the SAME story (same event / launch / company news). Count DISTINCT sites
per story. Skip deals/sales, reviews, how-tos, listicles, podcasts, stock noise.
Do NOT pick these topics (already used): {json.dumps(avoid[:30], ensure_ascii=False)}
Return JSON: {{"stories": [{{"story": "short headline", "article_ids": ["..."], "sites": N}}]}}
sorted by number of distinct sites, best first, max 5.
ARTICLES: {json.dumps(payload, ensure_ascii=False)}"""
    data = call_gemini(prompt, models=GOOD_MODELS)
    byid = {i["id"]: i for i in items}
    out = []
    for s in data.get("stories", []):
        arts = [byid[a] for a in s.get("article_ids", []) if a in byid]
        s["articles"] = arts
        s["sites"] = len({a["site"] for a in arts})
        if arts:
            out.append(s)
    out.sort(key=lambda s: s["sites"], reverse=True)
    for s in out:
        log(f"[STORY] {s['story']} | {s['sites']} sites")
    return out


def article_text(url: str) -> str:
    """Download an article and keep its paragraph text (good enough for news pages)."""
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": UA}, allow_redirects=True)
        if r.status_code != 200:
            return ""
        html = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header|aside)[^>]*>.*?</\1>", " ", r.text)
        paras = [unescape(re.sub(r"<[^>]+>", "", p)).strip() for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", html)]
        text = "\n".join(p for p in paras if len(p) > 60)
        return text[:6000]
    except Exception:
        return ""


def common_points(story: dict[str, Any]) -> dict[str, Any]:
    """Read every article, keep only the points that are COMMON across them, turn them into keywords."""
    one_per_site: dict[str, dict[str, Any]] = {}
    for a in story["articles"]:
        one_per_site.setdefault(a["site"], a)
    texts = []
    for a in list(one_per_site.values())[:ARTICLES_TO_READ]:
        t = article_text(a["url"])
        a["read"] = bool(t)
        texts.append({"site": a["site"], "title": a["title"], "text": t or a["summary"]})
    log(f"[NEWS] read {sum(1 for x in texts if len(x['text']) > 300)}/{len(texts)} full articles")
    prompt = f"""These are {len(texts)} articles from different tech sites about the same story: "{story['story']}".
1. For each article list its main points.
2. Keep the COMMON points: facts stated in 2 or more articles (exact names, numbers, dates, prices, %).
3. Turn the common points into 6-10 keywords / key phrases.
Return JSON: {{"headline": "...", "common_points": [{{"point": "...", "sites": ["..."]}}],
"keywords": ["..."], "only_one_site": ["important points only one site said"], "india_angle": "or empty"}}
ARTICLES: {json.dumps(texts, ensure_ascii=False)}"""
    return call_gemini(prompt, models=GOOD_MODELS)


def run_script2_research(avoid: list[str]) -> tuple[dict[str, Any] | None, str]:
    best: dict[str, Any] | None = None
    for hours in (24, 48):
        items = collect_site_news(hours)
        if not items:
            continue
        stories = cluster_stories(items, avoid)
        if stories and (not best or stories[0]["sites"] > best["sites"]):
            best = stories[0]
            best["hours"] = hours
        if best and best["sites"] >= NEWS_MIN_SITES:
            break
    if not best:
        return None, "No story found on the news sites"
    best["common"] = common_points(best)
    size = "HUGE" if best["sites"] >= NEWS_HUGE_SITES else ("booming" if best["sites"] >= NEWS_MIN_SITES else
                                                            f"below {NEWS_MIN_SITES} sites, best available")
    rule = (f"{best['sites']} different sites in last {best['hours']} h ({size}): "
            f"{', '.join(sorted({a['site'] for a in best['articles']}))}")
    return best, rule


# =============================================================================
# SCRIPT WRITING (Tenglish, Dhairyam.tech)
# =============================================================================
TECH_STYLE = """DHAIRYAM.TECH TECH-REEL STYLE, in Tenglish (Telugu written in English letters, tech words in English),
so a normal Telugu viewer understands every line.
- Newsroom tone, not drama: calm, confident, fast. Let the facts be the shock. No filler, no greeting.
- Line 1 = the headline itself in 3-6 words, like breaking news ("Jensen Huang resign chesaru!").
- Line 2 = one open loop ("Chivarlo inko pedda shock undi, miss avvakandi.").
- ONE fact per short line (1-2 seconds each), so every line can carry a new visual. Exact numbers, dates, %.
- Name the NEWS SITE / official blog in the line when a fact comes from it ("The Verge report prakaram,",
  "Google official blog lo cheppindi.") because its screenshot goes on screen.
  NEVER name a YouTuber / creator / channel / Instagram page, never "ee video lo".
- Chronology with a turn: what happened -> how it works / how it started -> the twist ("Ikkada asalu shock enti
  ante...") -> the bigger picture (market, competition, jobs).
- One everyday analogy ("Simple ga cheppali ante, ..."), one honesty line if anything is only a claim
  ("Kani jagrtha ga vinandi. Ivi claims matrame."), one tight India line ("Mana India ki enduku important ante?")
  with money in rupees.
- End: one debate question + "Comment lo cheppandi." + "Daily tech news kosam Dhairyam.tech ni follow avvandi."
- Never copy any creator's or article's sentences: say it in our own words."""

TECH_EXAMPLE = """Nvidia scandal lo China spy twist!
Chivarlo Nvidia ki inko pedda shock undi, miss avvakandi.
New York Times report prakaram,
Jensen Huang scandal lo unna Alice Huang,
2025 spring nundi ee autumn varaku,
China Ministry of State Security officer tho touch lo unnaru.
Ikkada asalu shock enti ante...
Ade time lo aame company Megaspeed, bhaari ga Nvidia AI chips konindi.
Vaatilo konni China ki chera vachani US officials anumanam.
Simple ga cheppali ante, bank locker key unna vyakthi, dongala gang tho phone lo touch lo unnatlu.
Kani jagrtha ga vinandi. Ivi intelligence reports lo claims matrame. Court lo inka prove avvaledu.
Ippudu chivari shock:
Nvidia kotha CEO kosam, Arm CEO Rene Haas ni approach chesaru.
Aayana No cheppesaru. 2033 varaku Arm lone untanani contract sign chesaru.
Bloomberg report idi.
Mana India ki enduku important ante?
Mana AI startups, data centres anni Nvidia GPUs meede nadustunnayi.
Top lo leader lekapothe, chip prices, supply rendu shake avvachu.
Ippudu question: Nvidia ni evaru lead cheyyali?
Comment lo cheppandi.
Daily tech news kosam Dhairyam.tech ni follow avvandi."""

CREATOR_NAMES = re.compile(r"(?i)(ee video lo|ee reel lo|youtuber|youtube channel|instagram page|"
                           + "|".join(re.escape(n.split(" - ")[0]) for n in YT_CREATORS.values()) + ")")


def parse_script_reply(text: str) -> dict[str, Any]:
    def section(name: str) -> str:
        m = re.search(rf"===\s*{name}\s*===\s*(.*?)(?====\s*[A-Z ]+\s*===|\Z)", text, re.S)
        return m.group(1).strip() if m else ""
    title = section("TITLE")
    kws = [k.strip(" -*•\t") for k in section("KEYWORDS").replace(",", "\n").splitlines() if k.strip(" -*•\t")]
    return {"title": title.splitlines()[0] if title else "", "script": section("SCRIPT"), "keywords": kws}


def script_problems(script: str, lo: int, hi: int) -> list[str]:
    probs = []
    if len(script) < lo:
        probs.append(f"too short ({len(script)} chars, need {lo}-{hi})")
    if len(script) > hi:
        probs.append(f"too long ({len(script)} chars, max {hi})")
    if len(re.findall(r"\d", script)) < 3:
        probs.append("not enough exact numbers/facts")
    if script.count("\n") < 12:
        probs.append("not enough line breaks (one fact per line)")
    if CREATOR_NAMES.search(script):
        probs.append("mentions a YouTuber/creator or 'ee video lo' (not allowed)")
    return probs


def write_script(kind: str, material: str, chars: tuple[int, int]) -> dict[str, Any]:
    lo, hi = chars
    base = f"""You write {kind} scripts for Dhairyam.tech (Telugu audience, India first).
{TECH_STYLE}
- Length: {lo}-{hi} characters.

EXAMPLE OF A PERFECT SCRIPT (copy this style, NOT its topic):
<<<
{TECH_EXAMPLE}
>>>

MATERIAL (the ONLY facts you may use; every number/name must come from here):
{material}

Reply in EXACTLY this format, nothing else:
=== TITLE ===
<hook title, under 80 chars>
=== SCRIPT ===
<the full Tenglish script with line breaks, starting with the hook line>
=== KEYWORDS ===
<the 6-10 keywords the script is built on, comma separated>"""
    out: dict[str, Any] = {}
    prompt = base
    for attempt in range(3):
        try:
            out = parse_script_reply(call_gemini(prompt, want_json=False, models=GOOD_MODELS))
        except Exception as exc:
            log(f"[SCRIPT WARN] {exc}")
            break
        probs = script_problems(out.get("script", ""), lo, hi)
        if not probs:
            break
        log(f"[SCRIPT] retry {attempt + 1}: {probs}")
        prompt = base + "\n\nYOUR LAST DRAFT HAD PROBLEMS: " + "; ".join(probs) + ". Fix them and reply again in the same format."
    if not out.get("script"):
        out = {"title": "[Gemini failed to write this script today]", "script": "", "keywords": []}
    return out


def script1_material(t: dict[str, Any]) -> str:
    c = t.get("check", {})
    lines = [f"TOPIC: {t['topic']}  (booming: {t.get('why', '')})", "",
             "WHAT THE TOP CREATORS SAID (main points from their videos; use the points, never name them):"]
    for v in t["used_videos"]:
        w = v["watch"]
        lines.append(f"- What is happening: {w.get('why_they_cover_it', '')}")
        lines += [f"  * {p}" for p in w.get("main_points", [])]
        lines.append(f"  Summary: {w.get('transcript_summary', '')}")
    lines += ["", f"CONFIRMED BY NEWS SITES / BLOGS ({', '.join(c.get('sites_covering', [])) or 'not confirmed'}):"]
    lines += [f"  * {p}" for p in c.get("confirmed_points", [])]
    if c.get("wrong_or_unconfirmed"):
        lines += ["WRONG OR ONLY CLAIMS (do not state as fact; use the honesty line if you mention them):"]
        lines += [f"  * {p}" for p in c["wrong_or_unconfirmed"]]
    lines += ["EXTRA FACTS FROM THE SITES:"] + [f"  * {p}" for p in c.get("extra_facts", [])]
    if c.get("india_angle"):
        lines.append(f"INDIA ANGLE: {c['india_angle']}")
    return "\n".join(lines)


def script2_material(s: dict[str, Any]) -> str:
    c = s.get("common", {})
    lines = [f"STORY: {c.get('headline') or s['story']}  (on {s['sites']} different tech sites)",
             "", "COMMON POINTS (said by 2+ sites; the script must be built ONLY from these):"]
    lines += [f"  * {p.get('point', '')}  [{', '.join(p.get('sites', []))}]" for p in c.get("common_points", [])]
    lines += ["", f"KEYWORDS: {', '.join(c.get('keywords', []))}"]
    if c.get("india_angle"):
        lines.append(f"INDIA ANGLE: {c['india_angle']}")
    return "\n".join(lines)


# =============================================================================
# GOOGLE SHEET + DOC + EMAIL
# =============================================================================
def google_creds():
    info = json.loads(GOOGLE_SERVICE_ACCOUNT_JSON)
    return service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/documents"])


SHEET_HEADER = ["Date (IST)", "Type", "Rank", "Title", "Creator / Site", "Views", "Hours live",
                "Perf vs channel", "Paid promo?", "Used for script?", "Rule passed", "Link"]


def sheet_rows(t1, rule1, s1, t2, rule2, s2) -> list[list[Any]]:
    date = NOW_IST.strftime("%d-%b-%Y %I:%M %p")
    rows: list[list[Any]] = []
    if t1:
        rows.append([date, "Script 1 (creators)", "", s1.get("title", "") if s1 else t1["topic"],
                     f"{t1['creators']} creators", "", "", "", "", "SCRIPT 1", rule1, ""])
        for i, v in enumerate(t1["videos"]):
            rows.append([date, "Script 1 source video", i + 1, v["title"], v["channel"], v["views"], v["hours_live"],
                         f"{v['perf']}x", "SKIPPED (paid)" if v.get("skipped") else ("YES" if v["paid_flag"] else ""),
                         "YES" if v.get("watch") else "", t1["topic"], v["url"]])
        for src in t1.get("sources", []):
            rows.append([date, "Script 1 blog check", "", src.rsplit(" ", 1)[0], "", "", "", "", "", "", "",
                         src.rsplit(" ", 1)[-1]])
    else:
        rows.append([date, "Script 1 (creators)", "", "Nothing qualified", "", "", "", "", "", "", rule1, ""])
    if t2:
        rows.append([date, "Script 2 (news sites)", "", s2.get("title", "") if s2 else t2["story"],
                     f"{t2['sites']} sites", "", "", "", "", "SCRIPT 2", rule2, ""])
        for i, a in enumerate(t2["articles"]):
            rows.append([date, "Script 2 article", i + 1, a["title"], a["site"], "", "", "", "",
                         "READ" if a.get("read") else "", t2["story"], a["url"]])
    else:
        rows.append([date, "Script 2 (news sites)", "", "Nothing found", "", "", "", "", "", "", rule2, ""])
    return rows


def recent_script_titles(creds) -> list[str]:
    """Topics used in the last ~2 weeks (History tab), so we never repeat a topic."""
    try:
        sheets = build("sheets", "v4", credentials=creds).spreadsheets()
        vals = sheets.values().get(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_HISTORY_TAB}'!B2:K3000").execute()
        rows = [r for r in vals.get("values", []) if len(r) >= 3 and (r[0].startswith("Script") or r[0].startswith("Tech"))
                and "source" not in r[0] and "article" not in r[0] and "check" not in r[0]]
        return [r[2][:90] for r in rows[-30:] if r[2] and not r[2].startswith("Nothing")]
    except Exception as exc:
        log(f"[HISTORY WARN] {exc}")
        return []


def update_sheet(creds, rows: list[list[Any]]) -> None:
    sheets = build("sheets", "v4", credentials=creds).spreadsheets()
    tabs = {s["properties"]["title"] for s in sheets.get(spreadsheetId=GOOGLE_SHEET_ID).execute()["sheets"]}
    adds = [{"addSheet": {"properties": {"title": t}}} for t in (GOOGLE_SHEET_TAB, GOOGLE_HISTORY_TAB) if t not in tabs]
    if adds:
        sheets.batchUpdate(spreadsheetId=GOOGLE_SHEET_ID, body={"requests": adds}).execute()
    sheets.values().clear(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_SHEET_TAB}'!A1:Z200").execute()
    sheets.values().update(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_SHEET_TAB}'!A1",
                           valueInputOption="USER_ENTERED",
                           body={"values": [[f"Today's picks — {NOW_IST.strftime('%d %b %Y %I:%M %p IST')}"],
                                            SHEET_HEADER] + rows}).execute()
    existing = sheets.values().get(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_HISTORY_TAB}'!A1:A1").execute()
    body = rows if existing.get("values") else [SHEET_HEADER] + rows
    sheets.values().append(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_HISTORY_TAB}'!A1",
                           valueInputOption="USER_ENTERED", insertDataOption="INSERT_ROWS",
                           body={"values": body}).execute()
    log("[SHEET] Creatives + History updated.")


def script_block(n: int, label: str, s: dict[str, Any] | None, rule: str, refs: list[str]) -> str:
    if not s or not s.get("script"):
        return f"SCRIPT {n}: {label}\nNothing qualified today ({rule}).\n\n"
    ref_lines = "\n".join(f"  - {u}" for u in refs[:10])
    return (f"SCRIPT {n}: {label} — {s.get('title', '')}  ({len(s['script'])} chars)\n\n"
            f"{s['script'].strip()}\n\n"
            f"Keywords: {', '.join(s.get('keywords', []))}\n"
            f"Why this topic: {rule}\n"
            f"References (to check, not to read out):\n{ref_lines}\n\n")


def write_doc(creds, block: str) -> None:
    """Wipe the whole Doc, then write only today's 2 scripts (old days stay in the Sheet's History tab)."""
    docs = build("docs", "v1", credentials=creds).documents()
    end = docs.get(documentId=GOOGLE_DOC_ID).execute()["body"]["content"][-1]["endIndex"]
    if end > 2:
        docs.batchUpdate(documentId=GOOGLE_DOC_ID, body={"requests": [
            {"deleteContentRange": {"range": {"startIndex": 1, "endIndex": end - 1}}}]}).execute()
    docs.batchUpdate(documentId=GOOGLE_DOC_ID, body={"requests": [
        {"insertText": {"location": {"index": 1}, "text": block}}]}).execute()
    log("[DOC] today's 2 scripts written")


def send_email(block: str, subject_bits: list[str]) -> None:
    today = NOW_IST.strftime("%d %b %Y")
    body = escape(block).replace("\n", "<br/>")
    html = (f"<div style='font-family:Arial;line-height:1.55;color:#111;max-width:720px'>"
            f"<h2>Dhairyam.tech — 2 scripts for {today}</h2>{body}"
            f"<hr/><p><a href='{DOC_URL}'>Open in Doc</a> · <a href='{SHEET_URL}'>Sources (Sheet)</a></p></div>")
    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Dhairyam.tech scripts {today}: " + " | ".join(b[:60] for b in subject_bits)
    msg["From"], msg["To"] = GMAIL_ADDRESS, RECIPIENT_EMAIL
    msg.attach(MIMEText(block, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
        server.sendmail(GMAIL_ADDRESS, [RECIPIENT_EMAIL], msg.as_string())
    log(f"[EMAIL] Sent to {RECIPIENT_EMAIL}.")


# =============================================================================
# MAIN
# =============================================================================
def main() -> None:
    log(f"[START] {NOW_IST.isoformat()}{' (DRY RUN)' if DRY_RUN else ''}")
    creds = google_creds()
    used = recent_script_titles(creds)

    # SCRIPT 1: what the top creators are all talking about (last 3 days)
    t1, rule1 = safe(run_script1_research, creds, used, default=(None, "Script 1 step failed"))
    s1 = write_script("~1 min 30 s Dhairyam.tech tech news reel", script1_material(t1), SCRIPT1_CHARS) if t1 else None

    # SCRIPT 2: the story on the most tech sites, built only from their common points
    avoid = used + ([t1["topic"]] if t1 else [])
    t2, rule2 = safe(run_script2_research, avoid, default=(None, "Script 2 step failed"))
    s2 = write_script("Dhairyam.tech news reel", script2_material(t2), SCRIPT2_CHARS) if t2 else None

    refs1 = ([v["url"] for v in (t1 or {}).get("used_videos", [])] + (t1 or {}).get("sources", []))
    refs2 = [f"{a['site']}: {a['url']}" for a in (t2 or {}).get("articles", [])]
    block = (f"DATE: {NOW_IST.strftime('%d %b %Y — %I:%M %p IST')}\n"
             f"==================================================\n\n"
             + script_block(1, "WHAT TOP CREATORS ARE TALKING ABOUT", s1, rule1, refs1)
             + "==================================================\n\n"
             + script_block(2, "BOOMING ON THE TECH SITES", s2, rule2, refs2))
    print("\n" + block)
    if DRY_RUN:
        log("[DRY RUN] no Sheet / Doc / email")
        return
    safe(update_sheet, creds, sheet_rows(t1, rule1, s1, t2, rule2, s2))
    safe(write_doc, creds, block)
    safe(send_email, block, [(s1 or {}).get("title") or "no script 1", (s2 or {}).get("title") or "no script 2"])
    log("[DONE]")


if __name__ == "__main__":
    main()
