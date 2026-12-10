import json, os, re, time
from pathlib import Path
from urllib.parse import urlparse
import requests

SHOPIFY_STORES = [  # add more base URLs here
    "https://www.gamenerdz.com",
    "https://forgeandfiregaming.com",
    "https://www.smokeandmirrorshobby.com",
]
EBAY_QUERIES = ["pokemon elite trainer box", "pokemon booster"]
LIMITS = {"etb": 50.0, "bundle": 27.0, "pack": 4.5, "box": 130.0}
RESALE = {**LIMITS, "etb": 38.0}  # eBay: item + shipping
EXCLUDE = re.compile(r"\b(empty|box only|no packs|codes?|sleeves|dice|resealed|damaged|japanese|korean|chinese|proxy|custom)\b", re.I)
POKE = re.compile(r"pok.{1,2}mon", re.I)
KINDS = [(k, re.compile(p)) for k, p in (
    ("etb", r"elite trainer|\betb\b"),
    ("bundle", r"booster bundle"),
    ("box", r"booster box|booster display|display box"),
    ("pack", r"\bbooster\b|\bpacks?\b"),
)]
RETAILERS = {"target.com": "Target", "bestbuy.com": "Best Buy", "walmart.com": "Walmart",
             "gamestop.com": "GameStop", "macys.com": "Macy's", "pokemoncenter.com": "Pokémon Center"}
UA = "python:pkmn-deal-bot:v1.0 (by /u/pkmn_deal_bot)"
SHOP_UA = "Mozilla/5.0 (compatible; PKMNDealBot/1.0)"
SEEN_FILE = Path(__file__).with_name("seen.json")

S = requests.Session()
S.headers["User-Agent"] = UA
seen, found = {}, {}


def kind(title):
    t = title.lower()
    return next((k for k, p in KINDS if p.search(t)), None)


def ok(title, price, resale=False, loose=False):
    if EXCLUDE.search(title):
        return False
    k = kind(title)
    if k is None or price is None:
        return loose
    return price <= (RESALE if resale else LIMITS)[k]


def jget(url, **kw):
    r = S.get(url, timeout=20, **kw)
    r.raise_for_status()
    return r.json()


def add(key, title, src, price, url, color):
    if key in seen or key in found:
        return
    found[key] = {"title": title[:256], "url": url, "color": color, "fields": [
        {"name": "Store", "value": src[:1024], "inline": True},
        {"name": "Price", "value": price, "inline": True},
        {"name": "Link", "value": url[:1024]},
    ]}


def reddit():
    d = jget("https://www.reddit.com/r/PKMNTCGDeals/new.json?limit=25")
    for c in d["data"]["children"]:
        p = c["data"]
        t = p.get("title", "")
        flair = (p.get("link_flair_text") or "").lower()
        prices = [float(x.replace(",", "")) for x in re.findall(r"\$\s?(\d[\d,]*(?:\.\d\d)?)", t)]
        price = min(prices) if prices else None
        if p.get("stickied") or re.search(r"expired|sold out|\boos\b", flair) or not ok(t, price, loose=True):
            continue
        link = p.get("url_overridden_by_dest") or ""
        if not link.startswith("http"):
            link = "https://www.reddit.com" + p["permalink"]
        host = urlparse(link).netloc.lower()
        store = next((v for k, v in RETAILERS.items() if k in host), host.removeprefix("www."))
        add("reddit:" + p["id"], t, f"r/PKMNTCGDeals · {store}",
            f"${price:.2f}" if price is not None else "See post", link, 0xFF4500)


def shops():
    for base in SHOPIFY_STORES:
        try:
            base = base.rstrip("/")
            host = urlparse(base).netloc.removeprefix("www.")
            d = jget(base + "/products.json", params={"limit": 50}, headers={"User-Agent": SHOP_UA})
            for p in d.get("products", []):
                hay = " ".join([p.get("title", ""), p.get("vendor", ""), p.get("product_type", ""), str(p.get("tags", ""))])
                if not POKE.search(hay):
                    continue
                for v in p.get("variants", []):
                    key = f"shop:{host}:{v['id']}"
                    if not v.get("available"):
                        seen.pop(key, None)  # re-alert on next restock
                        continue
                    t = p["title"] + ("" if v.get("title") in (None, "Default Title") else " - " + v["title"])
                    price = float(v["price"])
                    if ok(t, price):
                        add(key, t, host, f"${price:.2f}", f"{base}/products/{p['handle']}?variant={v['id']}", 0x2ECC71)
        except Exception as e:
            print(f"shop {base} failed: {e}")


def ebay():
    cid, sec = os.getenv("EBAY_CLIENT_ID", "").strip(), os.getenv("EBAY_CLIENT_SECRET", "").strip()
    if not (cid and sec):
        return
    r = S.post("https://api.ebay.com/identity/v1/oauth2/token", auth=(cid, sec), timeout=20,
               data={"grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"})
    r.raise_for_status()
    h = {"Authorization": "Bearer " + r.json()["access_token"], "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"}
    for q in EBAY_QUERIES:
        try:
            d = jget("https://api.ebay.com/buy/browse/v1/item_summary/search", headers=h, params={
                "q": q, "limit": 50, "sort": "newlyListed",
                "filter": "buyingOptions:{FIXED_PRICE},conditions:{NEW}"})
            for i in d.get("itemSummaries", []):
                t, pr = i.get("title", ""), i.get("price", {})
                if pr.get("currency") != "USD" or not POKE.search(t):
                    continue
                try:
                    ship = float(i["shippingOptions"][0]["shippingCost"]["value"])
                except (KeyError, IndexError, TypeError, ValueError):
                    ship = 0.0
                item = float(pr["value"])
                total = item + ship
                if ok(t, total, resale=True):
                    txt = f"${total:.2f}" + (f" (${item:.2f} + ${ship:.2f} ship)" if ship else "")
                    add("ebay:" + i["itemId"], t, "eBay", txt, i["itemWebUrl"], 0x0064D2)
        except Exception as e:
            print(f"ebay '{q}' failed: {e}")


def send(hook, embeds):
    for _ in range(3):
        try:
            r = S.post(hook, json={"username": "PKMN Deals", "embeds": embeds}, timeout=20)
        except requests.RequestException as e:
            print(f"discord error: {e}")
            return False
        if r.status_code == 429:
            try:
                wait = float(r.json().get("retry_after") or r.headers.get("Retry-After") or 2)
            except Exception:
                wait = 2
            time.sleep(min(wait, 30))
            continue
        if r.ok:
            return True
        print(f"discord {r.status_code}: {r.text[:200]}")
        return False
    return False


def main():
    try:
        seen.update(dict.fromkeys(json.loads(SEEN_FILE.read_text())))
    except Exception:
        pass
    for fn in (reddit, shops, ebay):
        try:
            fn()
        except Exception as e:
            print(f"{fn.__name__} failed: {e}")
    hook = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if found and not hook:
        print("DISCORD_WEBHOOK_URL missing")
    items = list(found.items())
    for i in range(0, len(items), 10):
        if i:
            time.sleep(1)
        chunk = items[i:i + 10]
        if hook and send(hook, [e for _, e in chunk]):
            seen.update(dict.fromkeys(k for k, _ in chunk))
    SEEN_FILE.write_text(json.dumps(list(seen)[-500:], indent=1))
    print(f"alerts queued: {len(items)}")


if __name__ == "__main__":
    main()
