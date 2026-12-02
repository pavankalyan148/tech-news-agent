#!/usr/bin/env python3
"""
Canada-India Daily Agent — runs once a day on GitHub Actions (scripts by ~6 PM IST).

Every day it collects the last 24 h of:
  1. Canada-India relations + Canada immigration news (IRCC, Express Entry, PGWP, study
     permits, PR, work permits, visas) and any MAJOR news that affects Indians living
     overseas (US / UK / Gulf / Australia visas, deportations, safety, remittances...).
  2. YouTube videos on these topics (YouTube Data API), ranked by views per hour.
  3. Canada JOBS from Job Bank (official RSS): LMIA / open-to-abroad postings for Indians in India,
     and postings open to people already in Canada on a PGWP, PR or work permit. IT + non-IT,
     freshers first. Each posting page is checked for "who can apply" and LMIA status.

Then it writes 4 scripts (Telugu in English letters), each in a DIFFERENT format copied from one of
kranthi.in.canada's most-viewed educational reels (VIRAL_PATTERNS A-H) (user rules 2026-12-02):
  Script 1 = ONE FAMOUS company trending on the internet, hiring in Canada + India (Nvidia, Salesforce...)
             from its official careers site (FAMOUS; TREND_COMPANY forces one; no repeat for 21 days) - D
  Script 2 = Job Bank jobs, ONE THEME per day (JOB_THEMES: Healthcare, IT, Caregiver, Trades, Drivers...) - E / G
  Script 3 = Top 10-100 companies actively hiring for tech jobs in Canada (official boards, counted today) - C
  Script 4 = the day's biggest immigration / overseas story (evergreen official-page explainer if none) - A/H/B/F/G

OUTPUT: Google Doc (today's 5 scripts, then every story + job with links) and
a Gmail summary. Uses the same secrets as the tech-news agent, plus CANADA_DOC_ID.
"""

import html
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
# SECRETS / SETTINGS
# =============================================================================
YOUTUBE_API_KEY = os.environ["YOUTUBE_API_KEY"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
GOOGLE_SERVICE_ACCOUNT_JSON = os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]
GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS") or ""
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD") or ""
RECIPIENT_EMAIL = os.getenv("CANADA_RECIPIENT_EMAIL") or os.getenv("RECIPIENT_EMAIL") or GMAIL_ADDRESS
CANADA_DOC_ID = os.getenv("CANADA_DOC_ID") or "1aTDnISq8XeSXbh8_8TLujVDsIFCH8sBbx8yFad-lMfo"
DOC_URL = f"https://docs.google.com/document/d/{CANADA_DOC_ID}/edit"
HOURS = int(os.getenv("CANADA_HOURS") or 24)

IST = timezone(timedelta(hours=5, minutes=30))
NOW_UTC = datetime.now(timezone.utc)
NOW_IST = NOW_UTC.astimezone(IST)
TODAY = NOW_IST.strftime("%d %b %Y")

NEWS_QUERIES = [
    "Canada India relations",
    "Canada immigration",
    "IRCC new rules",
    "Express Entry draw",
    "PGWP OR \"post-graduation work permit\"",
    "Canada study permit Indian students",
    "Canada PR OR \"permanent residence\" Canada",
    "Canada work permit OR LMIA",
    "Canada jobs Indians OR \"hiring in Canada\"",
    "Indian students abroad OR NRI news",
    "H-1B OR US visa Indians",
    "UK visa OR Australia visa Indians",
    "Indians in Gulf OR UAE visa rules",
    "deported Indians OR Indian diaspora",
    "hiring in Canada 2026 OR \"is hiring\" Canada",
    "mass hiring freshers OR \"off campus drive\" 2026",
    "Canada job fair OR \"international recruitment\" Canada",
    "Canada nurses LMIA OR healthcare workers Canada recruitment",
    "Canada new PR pathway OR provincial nominee draw",
    "Cognizant OR Infosys OR TCS OR Wipro OR Accenture OR Deloitte OR Capgemini hiring Canada",
    "Concentrix OR Teleperformance OR Amazon OR Walmart hiring freshers any graduate",
    "Google OR Microsoft OR Shopify OR RBC OR TD Bank hiring Canada",
    "Canada startups hiring OR Global Hypergrowth Project",
    "IRCC immigration levels plan OR PR targets",
]
# region = (hl, gl, ceid)  India + Canada editions so both sides of the story are covered
NEWS_REGIONS = [("en-IN", "IN", "IN:en"), ("en-CA", "CA", "CA:en")]
OFFICIAL_FEEDS = [
    ("IRCC news (canada.ca)",
     "https://api.io.canada.ca/io-server/gc/news/en/v2?dept=departmentofcitizenshipandimmigration"
     "&sort=publishedDate&orderBy=desc&pick=30&format=atom"),
]
YT_QUERIES = [
    "Canada immigration news",
    "Canada jobs for Indians",
    "Express Entry draw",
    "PGWP Canada update",
    "Canada India news",
    "Canada telugu",
    "Canada jobs telugu",
    "companies hiring in Canada",
]


def log(msg: str) -> None:
    print(f"[{datetime.now(IST).strftime('%H:%M:%S')}] {msg}", flush=True)


def safe(fn, *args, default=None):
    try:
        return fn(*args)
    except Exception as exc:
        log(f"[ERROR] {fn.__name__}: {exc}")
        return default


# =============================================================================
# GEMINI
# =============================================================================
gemini_client = genai.Client(api_key=GEMINI_API_KEY)


def discover_models() -> list[str]:
    preferred = [m.strip() for m in (os.getenv("GEMINI_MODELS") or "").split(",") if m.strip()]
    found: list[str] = []
    try:
        for m in gemini_client.models.list():
            name = (m.name or "").replace("models/", "")
            actions = getattr(m, "supported_actions", None) or []
            if actions and "generateContent" not in actions:
                continue
            low = name.lower()
            if any(b in low for b in ("image", "tts", "live", "embed", "audio", "vision", "robotics", "nano")):
                continue
            if "gemini" in low and ("flash" in low or "pro" in low):
                found.append(name)
    except Exception as exc:
        log(f"[GEMINI WARN] list models: {exc}")

    def rank(n: str) -> tuple:
        nums = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)", n)[:1]] or [0.0]
        return (nums[0], "flash" in n and "lite" not in n, "preview" not in n and "exp" not in n)

    found.sort(key=rank, reverse=True)
    models = list(dict.fromkeys(preferred + found[:6] + ["gemini-flash-latest", "gemini-2.5-flash", "gemini-2.5-pro"]))
    log(f"[GEMINI] model order: {models}")
    return models


MODELS = discover_models()


def gemini(prompt: str, want_json: bool = True, search: bool = False) -> Any:
    last: Exception | None = None
    for model in (MODELS[:3] if search else MODELS):
        for attempt in range(2):
            try:
                cfg: dict[str, Any] = {}
                if search:
                    cfg["tools"] = [{"google_search": {}}]
                elif want_json:
                    cfg["response_mime_type"] = "application/json"
                text = (gemini_client.models.generate_content(model=model, contents=prompt, config=cfg).text or "").strip()
                if not want_json:
                    return text
                text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
                if search:  # search mode cannot force JSON: pull the first {...} or [...] block
                    m = re.search(r"(\{.*\}|\[.*\])", text, flags=re.S)
                    text = m.group(1) if m else text
                return json.loads(text)
            except Exception as exc:
                last = exc
                log(f"[GEMINI WARN] {model} try {attempt + 1}: {str(exc)[:160]}")
                if any(c in str(exc) for c in ("429", "404", "RESOURCE_EXHAUSTED", "NOT_FOUND")):
                    break  # quota / missing model: go to the next model at once
                time.sleep(4)
    raise RuntimeError(f"All Gemini models failed: {last}")


# =============================================================================
# 1. NEWS (Google News RSS, India + Canada editions, + IRCC official feed)
# =============================================================================
def hours_ago(dt: datetime) -> float:
    return round((NOW_UTC - dt).total_seconds() / 3600, 1)


def collect_news() -> list[dict[str, Any]]:
    cutoff = NOW_UTC - timedelta(hours=HOURS)
    feeds = list(OFFICIAL_FEEDS)
    for q in NEWS_QUERIES:
        enc = requests.utils.quote(f"{q} when:{HOURS}h")
        for hl, gl, ceid in NEWS_REGIONS:
            feeds.append((f"Google News {gl}: {q}", f"https://news.google.com/rss/search?q={enc}&hl={hl}&gl={gl}&ceid={ceid}"))

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name, url in feeds:
        try:
            for e in feedparser.parse(url).entries[:20]:
                pp = e.get("published_parsed") or e.get("updated_parsed")
                if not pp:
                    continue
                pub = datetime(*pp[:6], tzinfo=timezone.utc)
                if pub < cutoff:
                    continue
                title = re.sub(r"\s+-\s+[^-]+$", "", (e.get("title") or "").strip())  # drop " - Outlet"
                key = title.lower()[:90]
                if not title or key in seen:
                    continue
                seen.add(key)
                outlet = (e.get("source") or {}).get("title") or name
                items.append({"id": f"n{len(items)}", "outlet": outlet, "title": title,
                              "url": (e.get("link") or "").strip(), "hours_ago": hours_ago(pub)})
        except Exception as exc:
            log(f"[RSS WARN] {name}: {exc}")
    log(f"[NEWS] {len(items)} headlines in the last {HOURS} h")
    return items


# =============================================================================
# 2. YOUTUBE (last 24 h, ranked by views per hour)
# =============================================================================
def yt_get(endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
    r = requests.get(f"https://www.googleapis.com/youtube/v3/{endpoint}", params={**params, "key": YOUTUBE_API_KEY}, timeout=20)
    data = r.json()
    if "error" in data:
        raise RuntimeError(data["error"].get("message", "YouTube API error"))
    return data


def collect_youtube() -> list[dict[str, Any]]:
    after = (NOW_UTC - timedelta(hours=HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ids: list[str] = []
    for q in YT_QUERIES:
        try:
            data = yt_get("search", {"part": "id", "q": q, "type": "video", "order": "viewCount",
                                     "publishedAfter": after, "maxResults": 15, "regionCode": "IN"})
            ids += [i["id"]["videoId"] for i in data.get("items", []) if i.get("id", {}).get("videoId")]
        except Exception as exc:
            log(f"[YT WARN] {q}: {exc}")
    ids = list(dict.fromkeys(ids))
    videos: list[dict[str, Any]] = []
    for i in range(0, len(ids), 50):
        try:
            data = yt_get("videos", {"part": "snippet,statistics", "id": ",".join(ids[i:i + 50])})
        except Exception as exc:
            log(f"[YT WARN] videos: {exc}")
            continue
        for v in data.get("items", []):
            sn, st = v["snippet"], v.get("statistics", {})
            pub = datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00"))
            h = max(hours_ago(pub), 0.5)
            views = int(st.get("viewCount", 0))
            videos.append({"id": f"y{len(videos)}", "title": sn["title"], "channel": sn["channelTitle"],
                           "views": views, "comments": int(st.get("commentCount", 0)), "hours_ago": h,
                           "views_per_hour": int(views / h), "description": (sn.get("description") or "")[:300],
                           "url": f"https://www.youtube.com/watch?v={v['id']}"})
    videos.sort(key=lambda v: v["views_per_hour"], reverse=True)
    log(f"[YT] {len(videos)} videos")
    return videos[:40]


# =============================================================================
# 3. PICK THE STORIES (Gemini clusters headlines + videos, scores /10)
# =============================================================================
# Her most-viewed reels (checked 2026-11-27). Every daily topic must fit one of these.
PATTERNS = """P1 TOP-N COMPANIES LIST (125K views): "Top 30 companies hiring in Canada" + comment for the sheet.
P2 BIG COMPANY HIRING CANADA + INDIA (123K): Cognizant / Infosys / Deloitte / Amazon - Canada roles for WP/PR
   + India roles for freshers, cities, pay, process.
P3 FRESHERS MASS HIRING, ANY GRADUATE (88K): Concentrix-type BPO / CX / support, Canada (WP/PR) + India, 2022-2026 batches.
P4 BULK LIST FOR ONE ROLE (61K): "200+ companies hiring Data / Business Analysts" (careers pages, not LinkedIn).
P5 PR BIG UPDATE (30K): IRCC levels plan, TR-to-PR slots, new PR pathway, big draws, budget.
P6 STARTUPS / LMIA-EXEMPT (25K): "60+ Canada startups, 500+ roles, 8 need no LMIA (Global Hypergrowth)".
P7 JOB-SEARCH HACK (23K): Job Bank LMIA filter, hidden job sites, Google ATS search.
P8 HEALTHCARE / TRADES INTERNATIONAL RECRUITMENT WITH LMIA (19K): nurses, PSW, Alberta Health Services.
P9 JOB FAIRS / BIG WAREHOUSE HIRING (15K): "39 job fairs in Canada", "Amazon Canada 9,000 jobs $24/h"."""


def rank_stories(news: list[dict[str, Any]], videos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not news and not videos:
        return []
    slim_news = [{k: n[k] for k in ("id", "outlet", "title", "hours_ago")} for n in news[:250]]
    slim_yt = [{k: v[k] for k in ("id", "title", "channel", "views", "views_per_hour", "hours_ago")} for v in videos]
    prompt = f"""Today is {TODAY}. You pick stories for an Instagram/YouTube page for INDIANS who live in
Canada or want to move abroad (students, workers, PGWP/PR holders, their families in India).

Group these headlines and YouTube videos (last {HOURS} h) into STORIES (same event = one story).
Keep only stories about: Canada-India relations, Canada immigration/visa/PR/PGWP/study permit/work
permit rules, Express Entry or PNP draws, Canada jobs/hiring, OR major news that affects Indians living
overseas (any country: visa rules, deportations, safety, taxes, remittances, students). Drop everything else.

Map each story to ONE of her proven reel patterns (or "none"):
{PATTERNS}
Stories that fit no pattern (e.g. US-only visa news) get pattern "none" and score at most 5,
unless it directly changes things for Indians in Canada.

Score each story:
- impact (0-4): how many Indians abroad / wanting to go abroad it changes things for, and how much.
  Give the top marks to what wins on the kranthi.in.canada page: a big company hiring in Canada (+ India
  freshers), mass / any-graduate hiring, top-N companies hiring, healthcare recruitment with LMIA, new PR
  pathways / big PR news, job fairs.
- buzz (0-3): number of outlets + YouTube views per hour
- fresh (0-2): newer = higher
- clarity (0-1): can be explained in a 60 s reel
score = sum (out of 10); then add +1 for P1-P3 and +0.5 for P4-P6 (max 10).

HEADLINES: {json.dumps(slim_news, ensure_ascii=False)}
YOUTUBE: {json.dumps(slim_yt, ensure_ascii=False)}

Return JSON list, best first, max 8:
[{{"headline": "short story headline", "category": "immigration|relations|overseas|jobs", "pattern": "P2",
"what_happened": "2 lines", "why_it_matters": "1 line for Indians abroad", "score": 8.5,
"news_ids": ["n1", ...], "yt_ids": ["y1", ...]}}]"""
    stories = gemini(prompt)
    by_id = {x["id"]: x for x in news + videos}
    for s in stories:
        s["links"] = [by_id[i]["url"] for i in s.get("news_ids", []) + s.get("yt_ids", []) if i in by_id][:6]
        s["refs"] = ([f"{by_id[i]['outlet']}: {by_id[i]['title']}" for i in s.get("news_ids", []) if i in by_id][:5]
                     + [f"YouTube ({by_id[i]['channel']}, {by_id[i]['views']:,} views): {by_id[i]['url']}"
                        for i in s.get("yt_ids", []) if i in by_id][:3])
        s["outlets"] = sorted({by_id[i]["outlet"] for i in s.get("news_ids", []) if i in by_id})
        s["yt"] = [by_id[i] for i in s.get("yt_ids", []) if i in by_id]
    stories.sort(key=lambda s: (s.get("pattern", "none") != "none", float(s.get("score", 0))), reverse=True)
    log(f"[RANK] {len(stories)} stories")
    return stories


# =============================================================================
# 4. JOBS (Job Bank Canada official RSS + each posting page; real postings only)
# =============================================================================
JOB_SEARCHES = [  # (search words, IT or Non-IT)
    ("software developer", "IT"), ("programmer", "IT"), ("data analyst", "IT"), ("web developer", "IT"),
    ("IT support", "IT"), ("QA tester", "IT"), ("cloud engineer", "IT"), ("database", "IT"),
    ("truck driver", "Non-IT"), ("cook", "Non-IT"), ("food service supervisor", "Non-IT"),
    ("home child care", "Non-IT"), ("personal support worker", "Non-IT"), ("registered nurse", "Non-IT"),
    ("welder", "Non-IT"), ("electrician", "Non-IT"), ("carpenter", "Non-IT"), ("warehouse", "Non-IT"),
    ("retail supervisor", "Non-IT"), ("accounting", "Non-IT"), ("administrative assistant", "Non-IT"),
    ("farm worker", "Non-IT"), ("construction", "Non-IT"), ("customer service", "Non-IT"),
]
UA = {"User-Agent": "Mozilla/5.0 (compatible; daily-jobs-digest)"}


def jobbank_feed(words: str, kind: str, days: int = 2) -> list[dict[str, Any]]:
    q = requests.utils.quote(words)
    url = f"https://www.jobbank.gc.ca/jobsearch/feed/jobSearchRSSfeed?searchstring={q}&fage={days}&sort=D"
    out = []
    for e in feedparser.parse(requests.get(url, headers=UA, timeout=20).content).entries[:12]:
        summ = re.sub(r"<[^>]+>", " | ", e.get("summary", ""))

        def field(k: str) -> str:
            m = re.search(k + r":\s*\|?\s*([^|]+)", summ)
            return m.group(1).strip() if m else ""

        out.append({"role": e.get("title", "").strip(), "link": e.get("link", ""), "it_or_non_it": kind,
                    "location": field("Location"), "company": field("Employer"), "salary": field("Salary")})
    return out


def jobbank_details(job: dict[str, Any]) -> None:
    raw = requests.get(job["link"], headers=UA, timeout=20).text
    raw = re.sub(r"(?is)<script.*?</script>|<style.*?</style>", " ", raw)  # the JS holds both LMIA texts
    t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw))
    low = t.lower()
    job["lmia"] = ("approved" if "has an approved labour market impact assessment" in low
                   else "requested" if "applied for a labour market impact assessment" in low else "")
    job["open_to_abroad"] = "with or without a valid canadian work permit" in low
    external = 'id="externaljoblink"' in raw.lower() and "who can apply for this job" not in low
    job["work_permit_ok"] = ("temporary resident of canada with a valid work permit" in low or job["open_to_abroad"]
                             or external)  # external postings: anyone allowed to work in Canada
    m = re.search(r"Experience:?\s+(.{3,45}?)(?=\s+(?:Employment|On site|On the road|Work|Hybrid|Remote|Education|Tasks|Screening|Location)|\.)", t)
    exp = m.group(1).strip() if m else ""
    job["experience"] = exp
    m = re.search(r"(\d+)\s+vacanc", t)
    job["vacancies"] = int(m.group(1)) if m else 1
    m = re.search(r"Education:\s*(.{3,80}?)(?:\.|\s+(?:Experience|Work setting|Tasks|Certificates|Screening))", t)
    job["education"] = m.group(1).strip() if m else ""
    m = re.search(r"Certificates, licences, memberships, and courses\s*:\s*(.{3,250}?)\.?\s+(?:Experience:|Employment|Work setting|Tasks|Screening|Health benefits|Location)", t)
    if not m:
        m = re.search(r"Credentials Certificates, licences, memberships, and courses\s+(.{3,200}?)\s+(?:Additional information|"
                      r"Experience and specialization|Personal suitability|Who can apply|Work conditions|Security and safety|"
                      r"Transportation|Health benefits|Financial benefits|Other benefits)", t)
    job["credentials"] = m.group(1).strip() if m else ""
    job["housing"] = "on-site housing" in low
    m = re.search(r"([\d.]+)\s+hours per week", t)
    job["hours"] = float(m.group(1)) if m else 40.0
    job["employer_is_person"] = not re.search(
        r"(?i)\b(inc|ltd|lt[ée]e|corp|corporation|limited|llc|llp|co|company|group|services|health|lodge|restaurant|"
        r"hotel|authority|centre|center|school|farms?|foods?|transport|logistics|express|motors|clinic|care|homes?|"
        r"society|association|church|university|college|bakery|cafe|systems|solutions|technologies|enterprises|"
        r"industries|construction|manor|villa|residence|hospital|pharmacy|market|store)\b", job.get("company", ""))
    job["level"] = ("Fresher" if re.search(r"(?i)will train|no experience|less than 7 months|experience an asset", exp)
                    else "Experienced" if exp else "")
    if job["open_to_abroad"] or job["lmia"]:
        parts = []
        if job["open_to_abroad"]:
            parts.append("Anyone (no Canadian work permit needed)")
        if job["lmia"]:
            parts.append(f"LMIA {job['lmia']} (employer can hire foreign workers)")
        job["who_can_apply"] = "; ".join(parts)
    elif external:
        job["who_can_apply"] = "Anyone allowed to work in Canada (PGWP / work permit / PR); check the posting"
    elif job["work_permit_ok"]:
        job["who_can_apply"] = "Citizens, PR and work-permit holders (PGWP / open work permit)"
    else:
        job["who_can_apply"] = "Citizens / PR only"


def collect_jobs_window(days: int, searches: list[tuple[str, str]] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Returns (jobs open to Indians in India, jobs for PGWP / PR / work-permit holders)."""
    seen: set[str] = set()
    pool: list[dict[str, Any]] = []
    for words, kind in (searches or JOB_SEARCHES):
        try:
            for j in jobbank_feed(words, kind, days):
                key = f"{j['company']}|{j['role']}|{j['location']}".lower()
                if j["link"] and key not in seen:
                    seen.add(key)
                    pool.append(j)
        except Exception as exc:
            log(f"[JOBS WARN] feed {words}: {exc}")
    log(f"[JOBS] {len(pool)} Job Bank postings (posted in the last {days} days, still open)")
    for j in pool:
        j["posted_window"] = f"posted in last {days} days"
    per_role: dict[str, int] = {}
    checked = []
    for j in pool:  # check each posting page (capped: polite and fast)
        key = j["role"].lower()
        if per_role.get(key, 0) >= 3 or len(checked) >= 120:
            continue
        try:
            jobbank_details(j)
            checked.append(j)
            per_role[key] = per_role.get(key, 0) + 1
            time.sleep(0.3)
        except Exception as exc:
            log(f"[JOBS WARN] {j['link']}: {exc}")
    abroad = [j for j in checked if j["open_to_abroad"] or j["lmia"]]
    in_canada = [j for j in checked if j["work_permit_ok"] and j not in abroad]

    def pick(jobs: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
        def fresh_first(lst):
            return sorted(lst, key=lambda j: j.get("level") != "Fresher")
        a = fresh_first([j for j in jobs if j["it_or_non_it"] == "IT"])
        b = fresh_first([j for j in jobs if j["it_or_non_it"] != "IT"])
        out = []
        while len(out) < n and (a or b):  # mix IT and non-IT
            if a:
                out.append(a.pop(0))
            if b and len(out) < n:
                out.append(b.pop(0))
        return out

    abroad, in_canada = pick(abroad, 10), pick(in_canada, 10)
    log(f"[JOBS] {days}d: open to Indians abroad (LMIA / no permit needed): {len(abroad)} | PGWP/PR/work permit: {len(in_canada)}")
    return abroad, in_canada


def collect_jobs(searches: list[tuple[str, str]] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Newest first (2 days). Too few? Widen to postings from the last 14 days: Job Bank only lists
    postings that are still open, so these can still be applied to today and after."""
    abroad, in_canada = collect_jobs_window(2, searches)
    if len(abroad) < 4 or len(in_canada) < 4:
        more_abroad, more_canada = collect_jobs_window(14, searches)
        have = {j["link"] for j in abroad + in_canada}
        abroad += [j for j in more_abroad if j["link"] not in have][:10 - len(abroad)]
        in_canada += [j for j in more_canada if j["link"] not in have][:10 - len(in_canada)]
    return abroad, in_canada


# =============================================================================
# 4b. ONE COMPANY HIRING FOR IT ROLES (official career-site APIs)
# =============================================================================
IT_WORDS = re.compile(r"(?i)engineer|developer|software|data|cloud|devops|\bqa\b|test|analyst|security|\bsre\b|"
                      r"machine learning|\bml\b|\bai\b|\bit\b|architect|programmer|full.?stack|backend|frontend|mobile")
CA_CITIES = ("canada", "toronto", "vancouver", "montreal", "ottawa", "calgary", "waterloo", "edmonton", "burnaby",
             "oakville", "mississauga", "halifax", "winnipeg", ", on", ", bc", ", ab", ", qc")
# Official job boards with Canada IT roles (checked 2026-11-27). Add more any time: "Name": "board-slug".
GREENHOUSE = {"Okta": "okta", "Affirm": "affirm", "Lyft": "lyft", "Stripe": "stripe", "GitLab": "gitlab",
              "Databricks": "databricks", "Samsara": "samsara", "Instacart": "instacart", "Robinhood": "robinhood",
              "AlayaCare": "alayacare", "Brex": "brex", "Pinterest": "pinterest", "Geotab": "geotab", "Faire": "faire",
              "D2L": "d2l", "Dropbox": "dropbox", "Reddit": "reddit", "Coinbase": "coinbase", "Hootsuite": "hootsuite"}
ASHBY = {"1Password": "1password", "Cohere": "cohere", "Wealthsimple": "wealthsimple", "Hopper": "hopper",
         "Jobber": "jobber", "Benevity": "benevity", "Trulioo": "trulioo", "Snowflake": "snowflake",
         "OpenAI": "openai", "Float": "float"}
LEVER = {"Fullscript": "fullscript"}
# Companies already done (by us or by her reels). The agent adds each day's pick and never repeats one.
USED_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "canada_used_companies.json")
COMPANY_DAYS = int(os.getenv("COMPANY_DAYS") or 14)


def _recent(dt: datetime | None) -> bool:
    return dt is not None and (NOW_UTC - dt) <= timedelta(days=COMPANY_DAYS)


def _is_canada(loc: str) -> bool:
    low = f" {loc.lower()}"
    return any(c in low for c in CA_CITIES)


def amazon_jobs(country: str, extra: dict[str, str] | None = None) -> list[dict[str, Any]]:
    params = {"normalized_country_code[]": country, "category[]": "software-development",
              "result_limit": "50", "sort": "recent", **(extra or {})}
    data = requests.get("https://www.amazon.jobs/en/search.json", params=params, headers=UA, timeout=25).json()
    out = []
    for j in data.get("jobs", []):
        try:
            dt = datetime.strptime(re.sub(r"\s+", " ", j["posted_date"]), "%B %d, %Y").replace(tzinfo=timezone.utc)
        except Exception:
            dt = None
        if _recent(dt):
            out.append({"role": j["title"], "location": j["location"], "posted": dt.strftime("%d %b"),
                        "link": "https://www.amazon.jobs" + j["job_path"],
                        "text": _plain(" ".join(j.get(k, "") or "" for k in (
                            "description", "basic_qualifications", "preferred_qualifications")))})
    return out


def greenhouse_jobs(slug: str) -> list[dict[str, Any]]:
    data = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", headers=UA, timeout=40).json()
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        dt = datetime.fromisoformat(j["updated_at"]) if j.get("updated_at") else None
        if _is_canada(loc) and IT_WORDS.search(j.get("title", "")) and _recent(dt):
            out.append({"role": j["title"], "location": loc, "posted": dt.strftime("%d %b"), "link": j["absolute_url"],
                        "text": _plain(html.unescape(j.get("content", "")))})
    return out


def lever_jobs(slug: str) -> list[dict[str, Any]]:
    data = requests.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", headers=UA, timeout=25).json()
    out = []
    for j in data if isinstance(data, list) else []:
        loc = (j.get("categories") or {}).get("location", "") or ""
        dt = datetime.fromtimestamp(j["createdAt"] / 1000, tz=timezone.utc) if j.get("createdAt") else None
        if _is_canada(loc) and IT_WORDS.search(j.get("text", "")) and _recent(dt):
            sal = j.get("salaryRange") or {}
            pay = f" ${sal.get('min'):,} - ${sal.get('max'):,} {sal.get('currency', '')}" if sal.get("min") else ""
            out.append({"role": j["text"], "location": loc, "posted": dt.strftime("%d %b"), "link": j["hostedUrl"],
                        "text": _plain(j.get("descriptionPlain", "") + " " + " ".join(
                            x.get("content", "") for x in j.get("lists", [])) + " " + j.get("additionalPlain", "")) + pay})
    return out


def load_used() -> list[dict[str, str]]:
    try:
        return json.load(open(USED_FILE, encoding="utf-8")).get("used", [])
    except Exception:
        return []


def save_used(used: list[dict[str, str]]) -> None:
    with open(USED_FILE, "w", encoding="utf-8") as f:
        json.dump({"used": used}, f, indent=1, ensure_ascii=False)


def ashby_jobs(slug: str) -> list[dict[str, Any]]:
    data = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true",
                        headers=UA, timeout=40).json()
    out = []
    for j in data.get("jobs", []):
        loc = j.get("location", "") + " " + str((j.get("address") or {}).get("postalAddress", {}).get("addressCountry", ""))
        dt = datetime.fromisoformat(j["publishedAt"]) if j.get("publishedAt") else None
        if _is_canada(loc) and IT_WORDS.search(j.get("title", "")) and _recent(dt):
            comp = (j.get("compensation") or {}).get("compensationTierSummary", "") or ""
            out.append({"role": j["title"], "location": j.get("location", ""), "posted": dt.strftime("%d %b"),
                        "link": j["jobUrl"], "remote": j.get("isRemote"), "workplace": j.get("workplaceType", ""),
                        "text": _plain(j.get("descriptionPlain", "")) + " " + comp})
    return out


def _plain(x: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", x or ""))).strip()


# =============================================================================
# 4c. SCRIPT 1: ONE FAMOUS COMPANY THAT IS TRENDING ON THE INTERNET, hiring in Canada + India
# =============================================================================
IN_CITIES = ("india", "bengaluru", "bangalore", "hyderabad", "pune", "chennai", "gurgaon", "gurugram", "noida",
             "mumbai", "new delhi", "delhi", "kolkata", "ahmedabad", "kochi", "trivandrum", "coimbatore")


def _is_india(loc: str) -> bool:
    low = loc.lower()
    return any(c in low for c in IN_CITIES)


def _wd_post(base: str, body: dict[str, Any]) -> dict[str, Any]:
    for wait in (0, 8):
        time.sleep(wait)
        r = requests.post(base + "/jobs", json=body, headers={**UA, "Content-Type": "application/json",
                                                               "Accept": "application/json"}, timeout=30)
        if r.status_code == 200:
            return r.json()
    raise RuntimeError(f"Workday {r.status_code}")


def _wd_get(url: str) -> dict[str, Any]:
    for wait in (0, 5, 12):
        time.sleep(wait)
        r = requests.get(url, headers={**UA, "Accept": "application/json"}, timeout=30)
        if r.status_code == 200:
            return r.json()
    raise RuntimeError(f"Workday {r.status_code}")


def workday_jobs(host: str, tenant: str, site: str, where: str, max_detail: int = 25) -> list[dict[str, Any]]:
    """Official Workday career site. where = 'canada' or 'india'. Every posting page is opened to confirm the
    location and read the date + description (pay range is in the description for Canada roles)."""
    base = f"https://{host}/wday/cxs/{tenant}/{site}"
    check = _is_canada if where == "canada" else _is_india
    words = ["Canada"] if where == "canada" else ["India"]
    posts: list[dict[str, Any]] = []
    for w in words:
        for off in (0, 20):
            d = _wd_post(base, {"appliedFacets": {}, "limit": 20, "offset": off, "searchText": w})
            posts += d.get("jobPostings", [])
            if len(d.get("jobPostings", [])) < 20:
                break
    out, seen = [], set()
    for p in posts:
        if len(out) >= max_detail or p.get("externalPath") in seen:
            continue
        seen.add(p.get("externalPath"))
        try:
            x = _wd_get(base + p["externalPath"]).get("jobPostingInfo", {})
            time.sleep(0.6)
        except Exception as exc:
            log(f"[WORKDAY WARN] {p.get('title')}: {exc}")
            continue
        locs = [x.get("location", "")] + list(x.get("additionalLocations") or [])
        mine = [l for l in locs if check(l)]
        if not mine:
            continue
        try:
            dt = datetime.fromisoformat(x["startDate"]).replace(tzinfo=timezone.utc)
        except Exception:
            dt = None
        if dt and (NOW_UTC - dt) > timedelta(days=60):
            continue
        out.append({"role": x.get("title", p.get("title", "")), "location": " / ".join(mine),
                    "posted": dt.strftime("%d %b") if dt else p.get("postedOn", ""),
                    "link": x.get("externalUrl") or f"https://{host}/{site}{p['externalPath']}",
                    "text": _plain(x.get("jobDescription", ""))})
    return out


def eightfold_jobs(host: str, domain: str, where: str, max_detail: int = 25, max_list: int = 300) -> list[dict[str, Any]]:
    """Official Eightfold careers site (e.g. jobs.nvidia.com). Workday blocks servers, this one does not."""
    hdr = {"User-Agent": BROWSER_UA["User-Agent"], "Accept": "application/json"}
    loc = "Canada" if where == "canada" else "India"
    check = _is_canada if where == "canada" else _is_india
    out: list[dict[str, Any]] = []
    for start in range(0, max_list, 10):
        d = requests.get(f"https://{host}/api/pcsx/search", headers=hdr, timeout=30,
                         params={"domain": domain, "query": "", "location": loc, "start": start,
                                 "sort_by": "timestamp"}).json().get("data", {})
        pos = d.get("positions", [])
        for p in pos:
            locs = [l for l in p.get("locations", []) if check(l)]
            if not locs or len(out) >= max_list:
                continue
            dt = datetime.fromtimestamp(p.get("postedTs") or p.get("creationTs") or 0, tz=timezone.utc)
            if (NOW_UTC - dt) > timedelta(days=60):
                continue
            text = ""
            if len(out) < max_detail:
                try:
                    x = requests.get(f"https://{host}/api/pcsx/position_details", headers=hdr, timeout=30,
                                     params={"position_id": p["id"], "domain": domain, "hl": "en"}).json().get("data", {})
                    text = _plain(x.get("jobDescription", ""))
                    time.sleep(0.3)
                except Exception as exc:
                    log(f"[EIGHTFOLD WARN] {p.get('name')}: {exc}")
            out.append({"role": p.get("name", ""), "location": " / ".join(locs), "posted": dt.strftime("%d %b"),
                        "link": f"https://{host}{p.get('positionUrl', '')}", "text": text,
                        "workplace": p.get("workLocationOption", "")})
        if len(pos) < 10 or len(out) >= max_list:
            break
    return out


def greenhouse_where(slug: str, where: str) -> list[dict[str, Any]]:
    data = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", headers=UA, timeout=40).json()
    check = _is_canada if where == "canada" else _is_india
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        dt = datetime.fromisoformat(j["updated_at"]) if j.get("updated_at") else None
        if check(loc) and dt and (NOW_UTC - dt) <= timedelta(days=45):
            out.append({"role": j["title"], "location": loc, "posted": dt.strftime("%d %b"), "link": j["absolute_url"],
                        "text": _plain(html.unescape(j.get("content", "")))})
    return out


def ashby_where(slug: str, where: str) -> list[dict[str, Any]]:
    data = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true",
                        headers=UA, timeout=40).json()
    check = _is_canada if where == "canada" else _is_india
    out = []
    for j in data.get("jobs", []):
        loc = j.get("location", "") + " " + " ".join(str(s.get("location", "")) for s in j.get("secondaryLocations") or [])
        dt = datetime.fromisoformat(j["publishedAt"]) if j.get("publishedAt") else None
        if check(loc) and dt and (NOW_UTC - dt) <= timedelta(days=45):
            comp = (j.get("compensation") or {}).get("compensationTierSummary", "") or ""
            out.append({"role": j["title"], "location": loc.strip(), "posted": dt.strftime("%d %b"), "link": j["jobUrl"],
                        "remote": j.get("isRemote"), "workplace": j.get("workplaceType", ""),
                        "text": _plain(j.get("descriptionPlain", "")) + " " + comp})
    return out


# Famous companies people talk about online, each with an OFFICIAL careers API that lists Canada + India roles.
# kind: wd = Workday (host, tenant, site) | gh = Greenhouse | ab = Ashby | amazon
FAMOUS = {
    "Nvidia": ("ef", ("jobs.nvidia.com", "nvidia.com"), "https://jobs.nvidia.com/careers"),
    "Salesforce": ("wd", ("salesforce.wd12.myworkdayjobs.com", "salesforce", "External_Career_Site"),
                   "https://salesforce.wd12.myworkdayjobs.com/External_Career_Site"),
    "Intel": ("wd", ("intel.wd1.myworkdayjobs.com", "intel", "External"), "https://intel.wd1.myworkdayjobs.com/External"),
    "HP": ("wd", ("hp.wd5.myworkdayjobs.com", "hp", "ExternalCareerSite"), "https://hp.wd5.myworkdayjobs.com/ExternalCareerSite"),
    "Amazon": ("amazon", None, "https://www.amazon.jobs/en/search?country=CAN"),
    "OpenAI": ("ab", "openai", "https://jobs.ashbyhq.com/openai"),
    "Snowflake": ("ab", "snowflake", "https://jobs.ashbyhq.com/snowflake"),
    "Anthropic": ("gh", "anthropic", "https://job-boards.greenhouse.io/anthropic"),
    "MongoDB": ("gh", "mongodb", "https://job-boards.greenhouse.io/mongodb"),
    "Airbnb": ("gh", "airbnb", "https://job-boards.greenhouse.io/airbnb"),
    "Stripe": ("gh", "stripe", "https://job-boards.greenhouse.io/stripe"),
    "Databricks": ("gh", "databricks", "https://job-boards.greenhouse.io/databricks"),
    "Coinbase": ("gh", "coinbase", "https://job-boards.greenhouse.io/coinbase"),
    "Zscaler": ("gh", "zscaler", "https://job-boards.greenhouse.io/zscaler"),
    "Twilio": ("gh", "twilio", "https://job-boards.greenhouse.io/twilio"),
    "Elastic": ("gh", "elastic", "https://job-boards.greenhouse.io/elastic"),
    "Toast": ("gh", "toast", "https://job-boards.greenhouse.io/toast"),
    "Pinterest": ("gh", "pinterest", "https://job-boards.greenhouse.io/pinterest"),
    "Reddit": ("gh", "reddit", "https://job-boards.greenhouse.io/reddit"),
}
TREND_REPEAT_DAYS = 21  # a famous company comes back only after this many days


def famous_jobs(name: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    kind, ref, _ = FAMOUS[name]
    if kind == "ef":
        return eightfold_jobs(*ref, "canada"), eightfold_jobs(*ref, "india")
    if kind == "wd":
        return workday_jobs(*ref, "canada"), workday_jobs(*ref, "india")
    if kind == "amazon":
        return amazon_jobs("CAN"), amazon_jobs("IND", {"base_query": "SDE"})
    fn = greenhouse_where if kind == "gh" else ashby_where
    return fn(ref, "canada"), fn(ref, "india")


def news_buzz(name: str) -> tuple[int, list[str]]:
    """How much the internet is talking about the company right now (Google News, India + Canada, last 48 h)."""
    titles: list[str] = []
    for hl, gl, ceid in NEWS_REGIONS:
        q = requests.utils.quote(f'"{name}" when:2d')
        try:
            for e in feedparser.parse(f"https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={ceid}").entries:
                t = re.sub(r"\s+-\s+[^-]+$", "", e.get("title", "")).strip()
                if t and t not in titles:
                    titles.append(t)
        except Exception as exc:
            log(f"[TREND WARN] {name}: {exc}")
    hiring = [t for t in titles if re.search(r"(?i)hir|job|recruit|careers|office|expan|campus|layoff", t)]
    return len(titles) + 3 * len(hiring), (hiring + [t for t in titles if t not in hiring])[:8]


def load_trending() -> list[dict[str, str]]:
    try:
        return json.load(open(USED_FILE, encoding="utf-8")).get("trending", [])
    except Exception:
        return []


def trending_company() -> dict[str, Any] | None:
    """Script 1: the famous company the internet is talking about most today that has official job postings in
    Canada (and India). TREND_COMPANY (workflow input) forces one. No repeat within TREND_REPEAT_DAYS days."""
    forced = (os.getenv("TREND_COMPANY") or "").strip()
    recent = {t["company"].lower() for t in load_trending()
              if (NOW_IST.date() - datetime.strptime(t["date"], "%Y-%m-%d").date()).days < TREND_REPEAT_DAYS}
    names = [n for n in FAMOUS if n.lower() == forced.lower()] if forced else [n for n in FAMOUS if n.lower() not in recent]
    if forced and not names:
        log(f"[TREND] '{forced}' is not in FAMOUS - picking by buzz instead")
        names = [n for n in FAMOUS if n.lower() not in recent]
    buzz = {n: news_buzz(n) for n in names}
    order = sorted(names, key=lambda n: -buzz[n][0])
    log("[TREND] buzz: " + ", ".join(f"{n} {buzz[n][0]}" for n in order))
    for name in order[:6]:
        try:
            ca, ind = famous_jobs(name)
        except Exception as exc:
            log(f"[TREND WARN] {name} jobs: {exc}")
            continue
        log(f"[TREND] {name}: {len(ca)} Canada roles, {len(ind)} India roles")
        if ca:
            data = json.load(open(USED_FILE, encoding="utf-8")) if os.path.exists(USED_FILE) else {"used": []}
            data.setdefault("trending", []).append({"company": name, "date": NOW_IST.strftime("%Y-%m-%d")})
            with open(USED_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1, ensure_ascii=False)
            return {"company": name, "canada": ca, "india": ind, "careers": FAMOUS[name][2],
                    "buzz": buzz[name][1], "trending": True}
    return None


# =============================================================================
# 4d. SCRIPT 3: TOP 10-100 COMPANIES ACTIVELY HIRING FOR TECH JOBS IN CANADA (official boards)
# =============================================================================
GREENHOUSE.update({"MongoDB": "mongodb", "Elastic": "elastic", "Tailscale": "tailscale", "Asana": "asana",
                   "Mozilla": "mozilla", "Toast": "toast", "Airbnb": "airbnb", "Carta": "carta", "Scale AI": "scaleai",
                   "Twilio": "twilio", "Verkada": "verkada", "Gusto": "gusto", "Zscaler": "zscaler", "Anthropic": "anthropic",
                   "AppLovin": "applovin", "Datadog": "datadog", "Roku": "roku", "Flexport": "flexport"})


def tech_hiring_list() -> list[dict[str, Any]]:
    """Every company on our official-board list with Canada tech roles posted in the last COMPANY_DAYS days."""
    sources = ([("Amazon", "amazon", "")] + [(n, "gh", s) for n, s in GREENHOUSE.items()]
               + [(n, "ab", s) for n, s in ASHBY.items()] + [(n, "lv", s) for n, s in LEVER.items()])
    careers = {"gh": "https://job-boards.greenhouse.io/{}", "ab": "https://jobs.ashbyhq.com/{}",
               "lv": "https://jobs.lever.co/{}", "amazon": "https://www.amazon.jobs/en/search?country=CAN"}
    found: list[dict[str, Any]] = []
    for name, kind, slug in sources:
        try:
            jobs = (amazon_jobs("CAN") if kind == "amazon"
                    else {"gh": greenhouse_jobs, "ab": ashby_jobs, "lv": lever_jobs}[kind](slug))
        except Exception as exc:
            log(f"[LIST WARN] {name}: {exc}")
            continue
        if jobs:
            cities: dict[str, int] = {}
            for j in jobs:
                for c in re.findall(r"(Toronto|Vancouver|Montreal|Ottawa|Calgary|Waterloo|Edmonton|Burnaby|Mississauga|"
                                    r"Halifax|Winnipeg|Kitchener|Oakville|Markham|Victoria|Remote)", j["location"], re.I):
                    cities[c.title()] = cities.get(c.title(), 0) + 1
            found.append({"company": name, "count": len(jobs), "careers": careers[kind].format(slug), "jobs": jobs,
                          "cities": [k for k, _ in sorted(cities.items(), key=lambda x: -x[1])][:3],
                          "roles": [j["role"] for j in jobs[:3]]})
    found.sort(key=lambda c: -c["count"])
    log(f"[LIST] {len(found)} companies with Canada tech roles in the last {COMPANY_DAYS} days")
    return found[:100]


ROLE_TYPES = [("SDE / Software Engineer", r"software|developer|engineer(?!ing manager)|sde|full.?stack|backend|frontend"),
              ("Data / Analyst", r"data|analyst|analytics"), ("AI / ML", r"\bai\b|machine learning|\bml\b|research scientist"),
              ("Cloud / DevOps / SRE", r"cloud|devops|\bsre\b|reliability|platform|infrastructure"),
              ("Security", r"security"), ("QA / Test", r"\bqa\b|test"), ("Product / Design", r"product|design|ux"),
              ("Mobile", r"mobile|ios|android")]


def list_facts(found: list[dict[str, Any]]) -> str:
    roles = [j for c in found for j in c["jobs"]]
    lows, highs = [], []
    for j in roles:
        t = j.get("text", "")
        pays = [(int(a.replace(",", "")), int(b.replace(",", "")), (cur or "").upper())
                for a, b, cur in PAY_RE.findall(t) + PAY_RE2.findall(t)]
        pays = [x for x in pays if x[2] in ("CAD", "") and 30000 <= x[0] <= x[1] <= 600000]
        if pays:
            lows.append(pays[0][0]); highs.append(pays[0][1])
    types = [(name, sum(bool(re.search(rx, j["role"], re.I)) for j in roles)) for name, rx in ROLE_TYPES]
    types = [f"{n} ({k})" for n, k in sorted(types, key=lambda x: -x[1]) if k]
    junior = [j["role"] for j in roles if JUNIOR_RE.search(j["role"]) and not SENIOR_RE.search(j["role"])]
    remote = sum(bool(re.search(r"(?i)remote", j["location"])) for j in roles)
    pay = (f"${min(lows):,} - ${max(highs):,} CAD per year = almost {lpa(min(lows))} nunchi {lpa(max(highs))} "
           f"(from {len(lows)} postings that list pay)" if lows else "NOT LISTED (do not mention pay)")
    return (f"- Companies: {len(found)} | total Canada tech roles: {len(roles)}\n- Role types (count): {', '.join(types)}\n"
            f"- Pay range: {pay}\n- Junior / new-grad / intern roles: {len(junior)}"
            + (f" (e.g. {'; '.join(junior[:3])})" if junior else " (so say these are mostly experienced roles)")
            + f"\n- Roles marked remote: {remote}\n- Top company: {found[0]['company']} with {found[0]['count']} roles\n"
            f"- Visa sponsorship: NOT stated in this data - say 'sponsorship details posting lo check cheyandi'\n")


def list_topic(found: list[dict[str, Any]]) -> str:
    n = len(found)
    rows = "\n".join(f"{i}) {c['company']}: {c['count']} Canada tech roles | cities: {', '.join(c['cities']) or 'see site'}"
                     f" | e.g. {'; '.join(c['roles'][:2])} | {c['careers']}" for i, c in enumerate(found, 1))
    return (f"TOP {n} COMPANIES ACTIVELY HIRING FOR TECH JOBS IN CANADA - {NOW_IST.strftime('%B %Y')}. Counted today "
            f"from each company's OFFICIAL careers board (roles posted in the last {COMPANY_DAYS} days). Say the list "
            f"has exactly {n} companies (round DOWN for a hook, e.g. '{max(10, n // 10 * 10)}+'). Name the top 5 with "
            f"their role counts + cities. These are for people who can work in Canada (PGWP / work permit / PR); "
            f"visa sponsorship is NOT stated in this data, so say 'sponsorship posting lo check cheyandi'. "
            f"Comment keyword: LIST.\nVERIFIED TOTALS (use exactly these):\n{list_facts(found)}COMPANIES:\n{rows}")


EXAMPLE_LIST = """Canada lo job chustunara?
Canada Startups lo 60+ Companies - 500+ Roles - Tech & Non-Tech lo hiring!
Special - 8 Startups ki LMIA kuda avasaram ledu!
SDE, Data Analyst, Business Analyst, Marketing, Product, Finance lanti chala roles unnai.
Freshers ayina, experienced ayina - iddaru apply cheyochu.
Pay $60K to $200K CAD per year - ante almost 36 LPA nunchi 1.2 Crore! Role & experience batti maaruthundi.
Canada lo PGWP unna vallaki best chance! Competition kuda ekkuva, so early ga apply cheyandi.
India nunchi apply chestunte, mundu work permit undalsina avasaram ledu - offer vaste company help chesthundi.
Complete startup sheet ready chesanu - startup name, role, apply link, expected CTC - anni details unnai.
Comment lo "STARTUP" ani type cheyandi, DM chestha!
Canada lo job chustunna mee friends ki share cheyandi, genuine Canada job updates kosam @kranthi.in.canada ni follow avvandi!"""


# =============================================================================
# 4e. SCRIPT 2: ONE JOB THEME PER DAY (Job Bank)
# =============================================================================
JOB_THEMES = [  # one theme a day, 7 themes = no repeat inside a week (user order 02 Dec 2026), starts 03 Dec 2026
    {"name": "BTech / Engineering", "kw": "BTECH", "searches": ["civil engineer", "mechanical engineer",
     "electrical engineer", "industrial engineer", "engineering technician", "project engineer", "quality engineer"]},
    {"name": "Healthcare", "kw": "HEALTH", "searches": ["registered nurse", "personal support worker", "nurse aide",
     "licensed practical nurse", "health care aide", "medical laboratory", "pharmacy assistant"]},
    {"name": "Bank", "kw": "BANK", "searches": ["bank teller", "financial services representative", "loan officer",
     "mortgage", "bank", "credit analyst", "financial advisor"]},
    {"name": "IT", "kw": "IT", "searches": ["software developer", "programmer", "data analyst", "web developer",
     "IT support", "QA tester", "cloud engineer", "database", "network technician"]},
    {"name": "Caregiver / Home Child Care", "kw": "CARE", "searches": ["home child care provider", "caregiver",
     "nanny", "home support worker", "babysitter", "live-in caregiver"]},
    {"name": "Doctors", "kw": "DOCTOR", "searches": ["family physician", "physician", "general practitioner",
     "specialist physician", "psychiatrist", "anesthesiologist", "dentist"]},
    {"name": "Top Tier-1 (highest paying)", "kw": "TIER1", "sort": "pay", "searches": ["director", "senior manager",
     "engineering manager", "computer and information systems manager", "financial manager", "physician",
     "pharmacist", "lawyer", "architect"]},
]
THEME_START = datetime(2026, 12, 3).toordinal()


def todays_theme() -> dict[str, Any]:
    forced = (os.getenv("JOB_THEME") or "").strip().lower()
    for t in JOB_THEMES:
        if forced and forced in t["name"].lower():
            return t
    return JOB_THEMES[(NOW_IST.toordinal() - THEME_START) % len(JOB_THEMES)]


_RATE: list[float] = []


def cad_inr() -> float:
    """Live CAD -> INR rate (free API), fallback 61."""
    if not _RATE:
        try:
            _RATE.append(float(requests.get("https://open.er-api.com/v6/latest/CAD", timeout=15).json()["rates"]["INR"]))
        except Exception:
            _RATE.append(float(os.getenv("CAD_INR") or 61))
        log(f"[RATE] 1 CAD = {_RATE[0]:.2f} INR")
    return _RATE[0]


def lpa(cad_per_year: float) -> str:
    lakhs = cad_per_year * cad_inr() / 100000
    return f"{lakhs / 100:.1f} Crore" if lakhs >= 100 else f"{round(lakhs)} LPA"


PAY_RE = re.compile(r"(?:CA)?\$\s?([\d,]{5,9})(?:\.\d+)?\s*(?:-|–|—|to)\s*(?:CA)?\$?\s?([\d,]{5,9})(?:\.\d+)?\s*(CAD|USD)?", re.I)
PAY_RE2 = re.compile(r"([\d,]{5,9})(?:\.\d+)?\s*CAD\s*(?:-|–|—|to)\s*\$?([\d,]{5,9})(?:\.\d+)?\s*(CAD)", re.I)
SPONSOR_NO = re.compile(r"(?i)(not|unable to|cannot|can't|won't|will not|do not|does not)\s+(be\s+able\s+to\s+)?"
                        r"(provide|offer|support|sponsor)\w*\s+(visa|immigration|work permit|sponsorship)"
                        r"|sponsorship\s+(is\s+)?not\s+(available|offered|provided)|no\s+(visa\s+)?sponsorship"
                        r"|not\s+eligible\s+for\s+(visa\s+)?sponsorship|must\s+(already\s+)?(be\s+)?(legally\s+)?"
                        r"(authorized|eligible)\s+to\s+work\s+in\s+canada")
SPONSOR_YES = re.compile(r"(?i)(visa|immigration|relocation)\s+(sponsorship|support)\s+(is\s+)?(available|provided|offered)"
                         r"|(we|will)\s+(can\s+)?sponsor|sponsorship\s+available")
JUNIOR_RE = re.compile(r"(?i:new grad|graduate|intern\b|junior|entry.level|early career|engineer 1\b)|\bI\b|\bL4\b")
SENIOR_RE = re.compile(r"(?i)senior|\bsr\.?\b|staff|principal|lead|director|manager|head|architect|\bIII\b")


def company_facts(c: dict[str, Any]) -> dict[str, Any]:
    """Verified numbers straight from the official postings (no guessing)."""
    jobs = c["canada"]
    lows, highs, named = [], [], []
    hybrid = remote = onsite = 0
    no_sp = yes_sp = junior = senior = 0
    cities: dict[str, int] = {}
    for j in jobs:
        t = j.get("text", "")
        pays = [(int(a.replace(",", "")), int(b.replace(",", "")), (cur or "").upper())
                for a, b, cur in PAY_RE.findall(t) + PAY_RE2.findall(t)]
        pays = [x for x in pays if x[2] in ("CAD", "") and 30000 <= x[0] <= x[1] <= 600000]
        if pays:
            lows.append(pays[0][0]); highs.append(pays[0][1])
            named.append(f"{j['role']}: ${pays[0][0]:,} - ${pays[0][1]:,} CAD")
        low = t.lower() + " " + str(j.get("workplace", "")).lower()
        if j.get("remote") or re.search(r"\bremote\b", low):
            remote += 1
        if "hybrid" in low:
            hybrid += 1
        elif not re.search(r"\bremote\b", low):
            onsite += 1
        no_sp += bool(SPONSOR_NO.search(t)); yes_sp += bool(SPONSOR_YES.search(t))
        junior += bool(JUNIOR_RE.search(j["role"])) and not SENIOR_RE.search(j["role"])
        senior += bool(SENIOR_RE.search(j["role"]))
        for city in re.findall(r"(Toronto|Vancouver|Montreal|Ottawa|Calgary|Waterloo|Edmonton|Burnaby|Mississauga|"
                               r"Halifax|Winnipeg|Kitchener|Oakville|Markham|Victoria|Quebec)", j["location"], re.I):
            cities[city.title()] = cities.get(city.title(), 0) + 1
    if yes_sp and not no_sp:
        sponsor = f"{yes_sp} postings SAY visa sponsorship/support is available"
    elif no_sp:
        sponsor = (f"{no_sp} of {len(jobs)} postings say NO sponsorship / must already be authorized to work in Canada"
                   + (f"; {yes_sp} mention sponsorship support" if yes_sp else ""))
    else:
        sponsor = "NOT MENTIONED in any posting (do not claim yes or no)"
    lo, hi = (min(lows), max(highs)) if lows else (None, None)
    # intern / hourly pay (e.g. "29 CAD - 69 CAD" per hour) -> monthly at full time (40 h x 52 / 12)
    interns, h_lo, h_hi = [], [], []
    for j in jobs:
        if not re.search(r"(?i)intern|co-?op", j["role"]):
            continue
        interns.append(j["role"])
        m = re.search(r"(?:CA)?\$?\s?(\d{2,3}(?:\.\d+)?)\s*(?:CAD)?\s*(?:-|–|—|to)\s*(?:CA)?\$?\s?(\d{2,3}(?:\.\d+)?)\s*(?:CAD)?"
                      r"(?=[^.]{0,40}(?:hour|/hr|hr\b))|hourly rate[^.]{0,80}?(\d{2,3}(?:\.\d+)?)\s*CAD\s*(?:-|–|—)\s*"
                      r"(\d{2,3}(?:\.\d+)?)\s*CAD", j.get("text", ""), re.I)
        if m:
            a, b = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
            if 15 <= float(a) <= float(b) <= 200:
                h_lo.append(float(a)); h_hi.append(float(b))
    intern_pay = ""
    if h_lo:
        mlo, mhi = min(h_lo) * 40 * 52 / 12, max(h_hi) * 40 * 52 / 12
        intern_pay = (f"${min(h_lo):g} - ${max(h_hi):g} CAD per HOUR (official) = at full time about "
                      f"${mlo:,.0f} - ${mhi:,.0f} CAD per MONTH (say 'almost', it is 40 h/week maths)")
    return {
        "interns": interns, "intern_pay": intern_pay,
        "count": len(jobs), "cities": sorted(cities.items(), key=lambda x: -x[1]),
        "pay_cad": f"${lo:,} - ${hi:,} CAD per year" if lo else "NOT LISTED (do not mention pay)",
        "pay_lpa": f"almost {lpa(lo)} nunchi {lpa(hi)}" if lo else "",
        "pay_examples": named[:8],
        "work_mode": f"{hybrid} hybrid, {remote} mention remote, {onsite} on-site/not stated (of {len(jobs)})",
        "sponsorship": sponsor,
        "seniority": (f"{senior} senior/staff/lead, {junior} junior/entry/new-grad, "
                      f"{len(jobs) - senior - junior} mid-level"),
        "freshers_ok": junior > 0,
    }


def company_spotlight() -> dict[str, Any] | None:
    """Pick ONE NEW company hiring for IT roles in Canada today (official career sites). A company that was
    already done (canada_used_companies.json) is never picked again; the busiest new company wins."""
    used = load_used()
    done = {u["company"].lower() for u in used}
    log(f"[COMPANY] already done: {', '.join(sorted(done)) or '-'}")
    sources = ([("Amazon", "amazon", "")] + [(n, "gh", sl) for n, sl in GREENHOUSE.items()]
               + [(n, "ab", sl) for n, sl in ASHBY.items()] + [(n, "lv", sl) for n, sl in LEVER.items()])
    careers = {"gh": "https://job-boards.greenhouse.io/{}", "ab": "https://jobs.ashbyhq.com/{}",
               "lv": "https://jobs.lever.co/{}", "amazon": "https://www.amazon.jobs/en/search?country=CAN"}
    found: list[dict[str, Any]] = []
    for name, kind, slug in sources:
        if name.lower() in done:
            continue
        try:
            india: list[dict[str, Any]] = []
            if kind == "amazon":
                jobs = amazon_jobs("CAN")
                india = amazon_jobs("IND", {"base_query": "SDE I"})
            else:
                jobs = {"gh": greenhouse_jobs, "ab": ashby_jobs, "lv": lever_jobs}[kind](slug)
            if jobs:
                found.append({"company": name, "canada": jobs, "india": india[:6], "careers": careers[kind].format(slug)})
                log(f"[COMPANY] {name}: {len(jobs)} Canada IT roles (last {COMPANY_DAYS} days)")
        except Exception as exc:
            log(f"[COMPANY WARN] {name}: {exc}")
    if not found:
        log("[COMPANY] no new company with fresh Canada IT roles today")
        return None
    pick = max(found, key=lambda c: len(c["canada"]))
    used.append({"company": pick["company"], "date": NOW_IST.strftime("%Y-%m-%d")})
    save_used(used)
    log(f"[COMPANY] spotlight today: {pick['company']} (saved so it is not repeated)")
    return pick


def company_topic(c: dict[str, Any]) -> str:
    f = company_facts(c)
    c["facts"] = f
    roles = "\n".join(f"- {j['role']} | {j['location']} | posted {j['posted']}" for j in c["canada"][:15])
    ind = "\n".join(f"- {j['role']} | {j['location']} | posted {j['posted']} | {j['link']}" for j in c["india"][:10])
    return (f"COMPANY: {c['company']} (official careers site: {c['careers']})\n"
            f"VERIFIED FACTS FROM THE OFFICIAL POSTINGS (use exactly these, nothing else):\n"
            f"- Canada roles open on the official site: {f['count']}\n"
            f"- Cities: {', '.join(f'{k} ({v})' for k, v in f['cities']) or 'see postings'}\n"
            f"- Pay range: {f['pay_cad']}" + (f" = {f['pay_lpa']} (1 CAD = Rs {cad_inr():.0f})" if f["pay_lpa"] else "") + "\n"
            f"- Pay examples: {'; '.join(f['pay_examples']) or 'none listed'}\n"
            f"- Work mode: {f['work_mode']}\n"
            f"- Seniority: {f['seniority']}\n"
            f"- Visa sponsorship: {f['sponsorship']}\n"
            + (f"- Internships in Canada ({len(f['interns'])}, for STUDENTS still in college, not graduates): "
               f"{'; '.join(f['interns'][:4])}\n" if f["interns"] else "- Internships in Canada: none\n")
            + (f"- Intern pay: {f['intern_pay']}\n" if f["intern_pay"] else "")
            + f"- India roles open on the official site: {c.get('india_total') or len(c['india'])}\n"
            f"ROLES:\n{roles}"
            + (f"\nINDIA ROLES (official, {len(c['india'])} found; cities: {india_cities(c['india'])}):\n{ind}" if ind else
               "\nINDIA: no India roles found on the official site today - do not invent any.")
            + (f"\nWHY THE INTERNET IS TALKING ABOUT {c['company'].upper()} RIGHT NOW (today's headlines; use 1 line "
               f"as hook context, only what these say):\n" + "\n".join(f"- {t}" for t in c.get("buzz", [])[:6])
               if c.get("buzz") else ""))


def india_cities(jobs: list[dict[str, Any]]) -> str:
    cnt: dict[str, int] = {}
    for j in jobs:
        for city in re.findall(r"(Bengaluru|Bangalore|Hyderabad|Pune|Chennai|Gurgaon|Gurugram|Noida|Mumbai|Delhi|Kolkata)",
                               j["location"], re.I):
            k = "Bengaluru" if city.lower() == "bangalore" else city.title()
            cnt[k] = cnt.get(k, 0) + 1
    return ", ".join(f"{k} ({v})" for k, v in sorted(cnt.items(), key=lambda x: -x[1])) or "see postings"


def india_jobs_pick(jobs: list[dict[str, Any]], n: int = 3, by_pay: bool = False) -> list[dict[str, Any]]:
    """3 Job Bank jobs open to applicants without a Canadian work permit: different roles, fresher-friendly first,
    then higher pay."""
    def hourly(j):
        m = re.search(r"\$([\d,.]+)", j.get("salary", ""))
        v = float(m.group(1).replace(",", "")) if m else 0
        return v if "hour" in j.get("salary", "") else v / 2080 if "annual" in j.get("salary", "") else v
    pool = sorted([j for j in jobs if j.get("open_to_abroad")] or jobs,
                  key=lambda j: (-hourly(j),) if by_pay else (j.get("level") != "Fresher", -hourly(j)))
    # mix: best IT job first if any, then the rest (any job type)
    it = [j for j in pool if j.get("it_or_non_it") == "IT"][:1]
    pool = it + [j for j in pool if j not in it]
    out, roles = [], set()
    for j in pool:
        key = j["role"].lower().split()[0]
        if key in roles:
            continue
        roles.add(key)
        out.append(j)
        if len(out) == n:
            break
    return out


def india_jobs_topic(jobs: list[dict[str, Any]]) -> str:
    lines = []
    for n, j in enumerate(jobs, 1):
        m = re.search(r"\$([\d,.]+)", j.get("salary", ""))
        rate = float(m.group(1).replace(",", "")) if m else 0
        yearly = rate * j.get("hours", 40) * 52 if "hour" in j.get("salary", "") else rate
        who = (f"a private family (DO NOT say the person's name; say 'oka family')" if j.get("employer_is_person")
               else j.get("company"))
        lines.append(
            f"{n}) {j['role']} | employer: {who} | city: {j.get('location')} | pay: {j.get('salary')}"
            + (f" (full time ~${yearly:,.0f} CAD/year = {lpa(yearly)})" if yearly else "")
            + f" | vacancies: {j.get('vacancies', 1)} | education: {j.get('education') or 'not listed'}"
            + f" | certificates/licence: {j.get('credentials') or 'none listed'} | experience: {j.get('experience') or 'not listed'}"
            + f" | freshers OK: {'YES' if j.get('level') == 'Fresher' else 'NO'}"
            + (" | on-site housing: YES" if j.get("housing") else "")
            + f" | LMIA: {j.get('lmia') or 'not stated'} | {j['link']}")
    return ("VERIFIED Job Bank postings that accept applicants 'with or without a valid Canadian work permit' "
            "(use exactly these facts):\n" + "\n".join(lines))


# =============================================================================
# 5. SCRIPTS
# =============================================================================
# Her most-viewed EDUCATIONAL reels (studied 2026-12-01, captions + covers). Each daily script uses ONE of these
# formats, and no two scripts in a run use the same one. A = the format, not the topic: any fitting topic can use it.
VIRAL_PATTERNS: dict[str, dict[str, str]] = {
    "A": {"name": "BREAKING DOOR-OPEN", "reel": "'CANADA (PR) is BACK!' - OINP Workforce Priority Stream (248K views)",
          "how": """25-40 s, 400-650 characters, very short lines, high energy.
1. HOOK: "BIG BREAKING - Canada <PR / work permit / X> door open!" (or "<X> is BACK!"; for a rule that gets
   harder: "BIG BREAKING - <X> change!"). The CTA must fit the topic (no "eligibility check" for a fee change).
2. WHAT CHANGED: one line - who (province / IRCC / program) did what, on which DATE (old closed -> new open).
3. THE LOW BAR: the single most surprising eligibility fact in plain words ("3 months experience unna vallu kuda...",
   "employer support unte chalu"). Only if the facts say it.
4. FIRST STEP: what to do now (EOI / profile / check eligibility on the official page).
5. CTA: 'Meeku eligibility check kavala? Comment "<KEYWORD>" - DM lo full details + PDF pampistha!' + follow line."""},
    "B": {"name": "FAMILY / BENEFIT EXPLAINER", "reel": "'CANADA (Super Visa) is BACK!' - 56-day processing (172K views)",
          "how": """45-60 s, 800-1,100 characters, warm big-sister tone.
1. HOOK: a wish question + good news: "Canada lo <parents ni pilavali / PR ravali / X> anukuntunara? Aithe good news!"
2. HEADLINE NUMBER: the one official number (days / dollars / years) with its source and date.
3. "Ee <visa/program> benefits enti ante:" 3 short tick points (benefits).
4. "<year> lo BIG CHANGES kuda vachayi:" 2-3 arrow points (what is new / easier).
5. WHY NOW: contrast with something paused / closing / harder, so today is the best time (only if facts say it).
6. One-line honest disclaimer (average times vary, not a guarantee) when numbers are estimates.
7. CTA: "Complete PDF guide (document checklist + step-by-step) ready chesa - nannu follow chesi '<KEYWORD>' ani comment
   cheyandi, DM chestha!" """},
    "L": {"name": "N+ COMPANIES, N+ ROLES - SHEET", "reel": "the user's approved list reel instagram.com/reel/DfizOyWOR_z ('Canada Startups lo 60+ companies, 500+ roles')",
          "how": """40-50 s, 650-900 characters, fast, every line one fact:
1. HOOK: "Canada lo job chustunara?"
2. BIG NUMBERS: "Canada lo <N>+ tech companies - <R>+ roles - <category mix> lo hiring!" (N, R rounded DOWN from the facts).
3. SPECIAL: one surprising VERIFIED fact from the facts, said as "Special - ..." (e.g. the top company and its role
   count, remote roles, internships). Never claim LMIA-exempt / sponsorship unless the facts say it.
4. ROLE TYPES: "SDE, Data, Cloud, Security ... lanti chala roles unnai!" - only role types in the facts.
5. WHO: "Freshers ayina, experienced ayina - iddaru apply cheyochu" ONLY if the facts show junior/intern roles;
   otherwise "Ivi ekkuva experienced roles".
6. PAY: "Pay $<lo>K to $<hi>K CAD per year - ante <LPA> nunchi <LPA/Crore>! Role & experience batti maaruthundi."
7. CANADA vs INDIA: "Canada lo PGWP / Work Permit / PR unna vallaki best chance! Competition kuda ekkuva, so
   early ga apply cheyandi." + India line exactly as the sponsorship facts allow.
8. SHEET: "Complete sheet ready chesanu - company name, role, city, apply link, pay - anni details unnai."
9. CTA: 'Comment lo "<KEYWORD>" ani type cheyandi, DM chestha!' + share with friends + follow @kranthi.in.canada."""},
    "C": {"name": "TOP-N LIST + SHEET", "reel": "'TOP 30 COMPANIES HIRING IN CANADA' (125K) and '60+ companies hiring' (26K)",
          "how": """35-50 s, 600-900 characters.
1. HOOK with the number + month: "TOP <N> <companies / jobs> hiring in Canada - <Month Year>!"
2. SEASON / WHY NOW line ("<Month> best hiring season!") only if true for the facts.
3. Name 3-5 of the biggest items fast (company / role, city, pay CAD + LPA if given).
4. "<N>+ list with official links - verified <Month Year>".
5. WORK-PERMIT TRUTH: who can apply from Canada vs from India, said exactly as the facts allow; if not open from
   India, give the India fallback only if the facts have one.
6. CTA: 'Full list kavala? Comment "LIST" - Excel sheet DM chestha!' + follow line."""},
    "D": {"name": "COMPANY SPLIT CANADA | INDIA", "reel": "'Cognizant HIRING FRESHERS - any graduate' (124K) and 'Concentrix MASS HIRING' (88K)",
          "how": """45-60 s, 900-1,250 characters. THE USER'S APPROVED FORMAT (Nvidia, 02 Dec 2026) - follow it beat by beat:
1. PAY HOOK: the single most eye-catching VERIFIED number first. If intern pay is in the facts: "<COMPANY> lo
   <season> internships ki per hour $<max> CAD varaku pay chesthunnaru, ante full-time ga nelaki almost $<monthly>+ CAD!"
   Otherwise the top yearly pay: "<COMPANY> Canada lo <role> ki <X> Crore / LPA varaku package!"
2. EARLY CTA (line 2): '"<COMPANY>" ani comment cheyandi, ela apply cheyalo complete details mee DM ki share chestanu.'
3. TURN: "Kani best part enti ante, interns ey kakunda Canada mariyu India lo chala full-time tech jobs kuda open ga unnai."
   (drop "interns ey kakunda" when there are no internships).
4. CANADA: "Okka <top city> lone <N> active roles unnai: <role 1>, <role 2>, <role 3> lanti positions."
5. PAY: "Ee roles ki pay $<lo> nunchi $<hi> CAD varaku undi, ante mana currency lo almost <LPA> nunchi <LPA/Crore> per year!"
6. WHO FITS: "Canada lo already Work Permit, PGWP leda PR unna vallaki idi golden chance." + the sponsorship line
   exactly as the facts say.
7. STUDENTS (only if internships): "College lo chaduvuthunna students ki <season> internships kuda unnai."
8. INDIA (only if India roles): "India lo kuda <city>, <city>, <city> lo <N>+ roles open ga unnai, <role> nunchi
   <role> varaku." Use only cities / roles in the facts.
9. "Ee jobs anni, pay details mariyu official apply links kalipi oka PDF ready chesanu."
10. '"<COMPANY>" ani comment cheyandi, PDF direct ga mee DM ki pampisthanu.'
11. Scam line, then "Genuine Canada job updates kosam @kranthi.in.canada ni follow avvandi!" """},
    "J": {"name": "THEME JOBS FROM INDIA - 1st / 2nd / 3rd", "reel": "the user's approved Job Bank reel instagram.com/reel/DgQey4dh9z6 (02 Dec 2026)",
          "how": """45-60 s, 750-1,000 characters. Copy the APPROVED EXAMPLE beat by beat, only the theme / jobs change:
1. HOOK: "Canada lo <THEME> job kosam chustunara? Ayithe ee video meekosame!" (theme word from TODAY'S THEME).
2. "Canadian work permit lekunda, India nunchi direct apply cheyagalige <THEME> jobs list ready chesanu!"
3. EARLY CTA: 'Mundu nannu follow ayyi "<KEYWORD>" ani comment cheyandi, official apply links DM chestha!'
4. "1st)" "2nd)" "3rd)": each = employer (or 'oka family') + city/province + role + pay per hour (+ LPA for the
   best-paid one) + vacancies if >1 + the ONE key requirement (licence / certificate / years) or 'freshers kuda
   apply cheyochu' + 'stay kuda istharu' when housing is YES.
5. WORK PERMIT LINE: "Apply cheyadaniki mundu work permit avasaram ledu. Job offer vaste, employer LMIA tho work
   permit process chestaru."
6. Scam line: "Gurthunchukondi, ee jobs kosam evaru dabbulu adigina ivvakandi. Official Job Bank site lo matrame apply cheyandi."
7. "Canada lo <THEME> job kosam chustunna mee friends ki ee video share cheyandi, and follow @kranthi.in.canada for
   genuine Canada jobs!" """},
    "E": {"name": "TOP-3 COUNTDOWN, LAST ONE IS BEST", "reel": "'Searching JOBS IN CANADA?' - top 3 websites, last dhi miss avvakandi (73K)",
          "how": """35-50 s, 600-900 characters.
1. HOOK: "Canada lo <job / X> kosam chustunara? Top 3 <jobs / sites / tips> chepthunna - LAST dhi miss avvakandi!"
2. 1st, 2nd, 3rd: each one line WHAT + one line WHO IT IS FOR ("freshers ki best", "high package", "stay kuda istharu").
   Keep the strongest item for 3rd.
3. BONUS: "Idi kaakunda inka <N> <items> PDF lo ready chesanu" (only N that really exist in the facts / list).
4. Trust line: "All verified & free. No scam!" / official site only.
5. CTA: 'Kavali ante comment lo "<KEYWORD>" ani type cheyandi - DM lo PDF pampistha (Message Requests check cheyandi)!'"""},
    "F": {"name": "SHORTCUT EQUATION", "reel": "'30 Weeks Course = Canada PR!' - Nova Scotia CCA/ECE stream (62K)",
          "how": """25-40 s, 400-700 characters, punchy.
1. HOOK as an equation: "<short thing> = Canada <PR / work permit / job>!" built only from the facts.
2. HOW: province + program / stream name + the exact requirement, in 2 lines.
3. THE SURPRISE: the 'No experience needed' / 'no LMIA' / 'no IELTS' type fact - only if the facts say it.
4. STATUS: "Stream STILL OPEN in <year>!" or the deadline, exactly as the official page says.
5. CTA: 'Full <colleges / steps> list kavala? Comment "<KEYWORD>"' + "Save & Share"."""},
    "G": {"name": "MYTH-BUST + URGENCY", "reel": "'CANADA | USA JOBS HIRING' - why you get no reply + 200+ companies (61K)",
          "how": """40-55 s, 700-1,000 characters, direct and a little urgent.
1. HOOK: the viewer's pain as a question ("Meeru apply chesina reply raleda? Interview call raleda?") or a myth
   ("Work permit lekunda apply cheyalemu anukuntunara?").
2. THE TRUTH: "Kani nijam cheppali ante..." - the real reason / the real rule, only from the facts
   (no invented percentages).
3. THE FIX: what to do instead (official site, right filter, right stream) + what you prepared for them.
4. URGENCY only if real (deadline, draw, season, closing date from the facts).
5. CTA: 'Comment "<KEYWORD>" - <list / template / steps> free ga DM chestha!' + follow line."""},
    "H": {"name": "OFFICIAL NUMBERS - SAVE THIS", "reel": "'Canada lo PR kosam chustunara? BIG UPDATE' - IRCC 2026-28 plan (31K)",
          "how": """40-55 s, 650-950 characters.
1. HOOK: "Canada lo <PR / X> kosam chustunara? Aithe BIG UPDATE! Mundu ee video ni SAVE chesukondi - malli dorakadu!"
2. Name the official source ("IRCC official <plan/draw/rule>").
3. 4-6 tick lines, each ONE official number or category with what it means for Indians.
4. TAKEAWAY: "So correct stream lo prepare avvandi!" (or the action that fits).
5. CTA: 'Comment "<KEYWORD>" - full IRCC table PDF DM chestha!' + follow line."""},
}

# Which patterns each daily slot may use. The day's rotation decides the order, and a pattern is never used twice
# in one run, so the five scripts always look different and consecutive days get a different lineup.
SLOT_PATTERNS = {
    "company": ["D"],
    "jobs": ["J"],
    "list": ["L"],
    "news": ["A", "H", "B", "F", "G"],
    "evergreen": ["E", "F", "B", "G", "H", "A"],
}


def day_rotation(options: list[str], salt: int = 0) -> list[str]:
    k = (NOW_IST.toordinal() + salt) % len(options)
    return options[k:] + options[:k]


def pick_pattern(slot: str, used: set[str], salt: int = 0, allowed: list[str] | None = None) -> str:
    for p in day_rotation(SLOT_PATTERNS[slot], salt):
        if p not in used and (allowed is None or p in allowed):
            used.add(p)
            return p
    p = day_rotation(SLOT_PATTERNS[slot], salt)[0]
    used.add(p)
    return p


def pattern_label(p: str) -> str:
    v = VIRAL_PATTERNS[p]
    return f"Pattern {p} {v['name']} - follows {v['reel']}"


STYLE = """STYLE = kranthi.in.canada's EDUCATIONAL reels (re-learned from her most-viewed reels, 2026-12-01).
Language: Telugu in English letters mixed with simple English (Tenglish), talking straight to the viewer
("meeru", "chustunara?", "cheyandi"), friendly, confident, fast. Job / official words stay in English
(Work Permit, PR, LMIA, EOI, Express Entry, PGWP). Numbers stay as digits. Short spoken lines, one idea per line.
Every reel TEACHES one useful thing; no vlog talk, no filler, no greeting.
Comment keyword = ONE short CAPS word tied to the topic (PR, VISA, LIST, JOB, COURSE, company name...).
Always end with the follow line: "Follow @kranthi.in.canada for genuine Canada updates!"
Where money / jobs / visas / LMIA are involved add the scam line ("Evaru dabbulu adigina ivvakandi - official site lo
matrame apply cheyandi").
HARD RULES: only facts you verified; exact dates/numbers; no made-up jobs, pay, percentages or rules; never say
"ee video lo" or name another creator. Official sources (canada.ca / IRCC / province / Job Bank / company careers
page) beat media. She is not an agent: never promise a job or visa."""


EXAMPLE_COMPANY = """NVIDIA lo Summer 2027 internships ki per hour $69 CAD varaku pay chesthunnaru, ante full-time ga nelaki almost $10,000+ CAD!
"NVIDIA" ani comment cheyandi, ela apply cheyalo complete details mee DM ki share chestanu.

Kani best part enti ante, interns ey kakunda Canada mariyu India lo chala full-time tech jobs kuda open ga unnai.
Okka Toronto lone 18 active roles unnai: Senior Solutions Architect AI, Manager Performance Engineering, Deep Learning interns lanti positions.
Ee roles ki pay $125,000 nunchi $280,000 CAD varaku undi, ante mana currency lo almost 81 Lakhs nunchi 1.8 Crore per year!
Canada lo already Work Permit, PGWP leda PR unna vallaki idi golden chance. Postings lo visa sponsorship gurinchi emi cheppaledu, so India nunchi apply chese mundu posting okasari check chesukondi.
College lo chaduvuthunna students ki Summer 2027 internships kuda unnai.
India lo kuda Bengaluru, Pune, Hyderabad, Mumbai lo 200+ roles open ga unnai, Inventory Controller nunchi engineering roles varaku.
Ee jobs anni, pay details mariyu official apply links kalipi oka PDF ready chesanu.
"NVIDIA" ani comment cheyandi, PDF direct ga mee DM ki pampisthanu.
Evaru dabbulu adigina ivvakandi, official NVIDIA careers site lo matrame apply cheyandi.
Genuine Canada job updates kosam @kranthi.in.canada ni follow avvandi!"""

EXAMPLE_JOBS = """Canada lo Job kosam chustunara? Ayithe Good News!
Canadian work permit lekunda, India nunchi direct apply cheyagalige jobs list ready chesanu!
Mundu nannu follow ayyi "CANADA" ani comment cheyandi, official apply links DM chestha!

1st) Ontario, Ancaster lo oka family Home Child Care Provider ni hire chesukuntunnaru, $21 per hour, stay kuda istharu! High school chalu, freshers kuda apply cheyochu.
2nd) Groves Park Lodge lo 9 Personal Support Worker jobs, $29.35 per hour. PSW certificate, First Aid, CPR undali.
3rd) Nova Scotia Health lo 20 Emergency Nurse jobs, $40.55 per hour, ante almost 50 LPA! Kani Canada RN licence, 1-2 years experience undali.

Apply cheyadaniki mundu work permit avasaram ledu. Job offer vaste, employer LMIA tho work permit process chestaru.
Gurthunchukondi, ee jobs kosam evaru dabbulu adigina ivvakandi. Official Job Bank site lo matrame apply cheyandi.
Canada lo job kosam chustunna mee friends ki ee video share cheyandi, and follow @kranthi.in.canada for genuine Canada jobs!"""

FACT_RULES = """FACT RULES (the user rejected scripts that broke these):
- Pay: only the range in the facts. Rupees: use the LPA given in the facts (never compute your own).
- Sponsorship: say exactly what the facts say. If "NOT MENTIONED", say "Postings lo visa sponsorship gurinchi
  emi cheppaledu" - NEVER "sponsorship ivvatledu" or "India nunchi apply cheyalemu".
- Work permit (Job Bank): NEVER just "work permit avasaram ledu". Say "Apply cheyadaniki mundu work permit
  avasaram ledu. Job offer vaste, employer LMIA tho work permit process chestaru."
- Freshers: say "freshers kuda apply cheyochu" ONLY where the facts say freshers OK: YES. Otherwise say the
  requirement (licence / certificate / years of experience).
- Work mode: say "mostly hybrid" / "remote" only as the counts show.
- Private family employer: never say the person's name - say "oka family".
- Add the strong extras when present: number of vacancies, on-site housing, licence needed."""


def research(topic: str) -> str:
    prompt = f"""Today is {TODAY}. Research with Google Search and give verified facts on:
{topic}
Give: exactly what happened / changed (dates, numbers, who it applies to), the official source
(canada.ca / IRCC / government / company page) if any, what it means for Indians (students, workers,
PGWP/PR holders, families), deadlines/eligibility, and 2-4 source URLs. Bullet points."""
    return safe(gemini, prompt, False, True, default="") or ""


def write_script(label: str, topic: str, context: str = "", example: str = "", pattern: str = "") -> dict[str, Any]:
    facts = (research(topic) if label not in ("jobs", "evergreen") else "") or context
    ex = (f"""
APPROVED EXAMPLE = TONE + LEVEL OF DETAIL ONLY (the user wrote it). The beat order comes from the PATTERN below.
NEVER reuse its jobs, companies, cities or numbers - every job/company/number must come from TODAY'S facts
(any job type: IT, non-IT, healthcare, trades, warehouse, freshers or experienced).
---
{example}
---
""" if example else "")
    pat = VIRAL_PATTERNS.get(pattern)
    pat_txt = (f"""
FORMAT FOR THIS SCRIPT = PATTERN {pattern} "{pat['name']}", copied from her viral reel {pat['reel']}.
Follow these beats in this order, at this length. Today's other scripts use other patterns, so this one must
clearly look and sound like THIS pattern (its own hook type, its own beat order):
{pat['how']}
""" if pat else "")
    prompt = f"""You write a reel script for Indians in / going to Canada and abroad.
{STYLE}
{pat_txt}
{ex}
{FACT_RULES}
TOPIC ({label}):
{topic}

VERIFIED RESEARCH:
{facts or "(no extra research: use ONLY the facts in the topic, add no numbers or dates of your own)"}

Return JSON: {{"title": "topic title like her captions' first line, under 80 chars",
"script": "the spoken script", "comment_keyword": "ONE WORD",
"caption": "Instagram caption in her style: hook line, emoji ticks for the facts, eligibility, the
Comment-keyword line, Share + Follow @kranthi.in.canada, a one-line Disclaimer (Nenu agent ni kaadu, info
from official sites, no fee), then 5-7 hashtags incl. #CanadaJobs #KranthiInCanada",
"official_links_to_dm": ["official URLs people get in DM"],
"key_facts": ["fact 1", "fact 2"], "fact_sources": ["URLs"]}}"""
    try:
        out = gemini(prompt)
        if isinstance(out, list):
            out = out[0] if out else {}
        out["script"] = re.sub(r"(?i)\b(according to|as per)\s+[A-Z][\w .&-]{1,40}[,:]?\s*", "", out.get("script", ""))
        out["pattern"] = pattern
        return out
    except Exception as exc:
        return {"title": topic[:80], "script": f"[Gemini failed: {exc}]", "key_facts": [], "fact_sources": []}


# Evergreen educational topics (like her Super Visa / course-to-PR / job-site reels). Facts come ONLY from the
# official page text fetched at run time; a topic whose page cannot be read is skipped. One per day, rotating.
EVERGREEN = [
    {"key": "supervisa", "topic": "Parent & Grandparent Super Visa: who can invite, how long parents can stay, income (LICO) and insurance rules",
     "urls": ["https://www.canada.ca/en/immigration-refugees-citizenship/services/visit-canada/parent-grandparent-super-visa.html"],
     "fits": ["B", "H", "F"], "kw": "VISA"},
    {"key": "fraud", "topic": "Canada job / LMIA / visa scams: the warning signs IRCC lists and how to protect yourself",
     "urls": ["https://www.canada.ca/en/immigration-refugees-citizenship/services/protect-fraud.html"],
     "fits": ["G", "E"], "kw": "SAFE"},
    {"key": "ee-categories", "topic": "Express Entry category-based draws: which job categories get priority (healthcare, STEM, trades, French...)",
     "urls": ["https://www.canada.ca/en/immigration-refugees-citizenship/services/immigrate-canada/express-entry/rounds-invitations/category-based-selection.html"],
     "fits": ["H", "E", "A"], "kw": "PR"},
    {"key": "pgwp", "topic": "PGWP eligibility: which students get a post-graduation work permit and the common mistakes",
     "urls": ["https://www.canada.ca/en/immigration-refugees-citizenship/services/study-canada/work/after-graduation/eligibility.html"],
     "fits": ["G", "F", "H"], "kw": "PGWP"},
    {"key": "ns-graduates", "topic": "Nova Scotia International Graduates in Demand stream: which courses (CCA / ECE) lead to PR",
     "urls": ["https://novascotiaimmigration.com/move-here/international-graduates-in-demand/"],
     "fits": ["F", "B"], "kw": "COURSE"},
    {"key": "aip", "topic": "Atlantic Immigration Program: PR with a job offer from an Atlantic Canada employer",
     "urls": ["https://www.canada.ca/en/immigration-refugees-citizenship/services/immigrate-canada/atlantic-immigration.html"],
     "fits": ["F", "B", "A"], "kw": "PR"},
    {"key": "rural", "topic": "Rural Community Immigration Pilot: PR through a job in a smaller Canadian community",
     "urls": ["https://www.canada.ca/en/immigration-refugees-citizenship/services/immigrate-canada/rural-franco-pilots/rural-immigration.html"],
     "fits": ["F", "A", "B"], "kw": "RURAL"},
    {"key": "caregivers", "topic": "Home care worker / caregiver pathways to Canada PR",
     "urls": ["https://www.canada.ca/en/immigration-refugees-citizenship/services/immigrate-canada/caregivers.html"],
     "fits": ["F", "B", "G"], "kw": "CARE"},
    {"key": "ccb", "topic": "Canada Child Benefit for newcomer families: who gets it and how it is calculated",
     "urls": ["https://www.canada.ca/en/revenue-agency/services/child-family-benefits/canada-child-benefit-overview.html"],
     "fits": ["B", "H"], "kw": "CCB"},
    {"key": "crs", "topic": "Express Entry CRS score: what gives the most points and how people raise it",
     "urls": ["https://www.canada.ca/en/immigration-refugees-citizenship/services/immigrate-canada/express-entry/check-score.html"],
     "fits": ["E", "H", "G"], "kw": "CRS"},
    {"key": "spouse-owp", "topic": "Open work permit for spouses: who qualifies under the current rules",
     "urls": ["https://www.canada.ca/en/immigration-refugees-citizenship/services/work-canada/permit/temporary/open-work-permit-spouse.html"],
     "fits": ["G", "B", "F"], "kw": "SPOUSE"},
]
BROWSER_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/126.0 Safari/537.36", "Accept-Language": "en-CA,en;q=0.9"}


def page_text(url: str, limit: int = 9000) -> str:
    r = requests.get(url, headers=BROWSER_UA, timeout=25)
    r.raise_for_status()
    t = re.sub(r"(?is)<(script|style|nav|header|footer)[^>]*>.*?</\1>", " ", r.text)
    m = re.search(r"(?is)<main[^>]*>(.*)</main>", t)
    t = html.unescape(re.sub(r"<[^>]+>", " ", m.group(1) if m else t))
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit]


def evergreen_pick(used: set[str]) -> tuple[dict[str, Any], str, str] | None:
    """Today's evergreen topic (rotates by date) whose official page could be read, plus a pattern it fits."""
    start = NOW_IST.toordinal() % len(EVERGREEN)
    for item in EVERGREEN[start:] + EVERGREEN[:start]:
        free = [p for p in item["fits"] if p not in used]
        if not free:
            continue
        try:
            text = "\n\n".join(f"OFFICIAL PAGE {u}:\n{page_text(u)}" for u in item["urls"])
        except Exception as exc:
            log(f"[EVERGREEN] skip {item['key']}: {exc}")
            continue
        if len(text) < 600:
            continue
        p = day_rotation(free)[0]
        used.add(p)
        log(f"[EVERGREEN] {item['key']} with pattern {p}")
        return item, text, p
    return None


def evergreen_topic(item: dict[str, Any]) -> str:
    return (f"EDUCATIONAL TOPIC (evergreen, not news): {item['topic']}.\nUse ONLY facts that appear in the official page "
            f"text below (copy numbers exactly; if a number is not there, do not give one). Say the rules apply "
            f"'as per the official IRCC / government page today'. Suggested comment keyword: {item['kw']}.\n"
            f"Official links to DM: {', '.join(item['urls'])}")


def jobs_topic(jobs: list[dict[str, Any]], scope: str) -> str:
    who = "Indians applying from India" if scope == "india" else "people already in Canada on PGWP / work permit / PR"
    lines = [f"- {j.get('company')}: {j.get('role')} ({j.get('location')}, {j.get('it_or_non_it')}, {j.get('level')}; "
             f"{j.get('who_can_apply')}; salary {j.get('salary') or 'n/a'}; experience {j.get('experience') or 'n/a'}) {j.get('link')}" for j in jobs[:10]]
    return (f"{len(jobs)} real Canada Job Bank postings that are OPEN NOW (still accepting applications), open to {who}, IT and non-IT, freshers and "
            f"experienced. Use ONLY these jobs and numbers; tell viewers to check the Job Bank link and apply only "
            f"on official sites, and warn that paying anyone for an LMIA is illegal:\n" + "\n".join(lines))


# =============================================================================
# 6. DOC + EMAIL
# =============================================================================
def google_creds():
    return service_account.Credentials.from_service_account_info(
        json.loads(GOOGLE_SERVICE_ACCOUNT_JSON), scopes=["https://www.googleapis.com/auth/documents"])


def script_block(n: int, label: str, s: dict[str, Any] | None, links: list[str]) -> str:
    if not s:
        return f"SCRIPT {n} — {label}\nNothing strong enough today.\n\n"
    facts = "\n".join(f"  - {f}" for f in s.get("key_facts", []))
    fs = [u for u in s.get("fact_sources", []) if "vertexaisearch" not in u and "news.google.com" not in u]
    srcs = "\n".join(f"  - {u}" for u in (fs + links)[:8])
    dm = "\n".join(f"  - {u}" for u in s.get("official_links_to_dm", []))
    return (f"SCRIPT {n} — {label}\nTOPIC: {s.get('title', '')}  ({len(s.get('script', ''))} chars)\n"
            f"Comment keyword: {s.get('comment_keyword', '')}\n\n"
            f"{s.get('script', '').strip()}\n\nCAPTION:\n{s.get('caption', '').strip()}\n\n"
            f"Links to DM:\n{dm or '  (use the sources below)'}\nKey facts:\n{facts}\nSources / references:\n{srcs}\n\n")


def jobs_block(title: str, jobs: list[dict[str, Any]]) -> str:
    if not jobs:
        return f"{title}\n  (none found today)\n\n"
    rows = [f"  • {j.get('company')} — {j.get('role')} | {j.get('location')} | {j.get('it_or_non_it')} | "
            f"{j.get('level')} | {j.get('who_can_apply')}"
            + (f" | {j['salary']}" if j.get("salary") else "") + (f" | exp: {j['experience']}" if j.get("experience") else "")
            + f"\n    {j.get('link')}" for j in jobs]
    return f"{title}\n" + "\n".join(rows) + "\n\n"


def stories_block(stories: list[dict[str, Any]]) -> str:
    if not stories:
        return "ALL STORIES TODAY\n  (none)\n\n"
    out = ["ALL STORIES TODAY (score /10)"]
    for i, s in enumerate(stories, 1):
        yt = "; ".join(f"{v['channel']} {v['views']:,} views" for v in s.get("yt", [])[:2])
        out.append(f"  {i}. [{s.get('score')}/10] [{s.get('pattern', 'none')}] [{s.get('category')}] {s.get('headline')}\n"
                   f"     {s.get('what_happened', '')}\n     Why it matters: {s.get('why_it_matters', '')}\n"
                   f"     Outlets: {', '.join(s.get('outlets', [])[:6]) or '-'}" + (f" | YouTube: {yt}" if yt else "")
                   + "".join(f"\n     {u}" for u in s.get("links", [])[:2]))
    return "\n".join(out) + "\n\n"


def write_doc(creds, text: str) -> None:
    """Step 1: wipe the WHOLE Doc and check it is empty. Step 2: write today's scripts. Nothing old is kept."""
    docs = build("docs", "v1", credentials=creds).documents()
    end = docs.get(documentId=CANADA_DOC_ID).execute()["body"]["content"][-1]["endIndex"]
    if end > 2:
        docs.batchUpdate(documentId=CANADA_DOC_ID, body={"requests": [
            {"deleteContentRange": {"range": {"startIndex": 1, "endIndex": end - 1}}}]}).execute()
    left = docs.get(documentId=CANADA_DOC_ID).execute()["body"]["content"][-1]["endIndex"]
    if left > 2:
        raise RuntimeError(f"Doc not empty after clearing (endIndex {left}); not writing so nothing gets mixed")
    log("[DOC] whole Doc cleared")
    docs.batchUpdate(documentId=CANADA_DOC_ID, body={"requests": [
        {"insertText": {"location": {"index": 1}, "text": text}}]}).execute()
    log("[DOC] today's scripts written")


def send_email(lines: list[str]) -> None:
    if not (GMAIL_ADDRESS and GMAIL_APP_PASSWORD and RECIPIENT_EMAIL):
        log("[EMAIL] skipped (no Gmail secrets)")
        return
    html = (f"<div style='font-family:Arial;line-height:1.6;color:#111'><h2>Canada-India Brief — {TODAY}</h2>"
            + "".join(f"<p>{l}</p>" for l in lines) + f"<hr/><p><a href='{DOC_URL}'>Open today's scripts (Doc)</a></p></div>")
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = f"Canada-India Brief — {TODAY}", GMAIL_ADDRESS, RECIPIENT_EMAIL
    msg.attach(MIMEText(html, "html"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
        server.sendmail(GMAIL_ADDRESS, [RECIPIENT_EMAIL], msg.as_string())
    log(f"[EMAIL] sent to {RECIPIENT_EMAIL}")


# =============================================================================
# MAIN
# =============================================================================
def main() -> None:
    log(f"[START] {NOW_IST.isoformat()} | window {HOURS} h")
    theme = todays_theme()
    log(f"[THEME] today's Job Bank theme: {theme['name']}")
    kind = "IT" if theme["name"] in ("IT", "BTech / Engineering") else "Non-IT"
    jobs_india, jobs_canada = safe(collect_jobs, [(w, kind) for w in theme["searches"]], default=([], [])) or ([], [])

    used: set[str] = set()  # patterns already used today: every script gets a different one
    slots: list[tuple[str, dict[str, Any] | None, list[str]]] = []

    # 1) ONE FAMOUS company trending on the internet, hiring in Canada (+ India) - Pattern D
    spot = safe(trending_company, default=None)
    if spot:
        p = pick_pattern("company", used)
        lab = f"Trending: {spot['company']} is hiring - Canada" + (" + India" if spot["india"] else "")
        s = write_script("jobs", company_topic(spot), example=EXAMPLE_COMPANY, pattern=p)
        slots.append((f"{lab} | {pattern_label(p)}", s, [spot["careers"]] + [x["link"] for x in spot["canada"][:5]]))
    else:
        slots.append(("Trending company hiring", None, []))

    # 2) Job Bank: ONE job theme per day (BTech, Healthcare, Bank, IT, ...) - Pattern J (user's reel DgQey4dh9z6)
    p = pick_pattern("jobs", used, salt=1)
    picks = india_jobs_pick(jobs_india, 3, by_pay=theme.get("sort") == "pay")
    theme_line = (f"TODAY'S THEME: {theme['name']} jobs in Canada (every job below is a {theme['name']} job; the hook "
                  f"must name the theme, e.g. 'Canada lo {theme['name']} jobs kosam chustunara?'). "
                  f"Comment keyword: {theme['kw']}.\n")
    if picks:
        lab = f"{theme['name']} jobs in Canada - apply from India (no work permit needed to apply)"
        s = write_script("jobs", theme_line + india_jobs_topic(picks), example=EXAMPLE_JOBS, pattern=p)
        slots.append((f"{lab} | {pattern_label(p)}", s, [x["link"] for x in picks]))
    elif jobs_canada:
        lab = f"{theme['name']} jobs for PGWP / PR / work-permit holders"
        s = write_script("jobs", theme_line + jobs_topic(jobs_canada, "canada"), pattern=p)
        slots.append((f"{lab} | {pattern_label(p)}", s, [x["link"] for x in jobs_canada[:6]]))
    else:
        used.discard(p)
        slots.append((f"{theme['name']} jobs", None, []))

    # 3) TOP 10-100 companies actively hiring for tech jobs in Canada (official boards) - Pattern L (reel DfizOyWOR_z)
    hiring = safe(tech_hiring_list, default=[]) or []
    if len(hiring) >= 10:
        p = pick_pattern("list", used)
        s = write_script("jobs", list_topic(hiring), example=EXAMPLE_LIST, pattern=p)
        if s is not None:
            s["official_links_to_dm"] = [c["careers"] for c in hiring]
        slots.append((f"Top {len(hiring)} companies hiring for tech jobs in Canada | {pattern_label(p)}", s,
                      [c["careers"] for c in hiring[:5]]))
    else:
        slots.append(("Top companies hiring for tech jobs in Canada", None, []))

    lineup = ", ".join(f"{(s or {}).get('pattern') or '-'}" for _, s, _ in slots)
    log(f"[SCRIPTS] {len(slots)} scripts, patterns today: {lineup}")
    text = ("==================================================\n"
            f"CANADA-INDIA DAILY — {NOW_IST.strftime('%d %b %Y, %I:%M %p IST')}\n"
            f"{len(slots)} scripts: trending company | {theme['name']} jobs | top tech companies list "
            f"(patterns: {lineup})\n"
            "==================================================\n\n"
            + "".join(script_block(i, lab, s, links) for i, (lab, s, links) in enumerate(slots, 1))
            + (f"{spot['company'].upper()} - CANADA + INDIA ROLES (official)\n"
               + "".join(f"  • [CANADA] {x['role']} | {x['location']} | posted {x['posted']}\n    {x['link']}\n" for x in spot["canada"])
               + "".join(f"  • [INDIA] {x['role']} | {x['location']} | posted {x['posted']}\n    {x['link']}\n" for x in spot["india"])
               + "\n" if spot else "")
            + (f"TOP {len(hiring)} COMPANIES HIRING FOR TECH JOBS IN CANADA (the DM sheet, official boards, last "
               f"{COMPANY_DAYS} days)\n"
               + "".join(f"  {i}. {c['company']} — {c['count']} roles | {', '.join(c['cities']) or '-'} | {c['careers']}\n"
                         for i, c in enumerate(hiring, 1)) + "\n" if hiring else "")
            + jobs_block(f"{theme['name'].upper()} JOBS OPEN TO INDIANS FROM INDIA", jobs_india)
            + jobs_block(f"{theme['name'].upper()} JOBS FOR PEOPLE IN CANADA (PGWP / PR / WORK PERMIT)", jobs_canada)
            + "\n")
    safe(write_doc, google_creds(), text)
    safe(send_email, [f"<b>Script {i} ({lab}):</b> {(s or {}).get('title', 'nothing strong today')}"
                      for i, (lab, s, _) in enumerate(slots, 1)]
         + [f"Trending company: {spot['company'] if spot else '-'}. Theme: {theme['name']}. Tech companies listed: "
            f"{len(hiring)}."])
    log("[DONE]")


if __name__ == "__main__":
    main()
