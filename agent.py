#!/usr/bin/env python3
"""
Dhairyam.tech Daily Tech News Agent (v5, 06-Dec-2026) — runs once a day on GitHub Actions (08:15 IST trigger).

TECH NEWS ONLY (no Instagram, no Apify). 3 Tenglish reel scripts a day, in the style of the reels the user
shot on 03-05 Dec 2026: NSA post-quantum warning, Jensen Huang vs the US Senate, China AI hack of the CIA/FBI.

  1. Reads 45+ big tech, AI and cyber-security news sites + official blogs (RSS), last 24 h (36 h / 48 h if thin).
  2. Groups the articles into stories and counts how many DIFFERENT sites wrote each one.
  3. Rates every story for HOOK POWER (0-10) the Dhairyam.tech way: hacking / spying / data breaches,
     government vs Big Tech (Senate, bans, chips to China), security warnings (NSA, CISA, CERT-In),
     AI shocks (AI misused, AI companies in trouble, huge launches), billionaire CEO scandals. Boring news
     (phone reviews, deals, small funding, earnings detail) scores low. Top tech YouTubers covering the
     same story (free YouTube RSS, titles only) adds a bonus.
  4. Picks the TOP 3 different stories (hook power + number of sites + creators).
  5. For each: reads the articles, keeps the points common to 2+ sites, then Gemini + Google Search
     confirms them on big outlets (NYT, Reuters, FT, Bloomberg, official sites) and finds one real India number.
  6. Writes 3 scripts (~1,000-1,500 chars, ~60-90 s): negative hook -> re-hook -> info -> re-hook -> info ->
     re-hook -> answer -> Indian angle -> end. The writer self-checks against the editor's 10/10 rules; the editor scores it, one rewrite if below 10.
  Speed: feeds load in parallel, the 3 stories are researched + written at the same time, one Gemini call
  per story for research, fastest Gemini model tried first, 60 s per call.

Output: Email (3 full scripts), Google Doc (today only), Sheet (Creatives = today, History = all days).
"""

import json
import os
import re
import smtplib
import time
from concurrent.futures import ThreadPoolExecutor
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
DRY_RUN = os.getenv("DRY_RUN") == "1"   # test: no Sheet/Doc/email writes, prints everything
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "")          # not needed any more (creator check uses free RSS)
GOOGLE_SERVICE_ACCOUNT_JSON = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")
GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS", "")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "")
RECIPIENT_EMAIL = os.getenv("RECIPIENT_EMAIL") or GMAIL_ADDRESS

GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID") or "1GEwWnaDXbYmGelRp8X4Q-XsLo6uT6WQyc-_DOnC__Iw"
GOOGLE_SHEET_TAB = os.getenv("GOOGLE_SHEET_TAB") or "Creatives"
GOOGLE_HISTORY_TAB = os.getenv("GOOGLE_HISTORY_TAB") or "History"
GOOGLE_DOC_ID = os.getenv("GOOGLE_DOC_ID") or "1siaaj87QPg1_M_h8F3tftZYDFthMvtCJjQiQwDhUgPs"
SHEET_URL = f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEET_ID}/edit"
DOC_URL = f"https://docs.google.com/document/d/{GOOGLE_DOC_ID}/edit"


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name) or default)
    except ValueError:
        return default


# =============================================================================
# RULES (change any of these as GitHub "Variables" without touching code)
# =============================================================================
SCRIPTS_PER_DAY = env_int("SCRIPTS_PER_DAY", 3)
SCRIPT_CHARS = (env_int("SCRIPT_MIN_CHARS", 1_000), env_int("SCRIPT_MAX_CHARS", 1_500))   # ~60-90 s
NEWS_MIN_SITES = env_int("NEWS_MIN_SITES", 3)        # a story needs 3+ different sites (else best available)
NEWS_HUGE_SITES = env_int("NEWS_HUGE_SITES", 10)
MIN_HOOK = env_int("MIN_HOOK", 6)                     # hook power /10 needed to be picked
ARTICLES_TO_READ = env_int("ARTICLES_TO_READ", 6)
CREATOR_LOOKBACK_HOURS = 72

IST = timezone(timedelta(hours=5, minutes=30))
NOW_UTC = datetime.now(timezone.utc)
NOW_IST = NOW_UTC.astimezone(IST)

# Top tech / AI YouTubers: only their newest video TITLES are read (free RSS), as a "creators are covering
# this story" bonus. Their names are never put in a script.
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
    "UCBJycsmduvYEL83R_U4JriQ": "Marques Brownlee",
    "UCMiJRAwDNSNzuYeN2uWa0pA": "Mrwhosetheboss",
    "UC4QZ_LsYcvcq7qOsOhpAX4A": "ColdFusion",
    "UCbRP3c757lWg9M-U7TyEkXA": "Theo - t3.gg",
    "UCY6N8zZhs2V7gNTUxPuKWoQ": "Ishan Sharma",
}

# Big tech / AI / cyber-security news sites and official blogs (all tested 06-Dec-2026).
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
    ("Bloomberg Tech", "https://feeds.bloomberg.com/technology/news.rss"),
    ("BBC Technology", "https://feeds.bbci.co.uk/news/technology/rss.xml"),
    ("The Guardian Tech", "https://www.theguardian.com/technology/rss"),
    ("NYT Technology", "https://rss.nytimes.com/services/xml/rss/nyt/Technology.xml"),
    ("Washington Post Tech", "https://feeds.washingtonpost.com/rss/business/technology"),
    ("SiliconANGLE", "https://siliconangle.com/feed/"),
    ("The Decoder", "https://the-decoder.com/feed/"),
    ("MarkTechPost", "https://www.marktechpost.com/feed/"),
    ("Gadgets360", "https://feeds.feedburner.com/gadgets360-latest"),
    ("Livemint Tech", "https://www.livemint.com/rss/technology"),
    ("ET Tech", "https://economictimes.indiatimes.com/tech/rssfeeds/13357270.cms"),
    ("Indian Express Tech", "https://indianexpress.com/section/technology/feed/"),
    ("Analytics India Magazine", "https://analyticsindiamag.com/feed/"),
    ("Hindustan Times Tech", "https://www.hindustantimes.com/feeds/rss/technology/rssfeed.xml"),
    # cyber security / hacking (the user's China-AI-hack and NSA reels)
    ("BleepingComputer", "https://www.bleepingcomputer.com/feed/"),
    ("The Hacker News", "https://feeds.feedburner.com/TheHackersNews"),
    ("Krebs on Security", "https://krebsonsecurity.com/feed/"),
    ("The Record", "https://therecord.media/feed"),
    ("SecurityWeek", "https://www.securityweek.com/feed/"),
    ("Dark Reading", "https://www.darkreading.com/rss.xml"),
    ("CyberScoop", "https://cyberscoop.com/feed/"),
    # official blogs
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
# 60 s per call: an overloaded model used to hang 5-20 min per call and the 07-Dec run hit GitHub's 60-min limit.
gemini_client = genai.Client(api_key=GEMINI_API_KEY, http_options=types.HttpOptions(timeout=60_000))
RUN_START = time.time()
RUN_BUDGET_SEC = env_int("RUN_BUDGET_MIN", 40) * 60       # stop the 10/10 rewrites after this, still deliver


def minutes_left() -> float:
    return (RUN_BUDGET_SEC - (time.time() - RUN_START)) / 60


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


def fastest_first(models: list[str]) -> list[str]:
    """Ping the top 4 models at the same time (tiny prompt, 20 s limit) and try the fastest ones first.
    An overloaded model (e.g. 3.8 Flash on 06/07-Dec, 5-20 min per call) goes to the back."""
    quick = genai.Client(api_key=GEMINI_API_KEY, http_options=types.HttpOptions(timeout=20_000))
    top = [m for m in models if "lite" not in m][:4]

    def ping(m: str) -> tuple[str, float]:
        t = time.time()
        try:
            quick.models.generate_content(model=m, contents="Reply: ok")
            return m, time.time() - t
        except Exception:
            return m, 999.0
    with ThreadPoolExecutor(max_workers=len(top) or 1) as pool:
        speed = dict(pool.map(ping, top))
    ordered = sorted(top, key=lambda m: speed[m]) + [m for m in models if m not in top]
    log("[GEMINI] speed check: " + ", ".join(f"{m} {speed[m]:.0f}s" for m in top))
    return ordered


GEMINI_MODELS = fastest_first(GEMINI_MODELS)
SEARCH_DEAD: list[bool] = []   # Google Search quota used up this run
BUSY: dict[str, int] = {}       # 503 / timeout count per model this run
DEAD_MODELS: set[str] = set()   # models that hit 404 / daily quota in this run
# lite models research badly: used only as the LAST fallback when the good ones are out of quota
GOOD_MODELS = [m for m in GEMINI_MODELS if "lite" not in m] + [m for m in GEMINI_MODELS if "lite" in m]


def call_gemini(prompt: Any, want_json: bool = True, search: bool = False, models: list[str] | None = None,
                extra_config: dict[str, Any] | None = None) -> Any:
    """Call Gemini with model fallback. search=True lets Gemini use Google Search (research)."""
    last_err: Exception | None = None
    order = [m for m in (models or GEMINI_MODELS) if m not in DEAD_MODELS]
    order = [m for m in order if BUSY.get(m, 0) < 2] + [m for m in order if BUSY.get(m, 0) >= 2]   # busy models last
    for model_name in order:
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
                if "429" in msg and ("PerDay" in msg or attempt == 1):
                    DEAD_MODELS.add(model_name)             # daily quota used up: never retry it this run
                    log(f"[GEMINI] {model_name} out of quota, skipped for the rest of this run")
                    break
                if "503" in msg or "504" in msg or "UNAVAILABLE" in msg or "DEADLINE" in msg or "timed out" in msg.lower() or "timeout" in msg.lower():
                    BUSY[model_name] = BUSY.get(model_name, 0) + 1
                    break                                   # overloaded / slow: next model at once
                time.sleep(20 if "429" in msg else 4)       # per-minute limit: wait, then retry once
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
# STEP 1: NEWS FROM 45+ SITES  +  WHAT TOP TECH YOUTUBERS ARE COVERING (titles only)
# =============================================================================
FEED_CACHE: dict[str, Any] = {}


def parse_feed(url: str):
    """Download with a 20 s timeout (feedparser alone can hang forever on a slow site), then parse. Cached."""
    if url not in FEED_CACHE:
        r = requests.get(url, timeout=20, headers={"User-Agent": UA})
        FEED_CACHE[url] = feedparser.parse(r.content)
    return FEED_CACHE[url]


def prefetch_feeds(urls: list[str]) -> None:
    """Download all feeds AT THE SAME TIME (one by one took ~3 min)."""
    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(lambda u: safe(parse_feed, u), [u for u in urls if u not in FEED_CACHE]))


def collect_site_news(hours: int) -> list[dict[str, Any]]:
    cutoff = NOW_UTC - timedelta(hours=hours)
    items: list[dict[str, Any]] = []
    live = 0
    prefetch_feeds([u for _, u in NEWS_FEEDS])
    for site, url in NEWS_FEEDS:
        try:
            p = parse_feed(url)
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


def creator_titles() -> list[str]:
    """Newest video titles (last 3 days) of top tech YouTubers, from YouTube's free RSS. No API quota."""
    titles: list[str] = []
    cutoff = NOW_UTC - timedelta(hours=CREATOR_LOOKBACK_HOURS)
    prefetch_feeds([f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}" for cid in YT_CREATORS])
    for cid in YT_CREATORS:
        try:
            p = parse_feed(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}")
            for e in p.entries[:10]:
                pub = entry_time(e)
                if pub and pub >= cutoff and e.get("title"):
                    titles.append(e["title"].strip())
        except Exception:
            pass
    log(f"[YT] {len(titles)} creator videos in the last {CREATOR_LOOKBACK_HOURS} h (titles only)")
    return titles


# =============================================================================
# STEP 2: GROUP INTO STORIES + RATE HOOK POWER (Dhairyam.tech taste)
# =============================================================================
HOOK_GUIDE = """HOOK POWER 0-10 = how hard this story stops a scrolling Indian viewer on a Telugu tech-news reel.
The page's best reels (copy this taste):
  * "China AI tho CIA, FBI ni hack chesindi?" (state hackers used an AI tool on US agencies; AI firms also exposed)
  * "Jensen Huang ni US Senate 3 gantalu grill chesindi" (Nvidia chips smuggled to China, "you don't have credibility")
  * "NSA urgent warning: AI ippati encryption lo weak points kanipettindi" (move to post-quantum now; UPI, banking)
SCORE HIGH (8-10):
  - hacking, cyber attacks, data breaches/leaks of millions, spyware, state hackers, AI used as a weapon
  - government vs Big Tech: Senate/Congress grilling, bans, export controls, chips smuggled to China, huge fines,
    lawsuits against OpenAI/Google/Apple/Meta/Nvidia, antitrust breakups
  - urgent warnings from NSA / CISA / FBI / CERT-In / RBI, encryption broken, quantum threat
  - AI shocks: AI going rogue / lying / blackmailing in tests, AI companies hacked or leaking, a model that
    beats humans at something big, jobs replaced at scale, billion-dollar AI deals that change the race
  - billionaire CEO scandal or exit (Musk, Altman, Huang, Zuckerberg, Pichai, Nadella)
  - anything that touches Indians directly: UPI, Aadhaar, Jio/Airtel, Indian data, iPhone made in India, jobs
SCORE MEDIUM (5-7): big launches people will talk about (new GPT/Gemini/Claude model, iPhone/Tesla/SpaceX
  milestone), big layoffs, space/robotics firsts.
SCORE LOW (0-4): product reviews, phone/laptop specs, deals and sales, how-tos, small funding rounds,
  earnings detail, app feature tweaks, opinion columns, podcasts, gaming patches."""


def rank_stories(items: list[dict[str, Any]], creators: list[str], avoid: list[str]) -> list[dict[str, Any]]:
    payload = [{"id": i["id"], "site": i["site"], "title": i["title"], "s": i["summary"][:90]} for i in items]
    prompt = f"""You are the news editor of Dhairyam.tech (Telugu tech/AI news page, India). Today is {NOW_IST:%d %B %Y}.
Below are the last hours' articles from {len(NEWS_FEEDS)} tech, AI and cyber-security news sites.
1. Group the articles about the SAME story (same event / attack / launch / hearing / company news).
2. Count DISTINCT sites per story.
3. Rate each story's hook power.
{HOOK_GUIDE}
4. "creators" = how many of these YouTube video titles (top tech YouTubers, last 3 days) are about the same story:
{json.dumps(creators[:120], ensure_ascii=False)}
Do NOT pick these topics (already made into scripts recently): {json.dumps(avoid[:40], ensure_ascii=False)}
Return JSON: {{"stories": [{{"story": "short headline", "article_ids": ["..."], "hook": 0-10,
"creators": N, "why": "1 sentence: why it stops the scroll"}}]}}, best 12 stories, best first.
ARTICLES: {json.dumps(payload, ensure_ascii=False)}"""
    data = call_gemini(prompt, models=GOOD_MODELS)
    byid = {i["id"]: i for i in items}
    out = []
    for s in data.get("stories", []):
        arts = [byid[a] for a in s.get("article_ids", []) if a in byid]
        if not arts:
            continue
        s["articles"] = arts
        s["sites"] = len({a["site"] for a in arts})
        s["hook"] = float(s.get("hook") or 0)
        s["creators"] = int(s.get("creators") or 0)
        s["score"] = round(s["hook"] * 1.5 + min(s["sites"], 15) * 0.6 + min(s["creators"], 5) * 1.0, 1)
        out.append(s)
    out.sort(key=lambda s: s["score"], reverse=True)
    for s in out:
        log(f"[STORY] {s['score']:>5} | hook {s['hook']:.0f} | {s['sites']} sites | {s['creators']} creators | {s['story']}")
    return out


def pick_stories(avoid: list[str]) -> list[dict[str, Any]]:
    creators = creator_titles()
    stories: list[dict[str, Any]] = []
    for hours in (24, 36, 48):
        items = collect_site_news(hours)
        if not items:
            continue
        stories = rank_stories(items, creators, avoid)
        good = [s for s in stories if s["hook"] >= MIN_HOOK and s["sites"] >= NEWS_MIN_SITES]
        if len(good) >= SCRIPTS_PER_DAY:
            for s in stories:
                s["hours"] = hours
            break
        log(f"[NEWS] only {len(good)} strong stories in {hours} h, widening the window")
    for s in stories:
        s.setdefault("hours", 48)
    strong = [s for s in stories if s["hook"] >= MIN_HOOK and s["sites"] >= NEWS_MIN_SITES]
    rest = [s for s in stories if s not in strong]                  # fill up with the best available
    return (strong + rest)[:SCRIPTS_PER_DAY]


# =============================================================================
# STEP 3: READ ARTICLES -> COMMON POINTS -> CONFIRM ON BIG OUTLETS + INDIA NUMBER
# =============================================================================
def article_text(url: str) -> str:
    """Download an article and keep its paragraph text (good enough for news pages)."""
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": UA}, allow_redirects=True)
        if r.status_code != 200:
            return ""
        html = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header|aside)[^>]*>.*?</\1>", " ", r.text)
        paras = [unescape(re.sub(r"<[^>]+>", "", p)).strip() for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", html)]
        text = "\n".join(p for p in paras if len(p) > 60)
        return text[:5000]
    except Exception:
        return ""


def research_story(story: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """ONE Gemini call per story: read the articles + Google Search check on big outlets + India angle.
    If the Search quota is used up, the same prompt runs without Search (facts from the articles only)."""
    one_per_site: dict[str, dict[str, Any]] = {}
    for a in story["articles"]:
        one_per_site.setdefault(a["site"], a)
    texts = []
    for a in list(one_per_site.values())[:ARTICLES_TO_READ]:
        t = article_text(a["url"])
        a["read"] = bool(t)
        texts.append({"site": a["site"], "title": a["title"], "text": (t or a["summary"])[:3500]})
    log(f"[NEWS] read {sum(1 for x in texts if len(x['text']) > 300)}/{len(texts)} full articles: {story['story'][:60]}")
    task = f"""Today is {NOW_IST:%d %B %Y}. Story: "{story['story']}".
Below are {len(texts)} articles about it from different tech sites.
1. Keep the COMMON points: facts stated in 2+ articles (exact names, numbers, dates, prices, %).
   If only one article could be read, keep its hard facts.
2. Find who REPORTED it first (New York Times, Reuters, FT, Bloomberg, official blog, government advisory)
   and any denial or reply.
3. SEARCH_STEP
Reply with ONLY a JSON object:
{{"headline": "...", "common_points": [{{"point": "...", "sites": ["..."]}}],
"original_source": "...", "denial_or_reply": "or empty", "twist": "the most surprising fact, or empty",
"keywords": ["6-10 keywords"],
"outlets": ["big outlets that reported it"],
"confirmed_points": ["extra points confirmed by big outlets, with which outlet said it"],
"wrong_or_unconfirmed": ["points that are only claims"],
"latest": ["1-3 newest developments in the last 24 h"],
"india_angle": "why it matters to Indians (UPI, Aadhaar, banking, jobs, Indian companies, prices in rupees)",
"india_number": "ONE real, recent India number that fits + its source, or empty (never invent)"}}
ARTICLES: {json.dumps(texts, ensure_ascii=False)}"""
    with_search = task.replace("SEARCH_STEP", "Use Google Search to confirm it on big outlets and official sources (NYT, Reuters, "
                               "FT, Bloomberg, AP, BBC, company blogs, nsa.gov, cisa.gov, cert-in.org.in, pib.gov.in), "
                               "add the latest developments and one real India number.")
    if not SEARCH_DEAD:
        for model_name in [m for m in GOOD_MODELS if m not in DEAD_MODELS and BUSY.get(m, 0) < 2][:3]:
            try:
                resp = gemini_client.models.generate_content(model=model_name, contents=with_search,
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
                    log(f"[RESEARCH] {len(data.get('common_points', []))} points, outlets {data.get('outlets', [])[:4]} ({model_name})")
                    return data, list(dict.fromkeys(sources))[:6]
            except Exception as exc:
                msg = str(exc)
                log(f"[RESEARCH WARN] {model_name}: {msg[:140]}")
                if "429" in msg:
                    SEARCH_DEAD.append(True)     # Search has its OWN small quota: stop using it this run
                    log("[RESEARCH] Google Search quota used up: articles only from now on")
                    break
                if "404" in msg or "NOT_FOUND" in msg:
                    DEAD_MODELS.add(model_name)
                else:
                    BUSY[model_name] = BUSY.get(model_name, 0) + 1
    no_search = task.replace("SEARCH_STEP", "Do not search. Use only the articles; leave outlets/latest/india_number empty if unknown.")
    return call_gemini(no_search, models=GOOD_MODELS), []


# =============================================================================
# STEP 4: SCRIPT WRITING (Tenglish, Dhairyam.tech, China-AI-hack format)
# =============================================================================
TECH_STYLE = """DHAIRYAM.TECH NEWS-REEL STYLE, in Tenglish (Telugu written in English letters, tech words in English),
so a normal Telugu viewer understands every line.
- Calm, confident, fast newsroom tone. Let the facts be the shock. No filler, no greeting.

FIXED STRUCTURE, EVERY SCRIPT, IN THIS ORDER (the user's rule, 06-Dec-2026):
  1. NEGATIVE HOOK (line 1, 4-10 words): fear / loss / danger / "you are not safe" framing, as a question or
     claim about a loss or danger to the viewer or the world, NOT a neutral curiosity question
     GOOD: "Mee UPI, bank passwords inka safe kaadu!", "China AI tho CIA, FBI ni hack chesindi!",
           "Mee IT job ki AI agents expiry date pettesayi!", "Nvidia chips tho China war ki ready avtondi!"
     BAD (neutral): "Nvidia chips China ki vellaya?", "Satya Nadella kotta AI plan".
  2. RE-HOOK / OPEN LOOP (line 2): promise a bigger danger or answer at the end
     ("Kani asalu danger aa hack kaadu, chivarlo cheptha.").
  3. INFO 1 (3-5 lines): source line + what happened, exact names/numbers.
  4. RE-HOOK 2 (1 line): a turn that raises the stakes ("Ikkada asalu shock enti ante...").
  5. INFO 2 (3-5 lines): how it works + one everyday analogy + denial/reply.
  6. RE-HOOK 3 (1 line): "Ippudu asalu danger:" / "Ippudu chivari twist:".
  7. ANSWER TO THE HOOK (2-3 lines): pay off line 1 and line 2 clearly, with its source; one sum-up line.
  8. INDIAN ANGLE (2-3 lines): what it means for Indians (UPI, banking, Aadhaar, jobs, prices); add a REAL India
     number with its source ONLY if the MATERIAL has one.
  9. END: one debate question + "Comment lo cheppandi." + "Daily tech news kosam Dhairyam.tech ni follow avvandi."

- Source line: "<New York Times / Reuters / official site> report prakaram," (its screenshot goes on screen).
- ONE fact per short line (1-2 seconds each), so every line can carry a new visual. Exact numbers, names, dates.
- Give the thing a name and explain how it works in 2-3 lines, then ONE everyday analogy in a short line
  ("Okka donga kaadu, alasata lekunda thalupulu try chese robot army.").
- Include the denial / reply if there is one ("China matram deny chestondi.").
- The twist: "Ippudu asalu danger:" + the bigger, scarier angle with its source.
- One sum-up line ("Ante AI attack weapon ayyindi, AI companies ye target ayyayi.").
- Never invent a number, name or source that is not in the MATERIAL.
- If something is only a claim, say so once ("Kani jagrtha ga vinandi. Ivi claims matrame.").
- End: one debate question + "Comment lo cheppandi." + "Daily tech news kosam Dhairyam.tech ni follow avvandi."
- NEVER name a YouTuber / creator / channel / Instagram page. Never copy an article's sentences."""

TECH_EXAMPLE = """China AI tho CIA, FBI ni hack chesindi?
Kani asalu danger aa hack kaadu, chivarlo cheptha.
New York Times report prakaram,
China-linked hackers chala US government agencies lo ki chorabaddaru.
Target list lo CIA, FBI sensitive networks kuda unnayi.
Weapon peru Artex. Oka AI-powered hacking tool.
Idi attack process ni automate chestundi.
Okati tarvata okati, chala organisations ni rapid ga hit chestundi.
Okka donga kaadu, alasata lekunda thalupulu try chese robot army.
China matram deny chestondi.
Ippudu asalu danger: AI ni tayaru chese companies ne safe ga levu.
Ade roju Financial Times report,
Anthropic, OpenAI models kuda state hackers attacks ki vulnerable ani.
Anthropic matram, aa review chesina RAND ki maa systems access ledu antondi.
Ante AI attack weapon ayyindi, AI companies ye target ayyayi.
Mana India lo 2025 lone CERT-In 29 lakh paiga cyber incidents handle chesindi.
Ivi AI speed lo vasthe, mana UPI, banking, Aadhaar ki defence kuda AI speed lo undali.
AI hacking ni aapagalama? Comment lo cheppandi.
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
    if len(re.findall(r"\d", script)) < 2:
        probs.append("not enough exact numbers/facts")
    if script.count("\n") < 12:
        probs.append("not enough line breaks (one fact per line)")
    if "prakaram" not in script.lower():
        probs.append("no '<source> report prakaram,' line")
    if "dhairyam.tech" not in script.lower():
        probs.append("missing the follow line")
    if CREATOR_NAMES.search(script):
        probs.append("mentions a YouTuber/creator or 'ee video lo' (not allowed)")
    return probs


def write_script(material: str) -> dict[str, Any]:
    lo, hi = SCRIPT_CHARS
    base = f"""You write news-reel scripts for Dhairyam.tech (Telugu audience, India first).
{TECH_STYLE}
- Length: {lo}-{hi} characters.

BEFORE YOU REPLY, check your script against the strict editor's 10/10 rules and fix anything that fails:
{JUDGE_RULES.format(lo=lo, hi=hi)}

EXAMPLE OF A PERFECT SCRIPT (the user shot this one; copy its structure and rhythm, NOT its topic):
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
    for attempt in range(2):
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
        return {"title": "[Gemini failed to write this script today]", "script": "", "keywords": [], "score": 0}

    # 10/10 CHECK: the writer already self-checked against the editor's rules; the strict editor scores it once.
    # Below 10 -> ONE rewrite with the editor's fixes, scored again; the better draft is kept.
    judged = safe(judge_script, out["script"], material, default={}) or {}
    best = dict(out, score=float(judged.get("score") or 0), notes="; ".join(judged.get("fixes", [])[:4]))
    log(f"[SCORE] {best['score']}/10 {judged.get('fixes', [])[:2]}")
    cur, fixes = out, judged.get("fixes", [])
    for rnd in range(2):                                   # up to 2 rewrites while below 10/10
        if not judged or best["score"] >= 10 or not fixes or minutes_left() < 0:
            break
        try:
            new = parse_script_reply(call_gemini(
                base + "\n\nYOUR DRAFT:\n" + cur["script"] + f"\n\nA strict editor scored it {best['score']}/10. "
                "Fix EVERY point below so it scores 10/10, keep the fixed structure and the facts, reply in the "
                "same format:\n- " + "\n- ".join(fixes), want_json=False, models=GOOD_MODELS))
        except Exception as exc:
            log(f"[SCRIPT WARN] rewrite: {exc}")
            break
        if not new.get("script") or script_problems(new["script"], lo, hi):
            continue
        j2 = safe(judge_script, new["script"], material, default={}) or {}
        s2 = float(j2.get("score") or 0)
        log(f"[SCORE] after rewrite {rnd + 1}: {s2}/10")
        cur, fixes = new, j2.get("fixes", [])
        if s2 >= best["score"]:
            best = dict(new, score=s2, notes="; ".join(fixes[:4]))
    return best


def judge_script(script: str, material: str) -> dict[str, Any]:
    """Strict editor: score the script /10 against the fixed structure and the facts."""
    prompt = f"""You are the strictest reel editor of Dhairyam.tech (Telugu tech news, Tenglish). Score this script 0-10.
Give 10 ONLY if ALL are true:
{JUDGE_RULES.format(lo=SCRIPT_CHARS[0], hi=SCRIPT_CHARS[1])} (script is now {len(script)} chars)
Every point below 10 MUST come with a concrete fix (the exact new line to use). If you cannot name a concrete
change, the script is 10/10: never take points off for "verify" or "make sure".
Return JSON: {{"score": 0-10, "fixes": ["exact changes needed to reach 10/10; empty if 10"]}}
MATERIAL:
{material}
SCRIPT:
{script}"""
    return call_gemini(prompt, models=GOOD_MODELS)


JUDGE_RULES = """1. Line 1 is a NEGATIVE hook (fear / loss / danger), 4-10 words, makes a Telugu viewer stop scrolling.
2. Line 2 is an open loop that promises something bigger at the end.
3. Order is: negative hook -> re-hook -> info -> re-hook -> info -> re-hook -> ANSWER to the hook -> Indian angle -> end.
4. The answer clearly pays off the hook and open loop (no cheating, no clickbait without payoff).
5. Every fact, name and number is in the MATERIAL (no invented facts); a source line names the outlet.
6. One fact per short line, simple Tenglish a normal Telugu viewer understands, one everyday analogy.
7. Indian angle gives a clear "why it matters to me" for Indians; it uses a real India number with its source
   ONLY IF the MATERIAL has one (never demand or invent a number that is not in the MATERIAL).
8. Ends with a debate question + "Comment lo cheppandi." + "Daily tech news kosam Dhairyam.tech ni follow avvandi."
9. No YouTuber/creator names, no filler, no greeting, length {lo}-{hi} chars."""


def story_material(s: dict[str, Any]) -> str:
    c, k = s.get("common", {}), s.get("check", {})
    lines = [f"STORY: {c.get('headline') or s['story']}  (on {s['sites']} different sites; why it hooks: {s.get('why', '')})",
             f"ORIGINAL SOURCE / WHO REPORTED IT: {c.get('original_source', '')}",
             "", "COMMON POINTS (said by 2+ sites):"]
    lines += [f"  * {p.get('point', '')}  [{', '.join(p.get('sites', []))}]" for p in c.get("common_points", [])]
    if c.get("twist"):
        lines.append(f"TWIST: {c['twist']}")
    if c.get("denial_or_reply"):
        lines.append(f"DENIAL / REPLY: {c['denial_or_reply']}")
    if k:
        lines += ["", f"CONFIRMED BY BIG OUTLETS ({', '.join(k.get('outlets', [])) or 'not confirmed'}):"]
        lines += [f"  * {p}" for p in k.get("confirmed_points", [])]
        lines += ["LATEST (last 24 h):"] + [f"  * {p}" for p in k.get("latest", [])]
        if k.get("wrong_or_unconfirmed"):
            lines += ["ONLY CLAIMS / WRONG (never state as fact; use the honesty line if you mention them):"]
            lines += [f"  * {p}" for p in k["wrong_or_unconfirmed"]]
        if k.get("india_angle"):
            lines.append(f"INDIA ANGLE: {k['india_angle']}")
        if k.get("india_number"):
            lines.append(f"INDIA NUMBER: {k['india_number']}")
    lines.append(f"KEYWORDS: {', '.join(c.get('keywords', []))}")
    return "\n".join(lines)


def research_and_write(s: dict[str, Any]) -> None:
    data, s["sources"] = safe(research_story, s, default=({}, [])) or ({}, [])
    s["common"] = s["check"] = data or {}
    s["script"] = write_script(story_material(s))
    size = "HUGE" if s["sites"] >= NEWS_HUGE_SITES else ("booming" if s["sites"] >= NEWS_MIN_SITES else "best available")
    s["rule"] = (f"hook {s['hook']:.0f}/10, {s['sites']} sites in last {s['hours']} h ({size}), "
                 f"{s['creators']} top tech YouTuber video(s) on it, outlets: "
                 f"{', '.join(s['check'].get('outlets', [])[:5]) or 'not checked'}")


# =============================================================================
# GOOGLE SHEET + DOC + EMAIL
# =============================================================================
def google_creds():
    if not GOOGLE_SERVICE_ACCOUNT_JSON:
        return None
    info = json.loads(GOOGLE_SERVICE_ACCOUNT_JSON)
    return service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/documents"])


SHEET_HEADER = ["Date (IST)", "Type", "Rank", "Title", "Site", "Hook /10", "Sites", "YouTubers",
                "Score", "Used for script?", "Why / rule", "Link"]


def sheet_rows(stories: list[dict[str, Any]]) -> list[list[Any]]:
    date = NOW_IST.strftime("%d-%b-%Y %I:%M %p")
    rows: list[list[Any]] = []
    if not stories:
        return [[date, "Tech news", "", "Nothing found", "", "", "", "", "", "", "", ""]]
    for n, s in enumerate(stories, 1):
        rows.append([date, f"Script {n} (tech news)", n, s["script"].get("title") or s["story"], "",
                     s["hook"], s["sites"], s["creators"], s["score"], f"SCRIPT {n}", s.get("rule", ""), ""])
        for i, a in enumerate(s["articles"]):
            rows.append([date, f"Script {n} article", i + 1, a["title"], a["site"], "", "", "", "",
                         "READ" if a.get("read") else "", s["story"], a["url"]])
        for src in s.get("sources", []):
            rows.append([date, f"Script {n} outlet check", "", src.rsplit(" ", 1)[0], "", "", "", "", "", "", "",
                         src.rsplit(" ", 1)[-1]])
    return rows


def recent_script_titles(creds) -> list[str]:
    """Topics used in the last ~2 weeks (History tab), so we never repeat a topic."""
    if not creds:
        return []
    try:
        sheets = build("sheets", "v4", credentials=creds).spreadsheets()
        vals = sheets.values().get(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_HISTORY_TAB}'!B2:K3000").execute()
        rows = [r for r in vals.get("values", []) if len(r) >= 4 and (r[0].startswith("Script") or r[0].startswith("Tech"))
                and not any(w in r[0] for w in ("source", "article", "check"))]
        return [r[3][:90] for r in rows[-40:] if r[3] and not r[3].startswith(("Nothing", "["))]
    except Exception as exc:
        log(f"[HISTORY WARN] {exc}")
        return []


def update_sheet(creds, rows: list[list[Any]]) -> None:
    sheets = build("sheets", "v4", credentials=creds).spreadsheets()
    tabs = {s["properties"]["title"] for s in sheets.get(spreadsheetId=GOOGLE_SHEET_ID).execute()["sheets"]}
    adds = [{"addSheet": {"properties": {"title": t}}} for t in (GOOGLE_SHEET_TAB, GOOGLE_HISTORY_TAB) if t not in tabs]
    if adds:
        sheets.batchUpdate(spreadsheetId=GOOGLE_SHEET_ID, body={"requests": adds}).execute()
    sheets.values().clear(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_SHEET_TAB}'!A1:Z300").execute()
    sheets.values().update(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_SHEET_TAB}'!A1",
                           valueInputOption="USER_ENTERED",
                           body={"values": [[f"Today's tech news — {NOW_IST.strftime('%d %b %Y %I:%M %p IST')}"],
                                            SHEET_HEADER] + rows}).execute()
    existing = sheets.values().get(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_HISTORY_TAB}'!A1:A1").execute()
    body = rows if existing.get("values") else [SHEET_HEADER] + rows
    sheets.values().append(spreadsheetId=GOOGLE_SHEET_ID, range=f"'{GOOGLE_HISTORY_TAB}'!A1",
                           valueInputOption="USER_ENTERED", insertDataOption="INSERT_ROWS",
                           body={"values": body}).execute()
    log("[SHEET] Creatives + History updated.")


def script_block(n: int, s: dict[str, Any]) -> str:
    sc = s.get("script") or {}
    if not sc.get("script"):
        return f"SCRIPT {n}: {s['story']}\nGemini could not write this script today ({s.get('rule', '')}).\n\n"
    refs = [f"{a['site']}: {a['url']}" for a in s["articles"][:8]] + s.get("sources", [])
    ref_lines = "\n".join(f"  - {u}" for u in refs[:12])
    notes = f"Editor notes (below 10/10): {sc['notes']}\n" if sc.get("score", 0) < 10 and sc.get("notes") else ""
    return (f"SCRIPT {n}: {sc.get('title', '')}  ({len(sc['script'])} chars)  SCORE {sc.get('score', 0):g}/10\n\n"
            f"{sc['script'].strip()}\n\n"
            f"Keywords: {', '.join(sc.get('keywords', []))}\n"
            f"Why this story: {s.get('why', '')} | {s.get('rule', '')}\n"
            f"{notes}"
            f"References (to check, not to read out):\n{ref_lines}\n\n")


def write_doc(creds, block: str) -> None:
    """Wipe the whole Doc, then write only today's scripts (old days stay in the Sheet's History tab)."""
    docs = build("docs", "v1", credentials=creds).documents()
    end = docs.get(documentId=GOOGLE_DOC_ID).execute()["body"]["content"][-1]["endIndex"]
    if end > 2:
        docs.batchUpdate(documentId=GOOGLE_DOC_ID, body={"requests": [
            {"deleteContentRange": {"range": {"startIndex": 1, "endIndex": end - 1}}}]}).execute()
    docs.batchUpdate(documentId=GOOGLE_DOC_ID, body={"requests": [
        {"insertText": {"location": {"index": 1}, "text": block}}]}).execute()
    log("[DOC] today's scripts written")


def send_email(block: str, subject_bits: list[str]) -> None:
    today = NOW_IST.strftime("%d %b %Y")
    body = escape(block).replace("\n", "<br/>")
    html = (f"<div style='font-family:Arial;line-height:1.55;color:#111;max-width:720px'>"
            f"<h2>Dhairyam.tech — tech news scripts for {today}</h2>{body}"
            f"<hr/><p><a href='{DOC_URL}'>Open in Doc</a> · <a href='{SHEET_URL}'>Sources (Sheet)</a></p></div>")
    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Dhairyam.tech news {today}: " + " | ".join(b[:55] for b in subject_bits)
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
    creds = safe(google_creds)
    used = recent_script_titles(creds)
    log(f"[HISTORY] {len(used)} recent topics to avoid")

    stories = safe(pick_stories, used, default=[]) or []
    # the 3 stories are researched and written AT THE SAME TIME (was one after another: ~3x slower)
    for n, s in enumerate(stories, 1):
        log(f"[SCRIPT {n}] {s['story']}")
    with ThreadPoolExecutor(max_workers=max(1, len(stories))) as pool:
        list(pool.map(lambda st: safe(research_and_write, st), stories))
    for s in stories:
        s.setdefault("script", {})
        s.setdefault("rule", f"hook {s['hook']:.0f}/10, {s['sites']} sites")

    block = (f"DATE: {NOW_IST.strftime('%d %b %Y — %I:%M %p IST')}\n"
             f"TECH NEWS ONLY — top {len(stories)} stories by hook power + number of sites\n"
             f"==================================================\n\n")
    block += "==================================================\n\n".join(script_block(n, s) for n, s in enumerate(stories, 1))
    if not stories:
        block += "No tech story found today (all news feeds empty or Gemini failed). Check the Actions log.\n"
    print("\n" + block)
    if DRY_RUN or not creds:
        log("[DRY RUN] no Sheet / Doc / email")
        return
    safe(update_sheet, creds, sheet_rows(stories))
    safe(write_doc, creds, block)
    safe(send_email, block, [(s.get("script") or {}).get("title") or s["story"] for s in stories] or ["no story"])
    log("[DONE]")


if __name__ == "__main__":
    main()
