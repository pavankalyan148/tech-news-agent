#!/usr/bin/env python3
"""
Dhairyam Daily Viral Agent (v3, 01-Dec-2026) — runs once a day on GitHub Actions (~08:15 IST trigger).

3 scripts a day:
  1. INSTAGRAM VIRAL REEL — NO hashtags. Goes through the reels tabs of India talking-head / explainer
     creators reel by reel (newest first). 30K+ likes -> opens the comments -> 5+ comments in the last 2 h
     = still viral -> added to the Sheet. Stops at 3 reels. A reel with 100K+ likes gets its spoken script
     pulled (Gemini transcribes the video). Creators list: defaults + Sheet tab "Creators" (column A).
  2. DHAIRYAM.TECH STORY — a unique tech/innovation story that helps humanity (India first, 70%+ tech).
     If a MAJOR news highlight happened today (Tesla / Nvidia / OpenAI level, 5+ outlets) it replaces the
     story. If no story is found, the latest big AI update is used.
  3. DHAIRYAM.TECH AI BOOM — the AI story with the most outlets + public reaction (24 h -> 48 h).
YouTube top India education videos still go to the Sheet as ideas (no script).
Output: Google Doc (today's 3 scripts), Sheet (Creatives = today, History = every day), Gmail summary.
"""

import json
import os
import re
import smtplib
import time
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

import feedparser
import requests
from google import genai
from google.oauth2 import service_account
from googleapiclient.discovery import build

# =============================================================================
# SECRETS (GitHub Actions secrets)
# =============================================================================
YOUTUBE_API_KEY = os.environ["YOUTUBE_API_KEY"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
APIFY_API_TOKEN = os.environ["APIFY_API_TOKEN"]
GOOGLE_SERVICE_ACCOUNT_JSON = os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]
GMAIL_ADDRESS = os.environ["GMAIL_ADDRESS"]
GMAIL_APP_PASSWORD = os.environ["GMAIL_APP_PASSWORD"]
RECIPIENT_EMAIL = os.getenv("RECIPIENT_EMAIL") or GMAIL_ADDRESS

GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID") or "1GEwWnaDXbYmGelRp8X4Q-XsLo6uT6WQyc-_DOnC__Iw"
GOOGLE_SHEET_TAB = os.getenv("GOOGLE_SHEET_TAB") or "Creatives"
GOOGLE_HISTORY_TAB = os.getenv("GOOGLE_HISTORY_TAB") or "History"
GOOGLE_DOC_ID = os.getenv("GOOGLE_DOC_ID") or "1siaaj87QPg1_M_h8F3tftZYDFthMvtCJjQiQwDhUgPs"
SHEET_URL = f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEET_ID}/edit"
DOC_URL = f"https://docs.google.com/document/d/{GOOGLE_DOC_ID}/edit"


# =============================================================================
# RULES (change any of these as GitHub "Variables" without touching code)
# =============================================================================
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


# INSTAGRAM = Reels-tab method (NO hashtags, user rule 01-Dec-2026):
# open the reels tab, go reel by reel (newest first); a reel with 30K+ likes -> open comments;
# 5+ comments in the last 2 h = still going viral -> add to the Sheet. Stop at 3 reels.
# A reel with 100K+ likes -> pull its spoken script (transcript).
IG_LIKES_MIN = env_int("IG_LIKES_MIN", 30_000)
IG_SCRIPT_LIKES = env_int("IG_SCRIPT_LIKES", 100_000)
IG_RECENT_COMMENTS_MIN = env_int("IG_RECENT_COMMENTS_MIN", 5)
IG_COMMENT_HOURS = env_int("IG_COMMENT_HOURS", 2)
IG_WANTED = env_int("IG_WANTED", 3)
IG_REELS_PER_CREATOR = env_int("IG_REELS_PER_CREATOR", 3)   # newest reels per reels tab
IG_MAX_AGE_HOURS = env_int("IG_MAX_AGE_HOURS", 72)
IG_COMMENTS_PER_CHECK = env_int("IG_COMMENTS_PER_CHECK", 12)
IG_MAX_COMMENT_CHECKS = env_int("IG_MAX_COMMENT_CHECKS", 5)
# Apify ~ $0.0026 per result. ~120/day ~ $9/month.
APIFY_MAX_RESULTS_PER_DAY = env_int("APIFY_MAX_RESULTS_PER_DAY", 120)
_apify_used = 0

YT_MIN_VIEWS = env_int("YT_MIN_VIEWS", 100_000)
YT_MAX_SUBS = env_int("YT_MAX_SUBS", 300_000)          # "small channel"
YT_MIN_OUTLIER = env_float("YT_MIN_OUTLIER", 1.0)      # views / subscribers
YT_MIN_RECENT_COMMENTS = env_int("YT_MIN_RECENT_COMMENTS", 3)  # viewer comments in last 3 h
YT_MIN_DURATION_SEC = env_int("YT_MIN_DURATION_SEC", 240)      # long video = 4 min+

NEWS_MIN_SOURCES = env_int("NEWS_MIN_SOURCES", 3)
MAJOR_MIN_SOURCES = env_int("MAJOR_MIN_SOURCES", 5)
WINDOWS_HOURS = [12, 24, 48]

IST = timezone(timedelta(hours=5, minutes=30))
NOW_UTC = datetime.now(timezone.utc)
NOW_IST = NOW_UTC.astimezone(IST)

# What fits the pages (learned from @dr.dhairyam's top reels: phone/tech facts,
# defence & geopolitics, India real-hero stories, Telugu audience).
NICHE = """
Dhairyam pages (Telugu audience, India first):
- Tech & AI: new AI tools/models, big tech company moves, gadgets, how-tech-works facts
  (e.g. "how your phone knows you touched it"), cybersecurity, space & science breakthroughs.
- Defence & geopolitics: Indian armed forces, weapons tech, India vs world, US/China/Russia moves
  that affect India, global events that change everyday life (flights grounded, sanctions, wars).
- Educational facts & India real-hero stories (a doctor, police officer or common person doing
  something big), money/economy facts that matter to Indians, untold stories behind famous Indian
  events/photos/wars (e.g. "who took this 26/11 photo"), history explained on its anniversary.
NOT a fit: memes, dance, comedy skits, celebrity gossip, movie promotions, product ads,
religious/political party content, pure entertainment, sports highlights.
"""

# INSTAGRAM = talking-head / educational reels going viral in India (user, 01-Dec-2026).
IG_NICHE = """
Talking-head or educational reels going viral in India (a person explaining something on camera, or an
educational explainer). Topics: tech & AI, science and body facts, India real heroes and innovations,
young achievers, money/economy facts, geopolitics & defence, history and untold stories, health wins.
NOT a fit: memes, dance, comedy skits, celebrity gossip, movies, music, product ads, sports highlights,
party politics, religious preaching, pure entertainment or vlogs.
"""

# Default Reels tabs to go through (India talking-head / explainer creators). Add more without code:
# put handles in column A of the Sheet tab "Creators", or the Actions variable IG_EXTRA_HANDLES.
IG_CREATORS = [
    "dr.dhairyam", "thinkschool", "abhiandniyu", "dhruvrathee", "rajshamani", "thevarunmayya",
    "vaibhavsisinty", "ishansharma7390", "ankurwarikoo", "labourlawadvisor", "mohakmangal", "aevytv",
    "techburner", "sharan.hegde", "thebetterindia", "joshtalksofficial", "nitishrajput", "studyiq",
]
GOOGLE_CREATORS_TAB = os.getenv("GOOGLE_CREATORS_TAB") or "Creators"

# DHAIRYAM.TECH content (learned from @dhairyam.tech reels, 01-Dec-2026, reels 3+ only):
# "13-YEAR-OLD did what BILLIONAIRES couldn't? Corn waste = clean water" 1.3M, "Your finger is ELECTRIC?" 981K,
# "America GROUNDED ALL flights" 509K, "Indian doctor did heart surgery from 20,000 km away, 5 Cr robot beat
# 20 Cr foreign robot", "70% websites hacked? PHP2Shell". Hook = big claim + number + India pride.
TECH_STORY_RULES = """DHAIRYAM.TECH STORY RULES (user, 01-Dec-2026):
- Unique human stories about TECH/INNOVATION that help humanity, that Indians connect to.
- Best: an Indian (student, kid, doctor, farmer, startup, scientist, village innovator) built something that helps
  people, e.g. a 13-year-old turning corn waste into a water filter, a Rs5 crore Indian surgical robot beating a
  Rs20 crore foreign one, AI that saves dancing sloth bears / wildlife / farmers / patients. Recognised or not.
- Also great: anyone in the world who built something truly unique that helps humans (medicine, disability,
  climate, safety, rescue), told so Indians feel it.
- At least 70% of stories must be tech/AI/engineering. Not politics, not celebrities, not product launches.
- The story must be real and checkable (news article, official page, research paper, or video of the person)."""

# YOUTUBE = the top education (and tech) videos working in India right now.
YT_NICHE = """
Educational YouTube videos for an Indian audience: explainers, science, history, geopolitics, defence,
economy/money, general knowledge, exam/UPSC-style current affairs, how-things-work, tech explained.
NOT a fit: entertainment, vlogs, music, movie reviews/trailers, gaming streams, comedy, news-channel live
streams, cricket/sports, religious discourse, party-political rants, pure product unboxing.
"""

# Big media / news networks: never treated as a "small channel" outlier.
BIG_MEDIA_BLOCKLIST = re.compile(
    r"\b(cnn|bbc|fox|nbc|abc news|cbs|msnbc|reuters|bloomberg|cnbc|al jazeera|sky news|"
    r"wion|ndtv|india today|aaj tak|times of india|republic|zee|abp|tv9|ntv|sakshi|etv|"
    r"news18|hindustan times|the hindu|firstpost|dw news|france 24|wsj|wall street journal|"
    r"new york times|washington post|guardian|vice|insider|the verge|wired|cnet|mkbhd|"
    r"linus tech tips|unbox therapy|mrwhosetheboss)\b",
    re.I,
)

YT_BASE_QUERIES = [
    "AI news", "new AI tool", "tech news today", "how it works technology",
    "India defence technology", "geopolitics India", "science breakthrough", "tech explained",
]

NEWS_FEEDS = [
    ("Google News Tech (US)", "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en"),
    ("Google News Tech (IN)", "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-IN&gl=IN&ceid=IN:en"),
    ("Google News Science", "https://news.google.com/rss/headlines/section/topic/SCIENCE?hl=en-US&gl=US&ceid=US:en"),
    ("TechCrunch", "https://techcrunch.com/feed/"),
    ("The Verge", "https://www.theverge.com/rss/index.xml"),
    ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index"),
    ("Wired", "https://www.wired.com/feed/rss"),
    ("MIT Tech Review", "https://www.technologyreview.com/feed/"),
]
NEWS_SEARCH_TERMS = ["AI", "OpenAI OR Google OR Nvidia OR Apple OR Microsoft", "Tesla OR SpaceX OR Elon Musk",
                     "India technology", "AI model launch", "cyber attack OR data breach"]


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


def call_gemini(prompt: str, want_json: bool = True, search: bool = False) -> Any:
    """Call Gemini with model fallback. search=True lets Gemini use Google Search (research)."""
    last_err: Exception | None = None
    for model_name in GEMINI_MODELS:
        for attempt in range(2):
            try:
                config: dict[str, Any] = {}
                if search:
                    config["tools"] = [{"google_search": {}}]
                elif want_json:
                    config["response_mime_type"] = "application/json"
                resp = gemini_client.models.generate_content(model=model_name, contents=prompt, config=config)
                text = (resp.text or "").strip()
                if not want_json:
                    return text
                text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
                return json.loads(text)
            except Exception as exc:
                last_err = exc
                log(f"[GEMINI WARN] {model_name} try {attempt + 1}: {str(exc)[:160]}")
                time.sleep(4)
    raise RuntimeError(f"All Gemini models failed: {last_err}")


def niche_filter(items: list[dict[str, Any]], text_key: str, kind: str, niche: str = NICHE) -> dict[str, dict[str, Any]]:
    """Ask Gemini which items fit the niche AND are educational. Returns {id: {fit, reason}}."""
    if not items:
        return {}
    payload = [{"id": it["id"], "text": str(it.get(text_key, ""))[:300]} for it in items]
    prompt = f"""You screen {kind} for these pages:
{niche}
For EACH item decide: is it in the niche AND educational/informative (teaches, explains or reports
something real), not entertainment? Be strict.
Return JSON: {{"results": [{{"id": "...", "fit": true/false, "topic": "3-6 word topic", "reason": "max 12 words"}}]}}
ITEMS: {json.dumps(payload, ensure_ascii=False)}"""
    try:
        data = call_gemini(prompt)
        return {str(r.get("id")): r for r in data.get("results", [])}
    except Exception as exc:
        log(f"[NICHE WARN] Gemini screening failed ({exc}); keeping all {kind}.")
        return {it["id"]: {"fit": True, "topic": "", "reason": "not screened (Gemini down)"} for it in items}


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
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, tz=timezone.utc)
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def yt_get(endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
    params = {**params, "key": YOUTUBE_API_KEY}
    r = requests.get(f"https://www.googleapis.com/youtube/v3/{endpoint}", params=params, timeout=20)
    data = r.json()
    if "error" in data:
        raise RuntimeError(data["error"].get("message", "YouTube API error"))
    return data


# =============================================================================
# 1. MAJOR TECH NEWS (12 h -> 24 h -> 48 h, booming = covered by many outlets)
# =============================================================================
def collect_news(hours: int) -> list[dict[str, Any]]:
    cutoff = NOW_UTC - timedelta(hours=hours)
    feeds = list(NEWS_FEEDS)
    for term in NEWS_SEARCH_TERMS:
        q = requests.utils.quote(f"{term} when:{hours}h")
        feeds.append((f"Google News search: {term}", f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"))

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for feed_name, url in feeds:
        try:
            parsed = feedparser.parse(url)
            for entry in parsed.entries[:25]:
                pp = entry.get("published_parsed") or entry.get("updated_parsed")
                if not pp:
                    continue
                pub = datetime(*pp[:6], tzinfo=timezone.utc)
                if pub < cutoff:
                    continue
                title = (entry.get("title") or "").strip()
                link = (entry.get("link") or "").strip()
                outlet = (entry.get("source") or {}).get("title") or feed_name
                if title and link and title not in seen:
                    seen.add(title)
                    items.append({"id": f"n{len(items)}", "outlet": outlet, "title": title, "url": link,
                                  "hours_ago": round(hours_since(pub), 1)})
        except Exception as exc:
            log(f"[RSS WARN] {feed_name}: {exc}")

    try:
        cutoff_ts = int(cutoff.timestamp())
        r = requests.get("https://hn.algolia.com/api/v1/search", timeout=15, params={
            "tags": "story", "numericFilters": f"created_at_i>{cutoff_ts},points>100", "hitsPerPage": 25})
        for hit in r.json().get("hits", []):
            if hit.get("url") and hit.get("title"):
                items.append({"id": f"n{len(items)}", "outlet": "Hacker News",
                              "title": hit["title"], "url": hit["url"],
                              "hn_points": hit.get("points", 0), "hn_comments": hit.get("num_comments", 0)})
    except Exception as exc:
        log(f"[HN WARN] {exc}")
    return items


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


def find_major_news(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A really big headline today (Tesla / Nvidia / OpenAI level) replaces the innovation story."""
    if not items:
        return None
    prompt = f"""You are the news editor for Dhairyam.tech (Telugu, India-first tech page).
Is there ONE MAJOR highlight in these last-24h headlines: a giant name (Tesla, Nvidia, OpenAI, Apple, Google,
Microsoft, Meta, SpaceX, Elon Musk, Anthropic, ISRO, Samsung...) + a big, rare event (CEO change, record
deal/IPO, huge launch, ban, crash, scandal, breakthrough) that everyone is talking about, covered by 5+ outlets?
Normal launches, deals, reviews, stock moves = NOT major.
Return JSON: {{"major": true/false, "title": "...", "summary": "2 sentences", "outlets": ["distinct outlets"],
"outlet_count": N, "urls": ["2-4 exact URLs from the list"], "why": "1 sentence"}}
HEADLINES: {json.dumps(items[:150], ensure_ascii=False)}"""
    try:
        story = call_gemini(prompt)
    except Exception as exc:
        log(f"[MAJOR WARN] {exc}")
        return None
    count = int(story.get("outlet_count") or len(story.get("outlets", [])))
    if story.get("major") and count >= MAJOR_MIN_SOURCES:
        valid = {it["url"] for it in items}
        story["urls"] = [u for u in story.get("urls", []) if u in valid]
        story["outlet_count"] = count
        log(f"[MAJOR] {story.get('title')} ({count} outlets)")
        return story
    log("[MAJOR] no major highlight today; innovation story stays")
    return None


def find_innovation_story(recent_titles: list[str]) -> dict[str, Any] | None:
    """Unique tech/innovation story that helps humanity (India first). Falls back to the latest AI update."""
    for mode in ("innovation", "ai_update"):
        if mode == "innovation":
            ask = f"""{TECH_STORY_RULES}
Use Google Search (news, YouTube, Instagram, X, blogs, research). Today is {NOW_IST:%d %B %Y}.
Find the ONE best such story that surfaced or got attention in the last 7 days (newer is better).
Prefer an Indian story; a world story is fine if it is truly unique and moving."""
        else:
            ask = f"""Use Google Search. Today is {NOW_IST:%d %B %Y}.
Find the ONE most talked-about NEW AI update of the last 48 hours that normal Indians would care about
(a new AI video/image model, a new AI tool anyone can use, a big model release), with what it can do."""
        prompt = f"""{ask}
Do NOT pick any of these recently used topics: {recent_titles[:40]}
Reply with ONLY a JSON object:
{{"title": "short headline", "summary": "3 sentences: who, what they built/did, why it matters",
"who": "person/team/company", "country": "...", "is_india": true/false, "tech_share": "tech/AI/engineering or other",
"urls": ["2-4 real source URLs (article, official page, video)"], "why_people_connect": "1 sentence"}}"""
        try:
            story = json_from_text(call_gemini(prompt, want_json=False, search=True))
        except Exception as exc:
            log(f"[STORY WARN] {mode}: {exc}")
            story = {}
        if story.get("title"):
            story["mode"] = mode
            log(f"[STORY] {mode}: {story['title']}")
            return story
    return None


def run_tech_story(items: list[dict[str, Any]], recent_titles: list[str]) -> tuple[dict[str, Any] | None, str]:
    major = find_major_news(items)
    if major:
        major["mode"] = "major"
        return major, f"MAJOR NEWS replaces the innovation story ({major['outlet_count']} outlets): {major.get('why', '')}"
    story = find_innovation_story(recent_titles)
    if not story:
        return None, "No innovation story or AI update found"
    if story["mode"] == "innovation":
        return story, f"Innovation story ({'India' if story.get('is_india') else story.get('country', 'world')}): {story.get('why_people_connect', '')}"
    return story, "No innovation story found -> latest AI update"


def run_ai_boom(avoid_title: str) -> tuple[dict[str, Any] | None, str]:
    """Script 3: the AI / innovation story that is BOOMING: most outlets + huge public reaction."""
    last: dict[str, Any] | None = None
    for hours in (24, 48):
        items = collect_news(hours)
        log(f"[AI BOOM] {hours}h window: {len(items)} headlines")
        if not items:
            continue
        prompt = f"""You are the news editor for Dhairyam.tech (Telugu, India-first tech page).
Find the AI (or very big new innovation) story that is BOOMING right now: the most distinct outlets writing
about it, plus massive public reaction (Hacker News points/comments, social buzz). Group headlines about the
SAME story and count distinct outlets. Skip deals, reviews, listicles, small app updates, stock noise.
Do NOT pick this story (already used today): "{avoid_title}".
Return JSON: {{"title": "...", "summary": "2 sentences", "outlets": ["distinct outlet names"], "outlet_count": N,
"urls": ["2-4 exact URLs from the list"], "why_booming": "1 sentence: why people are reacting"}}
HEADLINES (last {hours} h): {json.dumps(items[:150], ensure_ascii=False)}"""
        try:
            story = call_gemini(prompt)
        except Exception as exc:
            log(f"[AI BOOM WARN] {exc}")
            continue
        count = int(story.get("outlet_count") or len(story.get("outlets", [])))
        valid = {it["url"] for it in items}
        story["urls"] = [u for u in story.get("urls", []) if u in valid] or [items[0]["url"]]
        story["outlet_count"] = count
        if count >= NEWS_MIN_SOURCES:
            return story, f"{hours}h window, {count} outlets: {story.get('why_booming', '')}"
        last = story
    if last:
        return last, f"48h best available ({last.get('outlet_count')} outlets, below {NEWS_MIN_SOURCES})"
    return None, "No AI news found"


# =============================================================================
# 2. YOUTUBE: TOP EDUCATION + TECH VIDEOS WORKING IN INDIA (24 h -> 48 h)
# =============================================================================
YT_CATEGORIES = {"27": "Education", "28": "Science & Technology"}
YT_INDIA_QUERIES = ["explained", "facts", "history", "geopolitics", "science", "current affairs",
                    "telugu explained", "tech explained"]


def fetch_videos(video_ids: list[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(video_ids), 50):
        data = yt_get("videos", {"part": "snippet,statistics,contentDetails,liveStreamingDetails",
                                 "id": ",".join(video_ids[i:i + 50])})
        for item in data.get("items", []):
            sn, st = item.get("snippet", {}), item.get("statistics", {})
            out[item["id"]] = {
                "id": item["id"],
                "title": sn.get("title", ""),
                "description": (sn.get("description") or "")[:400],
                "channel": sn.get("channelTitle", ""),
                "channel_id": sn.get("channelId", ""),
                "published": parse_dt(sn.get("publishedAt")),
                "views": int(st.get("viewCount", 0)),
                "comments": int(st.get("commentCount", 0)),
                "likes": int(st.get("likeCount", 0)),
                "duration_sec": parse_iso8601_duration(item.get("contentDetails", {}).get("duration", "")),
                "is_live": sn.get("liveBroadcastContent") != "none" or "liveStreamingDetails" in item,
                "url": f"https://www.youtube.com/watch?v={item['id']}",
            }
    return out


CHANNEL_COUNTRY: dict[str, str] = {}


def fetch_subscribers(channel_ids: list[str]) -> dict[str, int]:
    subs: dict[str, int] = {}
    ids = list(dict.fromkeys(c for c in channel_ids if c))
    for i in range(0, len(ids), 50):
        data = yt_get("channels", {"part": "statistics,snippet", "id": ",".join(ids[i:i + 50])})
        for item in data.get("items", []):
            st = item.get("statistics", {})
            subs[item["id"]] = -1 if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0))
            CHANNEL_COUNTRY[item["id"]] = (item.get("snippet", {}).get("country") or "").upper()
    return subs


INDIC_SCRIPT = re.compile(r"[ऀ-෿]")   # Devanagari, Bengali, Telugu, Tamil, Kannada, Malayalam...
PROMO = re.compile(r"(?i)(promo code|black friday|sponsored|discount|% off|use code|giveaway|unboxing|shop now)")


def recent_viewer_comments(video_id: str, creator_id: str, hours: int = 3) -> int:
    try:
        data = yt_get("commentThreads", {"part": "snippet", "videoId": video_id, "order": "time", "maxResults": 100})
    except Exception:
        return 0
    cutoff = NOW_UTC - timedelta(hours=hours)
    n = 0
    for item in data.get("items", []):
        top = item["snippet"]["topLevelComment"]["snippet"]
        if (top.get("authorChannelId") or {}).get("value") == creator_id:
            continue
        if (parse_dt(top.get("publishedAt")) or NOW_UTC) >= cutoff:
            n += 1
    return n


def youtube_candidates(hours: int) -> list[dict[str, Any]]:
    """Most-viewed India videos in Education / Science & Tech posted in the last `hours`."""
    after = (NOW_UTC - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    base = {"part": "id", "type": "video", "order": "viewCount", "maxResults": 50,
            "publishedAfter": after, "regionCode": "IN"}
    calls = [{"videoCategoryId": c} for c in YT_CATEGORIES] + [{"q": q} for q in YT_INDIA_QUERIES]
    ids: list[str] = []
    for extra in calls:
        try:
            data = yt_get("search", {**base, **extra})
            ids += [it["id"]["videoId"] for it in data.get("items", []) if it["id"].get("videoId")]
        except Exception as exc:
            log(f"[YT SEARCH WARN] {extra}: {exc}")
            if "quota" in str(exc).lower():
                break
    ids = list(dict.fromkeys(ids))
    videos = fetch_videos(ids)
    out = []
    for v in videos.values():
        v["hours_live"] = max(round(hours_since(v["published"]), 1), 0.5)
        v["views_per_hour"] = int(v["views"] / v["hours_live"])
        if v["is_live"] or v["duration_sec"] < YT_MIN_DURATION_SEC or v["hours_live"] > hours:
            continue                      # long, finished videos from the window only
        out.append(v)
    subs = fetch_subscribers([v["channel_id"] for v in out])
    for v in out:
        v["subscribers"] = subs.get(v["channel_id"], -1)
        v["outlier"] = round(v["views"] / v["subscribers"], 2) if v["subscribers"] > 0 else 0
    # India only: Indian channel, or title in an Indian script; never ads/promos.
    india = [v for v in out
             if (CHANNEL_COUNTRY.get(v["channel_id"]) == "IN" or INDIC_SCRIPT.search(v["title"]))
             and not PROMO.search(v["title"] + " " + v["description"][:200])]
    log(f"[YT] {hours}h: {len(ids)} found -> {len(out)} long videos -> {len(india)} Indian, no promos")
    out = india
    return out


def run_youtube_waterfall() -> tuple[list[dict[str, Any]], str]:
    for hours in (24, 48):
        cands = sorted(youtube_candidates(hours), key=lambda v: v["views"], reverse=True)[:60]
        screen = niche_filter(cands, "title", "YouTube videos (India)", YT_NICHE)
        fits = []
        for v in cands:
            s = screen.get(v["id"], {})
            if s.get("fit"):
                v["topic"], v["fit_reason"] = s.get("topic", ""), s.get("reason", "")
                fits.append(v)
        strong = [v for v in fits if v["views"] >= YT_MIN_VIEWS]
        if strong:
            strong.sort(key=lambda v: (v["views_per_hour"], v["views"]), reverse=True)
            return strong[:3], f"{hours}h India top education/tech: {YT_MIN_VIEWS:,}+ views, ranked by views/hour"
        if fits and hours == 48:
            fits.sort(key=lambda v: v["views_per_hour"], reverse=True)
            return fits[:3], f"RELAXED 48h: no education video hit {YT_MIN_VIEWS:,} views; fastest shown"
    return [], "No India education video found"


def recheck_youtube(videos: list[dict[str, Any]]) -> None:
    if not videos:
        return
    fresh = fetch_videos([v["id"] for v in videos])
    for v in videos:
        f = fresh.get(v["id"])
        if f:
            v["view_gain"] = f["views"] - v["views"]
            v["comment_gain"] = f["comments"] - v["comments"]
            v["views_after"] = f["views"]


# =============================================================================
# 3. INSTAGRAM: REELS TAB, REEL BY REEL (no hashtags)
# =============================================================================
def apify_run(actor: str, payload: dict[str, Any], max_items: int) -> list[dict[str, Any]]:
    """Run an Apify actor with a hard cap on paid results (daily budget guard)."""
    global _apify_used
    max_items = min(max_items, APIFY_MAX_RESULTS_PER_DAY - _apify_used)
    if max_items <= 0:
        log(f"[APIFY] daily budget of {APIFY_MAX_RESULTS_PER_DAY} results reached; skipping {actor}")
        return []
    try:
        r = requests.post(
            f"https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items",
            params={"token": APIFY_API_TOKEN, "maxItems": max_items, "maxTotalChargeUsd": round(max_items * 0.003, 2)},
            json=payload, timeout=300)
        if r.status_code in (200, 201) and isinstance(r.json(), list):
            items = r.json()[:max_items]
            _apify_used += len(items)
            log(f"[APIFY] {actor}: {len(items)} results (used {_apify_used}/{APIFY_MAX_RESULTS_PER_DAY} today)")
            return items
        log(f"[APIFY WARN] {actor}: HTTP {r.status_code} {r.text[:200]}")
    except Exception as exc:
        log(f"[APIFY WARN] {actor}: {exc}")
    return []


def reel_record(item: dict[str, Any]) -> dict[str, Any] | None:
    code = item.get("shortCode") or ""
    url = item.get("url") or (f"https://www.instagram.com/reel/{code}/" if code else "")
    if not url:
        return None
    if item.get("type") not in (None, "Video") and not item.get("videoUrl") and item.get("productType") != "clips":
        return None
    likes = int(item.get("likesCount") or 0)
    return {
        "id": code or url,
        "url": url,
        "owner": item.get("ownerUsername", ""),
        "caption": (item.get("caption") or "").replace("\n", " ")[:300],
        "likes": max(likes, 0),
        "plays": int(item.get("videoPlayCount") or item.get("videoViewCount") or 0),
        "comments": int(item.get("commentsCount") or 0),
        "published": parse_dt(item.get("timestamp")),
        "video_url": item.get("videoUrl") or "",
    }


def creator_pool(creds) -> list[str]:
    """Reels tabs to go through: defaults + Sheet tab 'Creators' (column A) + IG_EXTRA_HANDLES."""
    handles = list(IG_CREATORS)
    handles += [h.strip() for h in (os.getenv("IG_EXTRA_HANDLES") or "").split(",") if h.strip()]
    try:
        sheets = build("sheets", "v4", credentials=creds).spreadsheets()
        vals = sheets.values().get(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_CREATORS_TAB}'!A1:A200").execute()
        handles += [row[0] for row in vals.get("values", []) if row and row[0].strip()]
    except Exception as exc:
        log(f"[IG] no '{GOOGLE_CREATORS_TAB}' tab read ({str(exc)[:80]}); using default creators")
    clean = [re.sub(r"^.*instagram\.com/|[/@\s]", "", h).lower() for h in handles]
    return [h for h in dict.fromkeys(clean) if h and h != "handle"]


def recent_comment_count(reel_url: str, hours: int) -> tuple[int, int]:
    """Open the comment section: how many comments came in the last `hours`? Returns (recent, checked)."""
    raw = apify_run("apify~instagram-comment-scraper",
                    {"directUrls": [reel_url], "resultsLimit": IG_COMMENTS_PER_CHECK}, IG_COMMENTS_PER_CHECK)
    cutoff = NOW_UTC - timedelta(hours=hours)
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    recent = sum(1 for c in raw if (parse_dt(c.get("timestamp")) or oldest) >= cutoff)
    return recent, len(raw)


def transcribe_reel(video_url: str) -> str:
    """Pull the spoken script of a reel: download the video and let Gemini transcribe it."""
    if not video_url:
        return ""
    path = os.path.join(os.getenv("RUNNER_TEMP") or "/tmp", "reel.mp4")
    try:
        r = requests.get(video_url, timeout=90, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        with open(path, "wb") as f:
            f.write(r.content)
        up = gemini_client.files.upload(file=path)
        for _ in range(30):
            if getattr(up.state, "name", str(up.state)) == "ACTIVE":
                break
            time.sleep(3)
            up = gemini_client.files.get(name=up.name)
        prompt = ("Transcribe every spoken word of this reel exactly, in the language spoken (Telugu/Hindi in "
                  "English letters is fine). Then add one line 'ON-SCREEN TEXT:' with the main text shown. No commentary.")
        for model_name in [m for m in GEMINI_MODELS if "lite" not in m] or GEMINI_MODELS:
            try:
                resp = gemini_client.models.generate_content(model=model_name, contents=[up, prompt])
                text = (resp.text or "").strip()
                if len(text) > 40:
                    log(f"[IG] transcript pulled ({len(text)} chars, {model_name})")
                    return text
            except Exception as exc:
                log(f"[TRANSCRIPT WARN] {model_name}: {str(exc)[:120]}")
    except Exception as exc:
        log(f"[TRANSCRIPT WARN] {exc}")
    return ""


def run_instagram_reels_tab(creds) -> tuple[list[dict[str, Any]], str]:
    """Go through the reels tabs reel by reel (newest first), like scrolling:
    30K+ likes -> open comments -> 5+ comments in the last 2 h -> add. Stop at 3. 100K+ likes -> pull script."""
    handles = creator_pool(creds)
    log(f"[IG] reels tabs to scroll: {len(handles)} creators")
    raw = apify_run("apify~instagram-reel-scraper",
                    {"username": handles, "resultsLimit": IG_REELS_PER_CREATOR},
                    len(handles) * IG_REELS_PER_CREATOR)
    returned = {(it.get("ownerUsername") or "").lower() for it in raw}
    empty = [h for h in handles if h not in returned]
    if empty and raw:
        log(f"[IG] no reels returned for: {empty} (wrong handle, private, or budget cap)")
    reels: dict[str, dict[str, Any]] = {}
    for item in raw:
        rec = reel_record(item)
        if rec and rec["published"] and hours_since(rec["published"]) <= IG_MAX_AGE_HOURS:
            reels[rec["id"]] = rec
    feed = sorted(reels.values(), key=lambda r: r["published"], reverse=True)   # newest first = scroll order
    for r in feed:
        r["hours_live"] = round(hours_since(r["published"]), 1)
        r["likes_per_hour"] = int(r["likes"] / max(r["hours_live"], 0.5))
    big = [r for r in feed if r["likes"] >= IG_LIKES_MIN]
    log(f"[IG] {len(raw)} reels scrolled, {len(feed)} from last {IG_MAX_AGE_HOURS}h, "
        f"{len(big)} with {IG_LIKES_MIN:,}+ likes")

    screen = niche_filter(big, "caption", "Instagram reels", IG_NICHE)
    picked: list[dict[str, Any]] = []
    backup: list[dict[str, Any]] = []
    checks = 0
    for r in big:                                    # one by one, in scroll order
        s = screen.get(r["id"], {})
        if not s.get("fit"):
            log(f"[IG] skip (not talking-head/educational): @{r['owner']} {r['caption'][:50]}")
            continue
        r["topic"], r["fit_reason"] = s.get("topic", ""), s.get("reason", "")
        if checks >= IG_MAX_COMMENT_CHECKS:
            backup.append(r)
            continue
        checks += 1
        r["recent_comments"], r["comments_checked"] = recent_comment_count(r["url"], IG_COMMENT_HOURS)
        log(f"[IG] @{r['owner']} {r['likes']:,} likes, {r['recent_comments']}/{r['comments_checked']} "
            f"comments in last {IG_COMMENT_HOURS}h")
        if r["recent_comments"] >= IG_RECENT_COMMENTS_MIN:
            picked.append(r)
            if len(picked) >= IG_WANTED:
                break
        else:
            backup.append(r)
    rule = (f"Reels tab, {IG_LIKES_MIN:,}+ likes, {IG_RECENT_COMMENTS_MIN}+ comments in last "
            f"{IG_COMMENT_HOURS}h, talking-head/educational")
    if len(picked) < IG_WANTED:                      # fill the 3 rows with the best 30K+ reels left
        backup.sort(key=lambda r: (r.get("recent_comments") or 0, r["likes_per_hour"]), reverse=True)
        extra = backup[:IG_WANTED - len(picked)]
        for r in extra:
            r["note"] = "30K+ likes, comments not fresh"
        if extra:
            rule += f"; {len(picked)} passed fully, {len(extra)} filled from other 30K+ reels"
        picked += extra
    if not picked:
        return [], f"No talking-head/educational reel with {IG_LIKES_MIN:,}+ likes in the reels tabs"
    picked.sort(key=lambda r: ("note" not in r, r["likes"]), reverse=True)
    for r in picked:
        if r["likes"] >= IG_SCRIPT_LIKES:
            r["transcript"] = transcribe_reel(r["video_url"])
    return picked, rule


# =============================================================================
# 4. SCRIPTS: research the topic, then write OUR version (never copy, never "according to X")
# =============================================================================
STYLE = """DHAIRYAM SCRIPT STYLE (Tenglish = Telugu written in English letters, natural spoken Telugu).
Write it exactly like the EXAMPLE below: same flow, same energy, same line breaks.

STRUCTURE:
1. Line 1 = HOOK TITLE: shock question + the biggest number. e.g. "FIFA Hack aindhaa? 12 GB sensitive data leak!"
2. What happened: 2-3 lines with EXACT names, numbers, dates (who did it, what, how much).
3. Twist line starting "Kani ikkada shock ayye vishayam enti ante —" with the most surprising fact.
4. 1 line on the official response / real scale.
5. "Deeni nunchi manam nerchukovalsindi enti?" then a NUMBERED list 1. 2. 3. of points the original
   post did NOT say: a related recent case, how it works, and the India angle (our apps, jobs, money, safety).
6. One practical tip for the viewer + "follow avvandi" + ask for their opinion in comments.
- 900-1,500 characters. Short paragraphs separated by line breaks. Tech words stay in English.

HARD RULES:
- NEVER write "according to <channel/creator/outlet>", "ee video lo", "CNN cheppindi", "prakaram",
  or name the creator/channel/page we got the idea from. State facts directly; we are the source.
- NEVER copy sentences from the original post. Use it only for the TOPIC.
- Use ONLY facts from the research. Every number/name must come from it. No vague filler like
  "entho data" or "chala mandi" when the research has the real number.
- No greeting ("Hello Dhairyam Tech family" etc.) before the hook."""

STYLE_EXAMPLE = """FIFA Hack aindhaa? 12 GB sensitive data leak!
World's biggest football body FIFA paina oka pedda cyberattack jarigindi ani official ga confirm chesaru! Handsome Boy Hacking Club ane hacking group, FIFA nunchi 12 GB internal files steal chesamu ani claim chestondi. Indulo identity documents, financial records, mariyu executive info unnayi.
Kani ikkada shock ayye vishayam enti ante — hackers FIFA systems ni break cheyaledu, FIFA staff laaga natinchi (impersonation) internal files access chesaru!
Idi millions of fans data kaakapoyina, limited personal & business info leak ayyindi ani FIFA cheppindi.
Deeni nunchi manam nerchukovalsindi enti?

1. FIFA lanti global giant ke social engineering attacks nunchi tappinchukovadam kashtam aindi.
2. Recent ga Spain lo LaLiga fans data kuda hack ayyindi — ante sports bodies ippudu hackers main target!
3. India lo kuda manam use chese sports & ticketing apps lo mana data entha safe? Strong cybersecurity audits mariyu awareness chala avasaram.

Mee passwords ni regular ga change cheyandi, unknown emails & links ni nammakandi! Ilanti genuine tech & cyber updates kosam follow avvandi, and mee opinion kinda comments lo cheppandi!"""


TECH_STYLE = """VARUN MAYYA TECH-REEL STYLE, in Tenglish (Telugu written in English letters, tech words in English).
- Newsroom tone, not drama: calm, confident, fast. Let the facts be the shock. No filler, no greeting.
- Line 1 = the headline itself in 3-6 words, like breaking news ("Jensen Huang resign chesaru!").
- Line 2 = one open loop ("Chivarlo inko pedda shock undi, miss avvakandi.").
- ONE fact per short line (1-2 seconds each), so every line can carry a new visual. Exact numbers, dates, %.
- Name the NEWS OUTLET in the line when a fact comes from it ("New York Times report prakaram,",
  "Bloomberg report idi.") because its screenshot goes on screen. NEVER name a creator/YouTuber/Instagram page.
- Chronology with a turn: what happened -> how it started -> the twist ("Ikkada asalu shock enti ante...")
  -> the bigger picture (market, competition, geopolitics).
- One everyday analogy ("Simple ga cheppali ante, ..."), one honesty line if anything is only a claim
  ("Kani jagrtha ga vinandi. Ivi claims matrame."), one tight India line ("Mana India ki enduku important ante?")
  with money in rupees.
- End: one debate question + "Comment lo cheppandi." + "Daily tech news kosam Dhairyam.tech ni follow avvandi."
- 800-1,250 characters. Never copy any creator's wording."""

STORY_EXTRA = """FOR THIS INNOVATION / HUMAN STORY (overrides line 1 and the ending above):
- Line 1 = BIG-CLAIM HOOK with a number and a person, the way @dhairyam.tech's best reels open:
  "13-year-old chesindi billionaires kuda cheyaleni pani!", "Indian doctor 20,000 km dooram nunchi heart surgery!",
  "Rs5 crore Indian robot, Rs20 crore foreign robot ni beat chesindi!".
- Tell it as a human story: who they are -> the problem people faced -> what they built and HOW it works
  (one simple analogy) -> the proof (numbers, tests, awards) -> why it matters for India / humanity.
- End with pride + a question, then "Comment lo cheppandi." + 'Ilanti stories kosam Dhairyam.tech ni follow avvandi'."""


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


def research(topic_hint: str, ref_urls: list[str]) -> tuple[str, list[str]]:
    """Google-Search-grounded research. Returns (facts text, real source links from grounding)."""
    prompt = f"""Use Google Search to research this story (today is {NOW_IST.strftime('%d %b %Y')}).
STORY: {topic_hint}
Known links about it: {', '.join(ref_urls[:3]) or 'none'}

Give hard facts only, as bullet points:
- WHO exactly (company, group, person names), WHAT happened, WHEN, and every NUMBER (GB, users, $, %, dates)
- HOW it happened (the method / the twist most people miss)
- Official response and real scale
- 1-2 similar RECENT cases (with names and dates)
- Why it matters for India / Indian users (apps, jobs, money, safety)
- 3 surprising facts
If something is not confirmed, say "unconfirmed"."""
    last_err: Exception | None = None
    models = [m for m in GEMINI_MODELS if "lite" not in m] or GEMINI_MODELS  # lite models research badly
    for model_name in models:
        try:
            resp = gemini_client.models.generate_content(
                model=model_name, contents=prompt, config={"tools": [{"google_search": {}}]})
            text = (resp.text or "").strip()
            sources: list[str] = []
            try:
                gm = resp.candidates[0].grounding_metadata
                for ch in (gm.grounding_chunks or []):
                    if ch.web and ch.web.uri:
                        sources.append(f"{ch.web.title or ''} {ch.web.uri}".strip())
            except Exception:
                pass
            if len(text) > 400:
                log(f"[RESEARCH] {model_name}: {len(text)} chars, {len(sources)} sources")
                return text, list(dict.fromkeys(sources))[:5]
            log(f"[RESEARCH WARN] {model_name} returned only {len(text)} chars")
        except Exception as exc:
            last_err = exc
            log(f"[RESEARCH WARN] {model_name}: {str(exc)[:160]}")
            time.sleep(3)
    log(f"[RESEARCH FAIL] {last_err}")
    return "", []


def parse_script_reply(text: str) -> dict[str, Any]:
    def section(name: str) -> str:
        m = re.search(rf"===\s*{name}\s*===\s*(.*?)(?====\s*[A-Z ]+\s*===|\Z)", text, re.S)
        return m.group(1).strip() if m else ""
    title = section("TITLE")
    added = [l.strip(" -*•\t") for l in section("ADDED").splitlines() if l.strip(" -*•\t")]
    return {"title": title.splitlines()[0] if title else "", "script": section("SCRIPT"), "new_points_added": added}


def script_problems(script: str, tech: bool = False) -> list[str]:
    probs = []
    lo, hi = (750, 1350) if tech else (800, 99_999)
    if len(script) < lo:
        probs.append(f"too short ({len(script)} chars, need {'800-1,250' if tech else '900-1,500'})")
    if len(script) > hi:
        probs.append(f"too long ({len(script)} chars, max 1,250)")
    if len(re.findall(r"\d", script)) < 3:
        probs.append("not enough exact numbers/facts")
    if script.count("\n") < (10 if tech else 4):
        probs.append("not enough line breaks (one fact per line)")
    banned = (r"(?i)(varun|mayya|ee video lo|ee reel lo|youtuber|instagram page)" if tech
              else r"(?i)\b(according to|prakaram|ee video lo|ee reel lo)\b")
    if re.search(banned, script):
        probs.append("mentions the creator/page we got the idea from (not allowed)")
    return probs


def write_script(kind: str, topic_hint: str, ref_urls: list[str] | None = None, tech: bool = False,
                 extra: str = "") -> dict[str, Any]:
    ref_urls = ref_urls or []
    facts, sources = research(topic_hint, ref_urls)
    base = f"""You write {kind} scripts for the Dhairyam pages (Telugu audience, India first).
{TECH_STYLE if tech else STYLE}
{extra}

EXAMPLE OF A PERFECT SCRIPT (copy this style, NOT its topic):
<<<
{TECH_EXAMPLE if tech else STYLE_EXAMPLE}
>>>

TOPIC (from a viral post — use only the topic, do NOT copy it, do NOT mention who posted it):
{topic_hint}

RESEARCH (the only facts you may use):
{facts or "(research failed — use only facts stated in the topic above, keep it short)"}

Reply in EXACTLY this format, nothing else:
=== TITLE ===
<hook title, under 80 chars>
=== SCRIPT ===
<the full Tenglish script with line breaks, starting with the hook title line>
=== ADDED ===
- <each point we added that the original post did not have>"""
    out: dict[str, Any] = {}
    prompt = base
    for attempt in range(3):
        try:
            out = parse_script_reply(call_gemini(prompt, want_json=False))
        except Exception as exc:
            log(f"[SCRIPT WARN] {exc}")
            break
        probs = script_problems(out.get("script", ""), tech)
        if not probs:
            break
        log(f"[SCRIPT] retry {attempt + 1}: {probs}")
        prompt = base + "\n\nYOUR LAST DRAFT HAD PROBLEMS: " + "; ".join(probs) + ". Fix them and reply again in the same format."
    if not out.get("script"):
        out = {"title": topic_hint[:80], "script": "[Gemini failed to write this script today]", "new_points_added": []}
    if not tech:  # tech (Varun style) names news outlets on purpose; only creators are banned
        out["script"] = re.sub(r"(?i)\b(according to|as per)\s+[A-Z][\w .&-]{1,40}[,:]?\s*", "", out["script"])
    out["fact_sources"] = sources
    if not facts and "Gemini failed" not in out["script"]:
        out["title"] = "[CHECK FACTS: research failed today] " + out.get("title", "")
    return out


# =============================================================================
# 5. GOOGLE SHEET + DOC + EMAIL
# =============================================================================
def google_creds():
    info = json.loads(GOOGLE_SERVICE_ACCOUNT_JSON)
    return service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/documents"])


SHEET_HEADER = ["Date (IST)", "Type", "Rank", "Title / Caption", "Creator / Outlet", "Subs", "Hours live",
                "Likes / Views", f"Comments in last {IG_COMMENT_HOURS}h", "Script pulled (100K+)", "Speed",
                "Total comments", "Rule passed", "Why it fits (AI)", "Link", "Used for script?"]


def sheet_rows(ig, ig_rule, story, story_rule, boom, boom_rule, yt, yt_rule) -> list[list[Any]]:
    date = NOW_IST.strftime("%d-%b-%Y %I:%M %p")
    rows = []
    for i, r in enumerate(ig):
        rc = r.get("recent_comments")
        rows.append([date, "Instagram reel", i + 1, r["caption"][:200], "@" + r["owner"], "", r.get("hours_live", ""),
                     r["likes"], "" if rc is None else f"{rc}/{r.get('comments_checked', '')}",
                     "YES" if r.get("transcript") else ("FAILED" if r["likes"] >= IG_SCRIPT_LIKES else ""),
                     f"{r.get('likes_per_hour', 0):,} likes/h", r["comments"],
                     ig_rule + (f" ({r['note']})" if r.get("note") else ""), r.get("fit_reason", ""), r["url"],
                     "YES" if i == 0 else ""])
    if story:
        label = {"major": "Major news", "innovation": "Innovation story", "ai_update": "AI update"}.get(story.get("mode"), "Story")
        rows.append([date, f"Tech: {label}", 1, story.get("title", ""), story.get("who", "") or
                     ", ".join(story.get("outlets", []))[:200], "", "", "", "", "", "", "", story_rule,
                     story.get("why_people_connect", "") or story.get("why", ""), "\n".join(story.get("urls", [])), "YES"])
    if boom:
        rows.append([date, "Tech: AI boom", 1, boom.get("title", ""), ", ".join(boom.get("outlets", []))[:200], "", "",
                     "", "", "", f"{boom.get('outlet_count', '')} outlets", "", boom_rule,
                     boom.get("why_booming", ""), "\n".join(boom.get("urls", [])), "YES"])
    for i, v in enumerate(yt):
        rows.append([date, "YouTube (idea)", i + 1, v["title"], v["channel"], v["subscribers"], v.get("hours_live", ""),
                     v["views"], "", "", f"{v['outlier']}x subs | {v['views_per_hour']:,} views/h", v["comments"],
                     yt_rule, v.get("fit_reason", ""), v["url"], ""])
    if not rows:
        rows.append([date, "-", "", "Nothing qualified today", "", "", "", "", "", "", "", "", "", "", "", ""])
    return rows


def recent_script_titles(creds) -> list[str]:
    """Titles used in the last ~2 weeks (History tab), so the story finder does not repeat itself."""
    try:
        sheets = build("sheets", "v4", credentials=creds).spreadsheets()
        vals = sheets.values().get(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_HISTORY_TAB}'!B2:D2000").execute()
        rows = [r for r in vals.get("values", []) if len(r) >= 3 and r[0].startswith("Tech")]
        return [r[2][:90] for r in rows[-40:]]
    except Exception as exc:
        log(f"[HISTORY WARN] {exc}")
        return []


def update_sheet(creds, rows: list[list[Any]]) -> None:
    sheets = build("sheets", "v4", credentials=creds).spreadsheets()
    tabs = {s["properties"]["title"] for s in sheets.get(spreadsheetId=GOOGLE_SHEET_ID).execute()["sheets"]}
    adds = [{"addSheet": {"properties": {"title": t}}} for t in (GOOGLE_SHEET_TAB, GOOGLE_HISTORY_TAB) if t not in tabs]
    if adds:
        sheets.batchUpdate(spreadsheetId=GOOGLE_SHEET_ID, body={"requests": adds}).execute()

    # Today's view
    sheets.values().clear(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_SHEET_TAB}'!A1:Z100").execute()
    sheets.values().update(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_SHEET_TAB}'!A1",
                           valueInputOption="USER_ENTERED",
                           body={"values": [[f"Today's picks — {NOW_IST.strftime('%d %b %Y %I:%M %p IST')}"],
                                            SHEET_HEADER] + rows}).execute()
    # History (append forever)
    existing = sheets.values().get(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_HISTORY_TAB}'!A1:A1").execute()
    body = rows if existing.get("values") else [SHEET_HEADER] + rows
    sheets.values().append(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_HISTORY_TAB}'!A1",
                           valueInputOption="USER_ENTERED", insertDataOption="INSERT_ROWS",
                           body={"values": body}).execute()
    log("[SHEET] Creatives + History updated.")


def doc_section(n: int, label: str, s: dict[str, str] | None, ref_links: list[str], rule: str) -> str:
    if not s:
        return f"{n}. {label}\nNothing qualified today ({rule}).\n\n"
    added = "\n".join(f"  + {p}" for p in s.get("new_points_added", []))
    facts = "\n".join(f"  - {u}" for u in s.get("fact_sources", [])[:4])
    refs = "\n".join(f"  - {u}" for u in ref_links)
    return (f"{n}. {label}: {s.get('title', '')}  ({len(s.get('script', ''))} chars)\n"
            f"{s.get('script', '').strip()}\n\n"
            f"Our added points:\n{added}\n"
            f"Fact sources:\n{facts}\n"
            f"Original viral post (to re-check, NOT to read out):\n{refs}\n"
            f"Rule passed: {rule}\n\n")


def prepend_doc(creds, block: str) -> None:
    """Wipe the WHOLE Doc first, check it is empty, then write only today's scripts
    (old days stay in the Sheet's History tab)."""
    docs = build("docs", "v1", credentials=creds).documents()
    end = docs.get(documentId=GOOGLE_DOC_ID).execute()["body"]["content"][-1]["endIndex"]
    if end > 2:
        docs.batchUpdate(documentId=GOOGLE_DOC_ID, body={"requests": [
            {"deleteContentRange": {"range": {"startIndex": 1, "endIndex": end - 1}}}]}).execute()
    left = docs.get(documentId=GOOGLE_DOC_ID).execute()["body"]["content"][-1]["endIndex"]
    if left > 2:
        raise RuntimeError(f"Doc not empty after clearing (endIndex {left}); not writing so nothing gets mixed")
    log("[DOC] whole Doc cleared")
    docs.batchUpdate(documentId=GOOGLE_DOC_ID, body={"requests": [
        {"insertText": {"location": {"index": 1}, "text": block}}]}).execute()
    log("[DOC] today's scripts written")


def send_email(lines: list[str]) -> None:
    today = NOW_IST.strftime("%d %b %Y")
    items = "".join(f"<p>{l}</p>" for l in lines)
    html = (f"<div style='font-family:Arial;line-height:1.6;color:#111'><h2>Daily Viral Brief — {today}</h2>{items}"
            f"<hr/><p><a href='{DOC_URL}'>Open scripts (Doc)</a> · <a href='{SHEET_URL}'>Check links &amp; numbers (Sheet)</a></p></div>")
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = f"Daily Viral Brief — {today}", GMAIL_ADDRESS, RECIPIENT_EMAIL
    msg.attach(MIMEText(html, "html"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
        server.sendmail(GMAIL_ADDRESS, [RECIPIENT_EMAIL], msg.as_string())
    log(f"[EMAIL] Sent to {RECIPIENT_EMAIL}.")


# =============================================================================
# MAIN
# =============================================================================
def safe(fn, *args, default=None):
    try:
        return fn(*args)
    except Exception as exc:
        log(f"[ERROR] {fn.__name__}: {exc}")
        return default


def main() -> None:
    log(f"[START] {NOW_IST.isoformat()}")
    creds = google_creds()

    # 1. Instagram: reels tab, reel by reel (no hashtags)
    ig, ig_rule = safe(run_instagram_reels_tab, creds, default=([], "Instagram step failed"))
    # YouTube top India education videos: Sheet only (ideas), no script
    yt, yt_rule = safe(run_youtube_waterfall, default=([], "YouTube step failed"))
    # 2. Dhairyam.tech story: major news of the day, else innovation story, else latest AI update
    news24 = safe(collect_news, 24, default=[]) or []
    story, story_rule = safe(run_tech_story, news24, recent_script_titles(creds),
                             default=(None, "Story step failed"))
    # 3. AI boom: the AI story everyone is reacting to
    boom, boom_rule = safe(run_ai_boom, (story or {}).get("title", ""), default=(None, "AI boom step failed"))

    # Scripts (topic only -> research -> our own version)
    s_ig = None
    if ig:
        top = ig[0]
        hint = f"{top.get('topic', '')}: {top['caption']}"
        if top.get("transcript"):
            hint += f"\nWHAT THE VIRAL REEL SAYS (topic only, never copy):\n{top['transcript'][:2500]}"
        s_ig = write_script("Instagram Reel", hint)
    s_story = None
    if story:
        hint = f"{story.get('title', '')}. {story.get('summary', '')} Who: {story.get('who', '')}"
        if story.get("mode") == "innovation":
            s_story = write_script("Dhairyam.tech innovation story reel", hint, story.get("urls", []), tech=True,
                                   extra=STORY_EXTRA)
        else:
            s_story = write_script("Dhairyam.tech tech news reel", hint, story.get("urls", []), tech=True)
    s_boom = (write_script("Dhairyam.tech AI news reel", f"{boom['title']}. {boom.get('summary', '')}",
                           boom.get("urls", []), tech=True) if boom else None)

    story_label = {"major": "DHAIRYAM.TECH: MAJOR NEWS (replaces innovation today)",
                   "innovation": "DHAIRYAM.TECH: INNOVATION STORY",
                   "ai_update": "DHAIRYAM.TECH: LATEST AI UPDATE (no innovation story found)"}.get(
        (story or {}).get("mode"), "DHAIRYAM.TECH STORY")
    ig_section = doc_section(1, "INSTAGRAM VIRAL REEL", s_ig, [r["url"] for r in ig], ig_rule)
    if ig and ig[0].get("transcript"):
        ig_section += f"Original reel script (pulled, {ig[0]['likes']:,} likes, for reference only):\n{ig[0]['transcript']}\n\n"
    block = (f"==================================================\n"
             f"DATE: {NOW_IST.strftime('%d %b %Y — %I:%M %p IST')}\n"
             f"==================================================\n\n"
             + ig_section
             + doc_section(2, story_label, s_story, (story or {}).get("urls", []), story_rule)
             + doc_section(3, "DHAIRYAM.TECH: AI BOOM NEWS", s_boom, (boom or {}).get("urls", []), boom_rule)
             + "\n")

    safe(update_sheet, creds, sheet_rows(ig, ig_rule, story, story_rule, boom, boom_rule, yt, yt_rule))
    safe(prepend_doc, creds, block)
    safe(send_email, [
        f"<b>1. Instagram reel:</b> {(s_ig or {}).get('title', 'nothing qualified')} <i>({ig_rule})</i>",
        f"<b>2. {story_label.title()}:</b> {(s_story or {}).get('title', 'nothing found')} <i>({story_rule})</i>",
        f"<b>3. AI boom news:</b> {(s_boom or {}).get('title', 'nothing found')} <i>({boom_rule})</i>",
    ])
    log("[DONE]")


if __name__ == "__main__":
    main()
