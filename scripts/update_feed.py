import json
import re
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

UA = "Mozilla/5.0 (compatible; SEO-AI-Updates-GitHub/4.0)"

# SEO sources: existing sources are retained.
SEO_SOURCES = [
    {"name": "Search Engine Journal", "url": "https://www.searchenginejournal.com/feed/", "tags": ["SEO", "AI Search"]},
    {"name": "Google Search Central", "url": "https://developers.google.com/search/blog/feed.xml", "tags": ["Google", "SEO", "Technical"]},
    {"name": "Search Engine Roundtable", "url": "https://www.seroundtable.com/index.xml", "tags": ["Google", "SEO", "Technical"]},
    {"name": "Search Engine Land", "url": "https://searchengineland.com/feed", "tags": ["SEO", "Google", "AI Search"],
     "fallbacks": [
         ("Legacy RSS", "https://feeds.searchengineland.com/searchengineland"),
         ("Google News", "https://news.google.com/rss/search?q=" + urllib.parse.quote("site:searchengineland.com") + "&hl=en-US&gl=US&ceid=US:en"),
         ("Bing News", "https://www.bing.com/news/search?q=" + urllib.parse.quote("site:searchengineland.com") + "&format=rss"),
     ]},
]

# AI sources include official publishers and independent reporting.
# Where a publisher has no dependable public RSS feed, a site-restricted Google News RSS
# query is used as a fallback. Anthropic/Claude and Meta AI are handled this way.
AI_SOURCES = [
    {"name": "OpenAI", "url": "https://openai.com/news/rss.xml", "tags": ["AI", "OpenAI"]},
    {"name": "Google Gemini", "url": "https://blog.google/technology/ai/rss/", "tags": ["AI", "Gemini", "Google"],
     "fallbacks": [("Google News", "https://news.google.com/rss/search?q=" + urllib.parse.quote('site:blog.google/products-and-platforms/products/gemini') + "&hl=en-US&gl=US&ceid=US:en")]},
    {"name": "Anthropic / Claude", "url": "https://www.anthropic.com/news/rss.xml", "tags": ["AI", "Claude", "Anthropic"],
     "fallbacks": [("Google News", "https://news.google.com/rss/search?q=" + urllib.parse.quote('site:claude.com/resources/articles OR site:anthropic.com/news') + "&hl=en-US&gl=US&ceid=US:en")]},
    {"name": "Google DeepMind", "url": "https://deepmind.google/blog/rss.xml", "tags": ["AI", "Research", "Google"]},
    {"name": "Hugging Face", "url": "https://huggingface.co/blog/feed.xml", "tags": ["AI", "Open Source"]},
    {"name": "NVIDIA", "url": "https://blogs.nvidia.com/feed/", "tags": ["AI", "Technology"]},
    {"name": "Mistral AI", "url": "https://mistral.ai/news/rss", "tags": ["AI", "Models"]},
    {"name": "Meta AI", "url": "https://ai.meta.com/blog/rss/", "tags": ["AI", "Research", "Meta"],
     "fallbacks": [("Google News", "https://news.google.com/rss/search?q=" + urllib.parse.quote("site:ai.meta.com/blog") + "&hl=en-US&gl=US&ceid=US:en")]},
    {"name": "Microsoft Research", "url": "https://www.microsoft.com/en-us/research/feed/", "tags": ["AI", "Research", "Microsoft"]},
    {"name": "AWS Machine Learning", "url": "https://aws.amazon.com/blogs/machine-learning/feed/", "tags": ["AI", "Machine Learning", "AWS"]},
    {"name": "TechCrunch AI", "url": "https://techcrunch.com/category/artificial-intelligence/feed/", "tags": ["AI", "Industry", "News"]},
    {"name": "MIT Technology Review", "url": "https://www.technologyreview.com/topic/artificial-intelligence/feed", "tags": ["AI", "Research", "News"]},
]

SOURCE_LIMITS = {"Search Engine Land": 20}
MAX_ITEMS = 250
MAX_IMAGE_FALLBACKS = 60

def clean(value):
    value = value or ""
    value = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", value, flags=re.S)
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()

def local_name(tag):
    return tag.split("}")[-1].lower()

def child_text(node, wanted):
    wanted = {x.lower() for x in wanted}
    for child in list(node):
        if local_name(child.tag) in wanted:
            if local_name(child.tag) == "link" and child.attrib.get("href"):
                return child.attrib["href"]
            return "".join(child.itertext())
    return ""

def child_attr(node, wanted, attr):
    wanted = {x.lower() for x in wanted}
    for child in list(node):
        if local_name(child.tag) in wanted and child.attrib.get(attr):
            return child.attrib[attr]
    return ""

def normalize_image_url(url, base_url=""):
    url = (url or "").strip().replace("&amp;", "&")
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    elif base_url:
        url = urllib.parse.urljoin(base_url, url)
    parsed = urllib.parse.urlparse(url)
    return url if parsed.scheme in {"http", "https"} and parsed.netloc else ""

def extract_image(node, article_url=""):
    for child in node.iter():
        tag = local_name(child.tag)
        if tag not in {"thumbnail", "content", "enclosure", "image"}:
            continue
        mime = (child.attrib.get("type") or child.attrib.get("medium") or "").lower()
        candidate = child.attrib.get("url") or child.attrib.get("href") or child.attrib.get("src") or ""
        if candidate and (tag in {"thumbnail", "image"} or "image" in mime or not mime):
            candidate = normalize_image_url(candidate, article_url)
            if candidate:
                return candidate
    for child in node.iter():
        if local_name(child.tag) not in {"description", "summary", "encoded", "content"}:
            continue
        fragment = ET.tostring(child, encoding="unicode", method="xml")
        fragment = fragment.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
        match = re.search(r'<img\b[^>]*(?:src|data-src|data-original|data-lazy-src|srcset)=["\']([^"\']+)["\']', fragment, re.I)
        if match:
            candidate = match.group(1)
            if "srcset" in match.group(0).lower():
                candidate = candidate.split(",")[0].strip().split(" ")[0]
            candidate = normalize_image_url(candidate, article_url)
            if candidate:
                return candidate
    return ""

def parse_date(value):
    value = clean(value)
    if not value:
        return datetime.now(timezone.utc).isoformat()
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()
    except Exception:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).isoformat()
        except Exception:
            return datetime.now(timezone.utc).isoformat()

def fetch_bytes(url, timeout=25):
    request = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, text/html, */*",
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(), response.headers.get("content-type", "")

def parse_xml(raw, source, category, tags):
    root = ET.fromstring(raw)
    nodes = [n for n in root.iter() if local_name(n.tag) in {"item", "entry"}]
    items = []
    for node in nodes:
        title = clean(child_text(node, {"title"}))
        link = child_text(node, {"link"}).strip()
        if not link:
            for child in list(node):
                if local_name(child.tag) == "link" and child.attrib.get("href"):
                    link = child.attrib["href"].strip()
                    break
        date = child_text(node, {"pubdate", "published", "updated", "date"})
        description = clean(child_text(node, {"description", "summary", "encoded", "content"}))
        if title and link:
            # Google News appends the publisher name to the headline.
            if "news.google.com" in link:
                title = re.sub(r"\s+-\s+[^-]+$", "", title).strip()
            items.append({
                "title": title, "link": link, "date": parse_date(date),
                "description": description, "image": extract_image(node, link),
                "source": source, "category": category, "tags": tags,
            })
    return items

def extract_meta_image(raw, base_url):
    text = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else raw
    patterns = [
        r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image(?::secure_url)?["\']',
        r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image(?::src)?["\']',
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            candidate = normalize_image_url(match.group(1), base_url)
            if candidate:
                return candidate
    match = re.search(r'"image"\s*:\s*(?:"([^"]+)"|\[\s*"([^"]+)"|\{[^}]*"url"\s*:\s*"([^"]+)")', text, re.I | re.S)
    if match:
        candidate = next((x for x in match.groups() if x), "").replace("\\/", "/")
        return normalize_image_url(candidate, base_url)
    return ""

def resolve_url(url):
    try:
        request = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(request, timeout=12) as response:
            return response.geturl()
    except Exception:
        return url

def fetch_source(source, category):
    name, url, tags = source["name"], source["url"], source["tags"]
    errors = []
    try:
        raw, _ = fetch_bytes(url)
        items = parse_xml(raw, name, category, tags)
        if items:
            return items, {"name": name, "category": category, "ok": True, "count": len(items), "method": "RSS"}
        errors.append("RSS returned no articles")
    except Exception as exc:
        errors.append(f"RSS: {exc}")

    for method, fallback_url in source.get("fallbacks", []):
        try:
            raw, _ = fetch_bytes(fallback_url)
            items = parse_xml(raw, name, category, tags)
            if items:
                # Keep only results that resolve to the publisher's site where possible.
                if "news.google.com" in fallback_url and name == "Search Engine Land":
                    items = [x for x in items if "searchengineland.com" in resolve_url(x["link"]).lower()]
                if items:
                    return items, {"name": name, "category": category, "ok": True, "count": len(items), "method": method, "fallback": True}
            errors.append(f"{method}: no articles parsed")
        except Exception as exc:
            errors.append(f"{method}: {exc}")
    return [], {"name": name, "category": category, "ok": False, "count": 0, "method": "RSS/fallback", "error": " | ".join(errors)}

all_items, states = [], []
for category, sources in (("SEO", SEO_SOURCES), ("AI", AI_SOURCES)):
    for source in sources:
        items, state = fetch_source(source, category)
        limit = SOURCE_LIMITS.get(source["name"])
        if limit:
            items = sorted(items, key=lambda x: x["date"], reverse=True)[:limit]
            state["count"] = len(items)
            state["limited_to"] = limit
        all_items.extend(items)
        states.append(state)

# Deduplicate by canonical URL; retain the newest item if a URL appears twice.
unique = {}
for item in all_items:
    key = item["link"].split("?")[0].rstrip("/")
    if key not in unique or item["date"] > unique[key]["date"]:
        unique[key] = item
items = sorted(unique.values(), key=lambda x: x["date"], reverse=True)[:MAX_ITEMS]

# Thumbnail lookup is best-effort and never blocks article collection.
image_fallback_attempts = image_fallback_found = 0
for item in items:
    if item.get("image") or image_fallback_attempts >= MAX_IMAGE_FALLBACKS:
        continue
    image_fallback_attempts += 1
    try:
        request = urllib.request.Request(item["link"], headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"})
        with urllib.request.urlopen(request, timeout=7) as response:
            page_url = response.geturl()
            if "html" not in response.headers.get("content-type", "").lower():
                continue
            raw_page = response.read(1_500_000)
        image_url = extract_meta_image(raw_page, page_url)
        if image_url:
            item["image"] = image_url
            image_fallback_found += 1
    except Exception:
        continue

data = {
    "updatedAt": datetime.now(timezone.utc).isoformat(),
    "items": items,
    "sources": states,
    "summary": {
        "SEO": sum(1 for x in items if x["category"] == "SEO"),
        "AI": sum(1 for x in items if x["category"] == "AI"),
    },
}
Path("data.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

print(f"Collected {len(items)} unique articles: {data['summary']['SEO']} SEO, {data['summary']['AI']} AI.")
print(f"Articles with image URLs: {sum(1 for x in items if x.get('image'))}/{len(items)}")
print(f"Article-page image fallback: {image_fallback_found} found from {image_fallback_attempts} attempts.")
for state in states:
    status = "OK" if state["ok"] else "FAILED"
    print(f'{state["category"]} | {state["name"]}: {status} ({state["count"]}) via {state["method"]}')
    if state.get("error"):
        print("  ", state["error"])
if not items:
    raise SystemExit("No articles were collected; refusing to overwrite the feed with an empty result.")
