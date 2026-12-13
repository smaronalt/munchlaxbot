import json, os, random, re, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse
import requests

STORES_FILE = Path(__file__).with_name("stores.txt")


FOREIGN_HOSTS = set()  # stores tagged "!foreign" in stores.txt: never sent to the English channel


def load_stores():
    try:
        lines = STORES_FILE.read_text().splitlines()
    except Exception as e:
        print(f"could not read {STORES_FILE.name}: {e}")
        return []
    stores, keys = [], set()
    for line in lines:
        parts = line.split("#", 1)[0].split()
        if not parts:
            continue
        u = parts[0]
        if not u.startswith("http"):
            u = "https://" + u
        u = re.sub(r"/products\.json.*$", "", u).rstrip("/")
        p = urlparse(u)
        key = p.netloc.lower().removeprefix("www.") + p.path.lower()
        if "!foreign" in [x.lower() for x in parts[1:]]:
            FOREIGN_HOSTS.add(p.netloc.lower().removeprefix("www."))
        if key not in keys:
            keys.add(key)
            stores.append(u)
    return stores


SHOPIFY_STORES = load_stores()  # edit stores.txt to add or remove stores
EBAY_QUERIES = ["pokemon elite trainer box", "pokemon booster"]
LIMITS = {"etb": 67.5, "bundle": 44.0, "pack": 4.0, "box": 190.0}
RESALE = {**LIMITS, "etb": 38.0}  # eBay: item + shipping
ALLOW_FOREIGN = True  # False = skip Japanese/Korean/Chinese/Indonesian/etc. listings
LANGS = r"japanese|korean|chinese|indonesian|thai|german|french|italian|spanish|portuguese|russian"
EXCLUDE = re.compile(
    r"\b(empty|box only|no packs|codes?|sleeves?|dice|resealed|damaged|proxy|custom"
    r"|acrylic|holder|case|magnetic|stand|protector|binder|playmat|mat|toploader|top loader|storage"
    r"|plush|figure|pin|sticker|poster|bag|lanyard|gift card|coupon|ticket"
    r"|pre-?order spot|league|private access|test)\b", re.I)
EXCLUDE_LANG = re.compile(r"\b(" + LANGS + r")\b|\(j\)", re.I)
MINS = {"etb": 25.0, "bundle": 15.0, "pack": 2.0, "box": 60.0}  # prices below this are almost certainly not the real product
POKE = re.compile(r"pok.{1,2}mon", re.I)
KINDS = [(k, re.compile(p)) for k, p in (
    ("etb", r"elite trainer|\betb\b"),
    ("bundle", r"booster bundle"),
    ("box", r"booster box|booster display|display box"),
    ("pack", r"\bbooster\b|\bpacks?\b"),
)]
UA = "Mozilla/5.0 (compatible; PKMNDealBot/1.0)"
SHOP_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
SHOP_HEADERS = {"User-Agent": SHOP_UA, "Accept": "application/json,text/plain,*/*", "Accept-Language": "en-US,en;q=0.9"}
SEEN_FILE = Path(__file__).with_name("seen.json")
SEEN_TTL_HOURS = 72  # alerted items are forgotten after this long, so still-in-stock deals alert again

S = requests.Session()
S.headers["User-Agent"] = UA
seen, found, english = {}, {}, set()


def kind(title):
    t = title.lower()
    return next((k for k, p in KINDS if p.search(t)), None)


def ok(title, price, resale=False):
    if EXCLUDE.search(title) or (not ALLOW_FOREIGN and EXCLUDE_LANG.search(title)):
        return False
    k = kind(title)
    if k is None or price is None:
        return False
    return MINS[k] <= price <= (RESALE if resale else LIMITS)[k]


def jget(url, **kw):
    r = S.get(url, timeout=20, **kw)
    r.raise_for_status()
    return r.json()


def forget(key):  # item went out of stock: let it alert again on restock
    seen.pop(key, None)
    seen.pop("en:" + key, None)


def add(key, title, src, price, url, color, is_english=True):
    if key in found:
        return
    if is_english:
        english.add(key)
    found[key] = {"title": title[:256], "url": url, "color": color, "fields": [
        {"name": "Store", "value": src[:1024], "inline": True},
        {"name": "Price", "value": price, "inline": True},
        {"name": "Link", "value": url[:1024]},
    ]}


def fetch_shop(base):
    url = base.rstrip("/") + "/products.json"
    time.sleep(random.uniform(0, 1.5))  # spread requests out a little
    for attempt in range(2):
        try:
            r = S.get(url, params={"limit": 250}, headers=SHOP_HEADERS, timeout=20)
            if r.status_code in (403, 429, 503) and attempt == 0:
                time.sleep(3 + random.random() * 2)  # one retry for blocks / rate limits
                continue
            r.raise_for_status()
            return base, r.json()
        except Exception as e:
            if attempt == 1 or isinstance(e, requests.HTTPError) or not isinstance(e, requests.RequestException):
                print(f"shop {base} failed: {e}")
                break
    return base, None


def shops():
    with ThreadPoolExecutor(4) as ex:
        results = list(ex.map(fetch_shop, SHOPIFY_STORES))
    good = sum(1 for _, d in results if d)
    print(f"shops: {good}/{len(results)} reachable")
    if SHOPIFY_STORES and not good:
        print("WARNING: every store failed - the stores may be blocking this server (or stores.txt is missing)")
    for base, d in results:
        if not d:
            continue
        try:
            base = base.rstrip("/")  # store root or a /collections/<handle> URL
            u = urlparse(base)
            root, host = f"{u.scheme}://{u.netloc}", u.netloc.removeprefix("www.")
            n_stock = n_kind = n_ok = 0  # per-store stats for the log
            for p in d.get("products", []):
                hay = " ".join([p.get("title", ""), p.get("vendor", ""), p.get("product_type", ""), str(p.get("tags", ""))])
                if not POKE.search(hay):
                    continue
                for v in p.get("variants", []):
                    key = f"shop:{host}:{v['id']}"
                    if not v.get("available"):
                        forget(key)
                        continue
                    t = p["title"] + ("" if v.get("title") in (None, "Default Title") else " - " + v["title"])
                    price = float(v["price"])
                    n_stock += 1
                    n_kind += bool(kind(t)) and not EXCLUDE.search(t)
                    if ok(t, price):
                        n_ok += 1
                        add(key, t, host, f"${price:.2f}", f"{root}/products/{p['handle']}?variant={v['id']}", 0x2ECC71,
                            is_english=host.lower() not in FOREIGN_HOSTS and not EXCLUDE_LANG.search(t))
            print(f"shop {host}: {n_stock} pokemon in stock, {n_kind} look like etb/pack/box, {n_ok} pass price limits")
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
                    add("ebay:" + i["itemId"], t, "eBay", txt, i["itemWebUrl"], 0x0064D2, is_english=not EXCLUDE_LANG.search(t))
        except Exception as e:
            print(f"ebay '{q}' failed: {e}")


def bestbuy():
    key = os.getenv("BESTBUY_API_KEY", "").strip()
    if not key:
        return
    for q in ("search=elite&search=trainer", "search=booster"):
        try:
            d = jget(f"https://api.bestbuy.com/v1/products((search=pokemon|search=pokémon)&{q})",
                     params={"apiKey": key, "format": "json", "pageSize": 100,
                             "show": "sku,name,salePrice,url,onlineAvailability"})
            print(f"bestbuy '{q}': {len(d.get('products', []))} results")
            for p in d.get("products", []):
                k = f"bb:{p['sku']}"
                if not p.get("onlineAvailability"):
                    forget(k)
                elif POKE.search(p["name"]) and ok(p["name"], p["salePrice"]):
                    add(k, p["name"], "Best Buy", f"${p['salePrice']:.2f}", p["url"], 0xFFE000)
        except Exception as e:
            print(f"bestbuy '{q}' failed: {e}")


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


def deliver(hook, items, prefix=""):
    sent = 0
    for i in range(0, len(items), 10):
        if i:
            time.sleep(1)
        chunk = items[i:i + 10]
        if send(hook, [e for _, e in chunk]):
            seen.update({prefix + k: time.time() for k, _ in chunk})
            sent += len(chunk)
    return sent


def main():
    now = time.time()
    try:
        data = json.loads(SEEN_FILE.read_text())
        if isinstance(data, list):  # old format: plain list of keys
            data = {k: now for k in data}
        seen.update({k: t for k, t in data.items() if now - t < SEEN_TTL_HOURS * 3600})
    except Exception:
        pass
    for fn in (shops, ebay, bestbuy):
        try:
            fn()
        except Exception as e:
            print(f"{fn.__name__} failed: {e}")
    hook = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    hook_en = os.getenv("DISCORD_WEBHOOK_URL_ENGLISH", "").strip()  # optional second channel
    fresh = [(k, e) for k, e in found.items() if k not in seen]
    fresh_en = [(k, e) for k, e in found.items() if k in english and "en:" + k not in seen] if hook_en else []
    if fresh and not hook:
        print("DISCORD_WEBHOOK_URL missing")
    if hook:
        deliver(hook, fresh)
    if hook_en:
        deliver(hook_en, fresh_en, "en:")
    newest = dict(sorted(seen.items(), key=lambda kv: kv[1])[-2000:])
    SEEN_FILE.write_text(json.dumps(newest, indent=1))
    print(f"alerts queued: {len(fresh)} main, {len(fresh_en)} english")


if __name__ == "__main__":
    main()
