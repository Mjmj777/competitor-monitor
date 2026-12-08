"""
monitor.py
========================================================
يفحص مواقع العروض وفيدات السوشيال ميديا، ويبني ملف data.json
اللي تقرأ منه صفحة index.html كل التحديثات.

ما يرسل أي تنبيه خارجي (لا تيليجرام ولا إيميل) - كل شي يظهر
داخل الصفحة نفسها فقط.

الحالة (كل شي شفناه قبل + وقت أول ما شفناه) تنحفظ بـ state.json
عشان "الجديد" يبقى معلّم لفترة ثابتة (new_badge_hours بالإعدادات)
بغض النظر متى تفتح الصفحة.
========================================================
"""

import json
import hashlib
from pathlib import Path
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup
import feedparser

BASE_DIR = Path(__file__).parent
CONFIG_PATH = BASE_DIR / "config.json"
STATE_PATH = BASE_DIR / "state.json"
DATA_PATH = BASE_DIR / "data.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    )
}

PLATFORM_LABELS = {
    "x": "اكس",
    "facebook": "فيسبوك",
    "instagram": "انستقرام",
    "tiktok": "تيك توك",
}


# ---------------------------------------------------------------------------
# تحميل / حفظ
# ---------------------------------------------------------------------------

def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def load_state() -> dict:
    if STATE_PATH.exists():
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"items": {}}  # item_id -> {"first_seen": iso_timestamp, ...meta}


def save_state(state: dict) -> None:
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def item_id(link: str) -> str:
    return hashlib.sha256(link.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# مراقبة مواقع العروض
# ---------------------------------------------------------------------------

def extract_offer_links(html: str, base_url: str, keywords: list[str]) -> dict[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    found = {}
    for a_tag in soup.find_all("a", href=True):
        href = a_tag["href"]
        text = a_tag.get_text(strip=True)
        combined = f"{href} {text}".lower()
        if any(kw.lower() in combined for kw in keywords):
            full_url = requests.compat.urljoin(base_url, href)
            snippet = text if text else "(بدون نص ظاهر - افحص اللينك)"
            found[full_url] = snippet
    return found


def check_website(site: dict) -> list[dict]:
    """يرجع قائمة items (dict) موجودة حالياً بهذا الموقع."""
    name = site["name"]
    url = site["url"]
    keywords = site.get("keywords", ["عرض", "offer", "promo"])

    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"[تعذر الوصول] {name} ({url}): {e}")
        return []

    links = extract_offer_links(resp.text, url, keywords)

    items = []
    for link, snippet in links.items():
        items.append({
            "id": item_id(link),
            "source_type": "website",
            "platform": None,
            "competitor": name,
            "title": snippet[:120],
            "snippet": snippet[:280],
            "link": link,
        })
    return items


# ---------------------------------------------------------------------------
# مراقبة فيدات السوشيال ميديا
# ---------------------------------------------------------------------------

def check_social_feed(feed_cfg: dict) -> list[dict]:
    name = feed_cfg["name"]
    platform = feed_cfg.get("platform", "x")
    rss_url = feed_cfg["rss_url"]

    if not rss_url or "PUT_RSS_URL_HERE" in rss_url:
        return []

    parsed = feedparser.parse(rss_url)
    if parsed.bozo and not parsed.entries:
        print(f"[تعذر قراءة الفيد] {name}/{platform} ({rss_url}): {parsed.bozo_exception}")
        return []

    items = []
    for entry in parsed.entries:
        link = entry.get("link")
        if not link:
            continue
        title = entry.get("title", "منشور جديد")

        published = None
        pub = entry.get("published_parsed") or entry.get("updated_parsed")
        if pub:
            try:
                published = datetime(*pub[:6], tzinfo=timezone.utc).isoformat()
            except (TypeError, ValueError):
                published = None

        items.append({
            "id": item_id(link),
            "source_type": "social",
            "platform": platform,
            "competitor": name,
            "title": title[:120],
            "snippet": "",  # لا نعرض محتوى للسوشيال ميديا، بس لينك
            "link": link,
            "published": published,
        })
    return items


# ---------------------------------------------------------------------------
# التشغيل الرئيسي
# ---------------------------------------------------------------------------

def main():
    config = load_config()
    state = load_state()
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()

    all_items = []
    for site in config.get("websites", []):
        all_items.extend(check_website(site))
    for feed in config.get("social_feeds", []):
        all_items.extend(check_social_feed(feed))

    # تحديث first_seen بالحالة: إذا عنصر جديد ما شفناه قبل، نسجل وقته الحين.
    # أول تشغيلة (خط الأساس): كل الموجود حالياً يُعتبر "قديم" (baseline) ولا يظهر عليه "جديد".
    state_items = state.setdefault("items", {})
    first_run = not state.get("initialized")
    if first_run:
        for entry in state_items.values():
            entry["baseline"] = True

    output_items = []

    for item in all_items:
        iid = item["id"]
        if iid not in state_items:
            state_items[iid] = {"first_seen": now_iso, "baseline": first_run}
        item["first_seen"] = state_items[iid]["first_seen"]
        item["baseline"] = bool(state_items[iid].get("baseline", False))
        output_items.append(item)

    state["initialized"] = True

    # ترتيب: الأحدث أولاً (تاريخ نشر المنشور إن وُجد، وإلا أول ظهور)
    output_items.sort(key=lambda x: x.get("published") or x["first_seen"], reverse=True)

    data = {
        "generated_at": now_iso,
        "new_badge_hours": config.get("new_badge_hours", 24),
        "items": output_items,
    }

    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    save_state(state)

    print(f"تم. عدد العناصر: {len(output_items)}")


if __name__ == "__main__":
    main()
