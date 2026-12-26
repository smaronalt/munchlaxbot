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
LIMITS = {"etb": 67.5, "pc_etb": 80.0, "bundle": 44.0, "pack": 4.0, "box": 190.0,
          "collection": 80.0, "checklane": 7.0, "blister3": 17.0, "tin": 30.0, "minitin": 12.0}
# NOTE: pc_etb, collection, checklane, blister3, tin and minitin limits are starting guesses - edit to taste
RESALE = {**LIMITS, "etb": 38.0}  # eBay: item + shipping
ALLOW_FOREIGN = True  # False = skip Japanese/Korean/Chinese/Indonesian/etc. listings
LANGS = r"japanese|korean|chinese|indonesian|thai|german|french|italian|spanish|portuguese|russian"
EXCLUDE = re.compile(
    r"\b(empty|box only|no packs|codes?|sleeves?|dice|resealed|damaged|proxy|custom"
    r"|acrylic|holder|case|magnetic|stand|protector|playmat|mat|toploader|top loader|storage"
    r"|plush|sticker|bag|lanyard|gift card|coupon|ticket"
    r"|pre-?order spot|league|private access|test)\b", re.I)
SOFT_EXCLUDE = re.compile(r"\b(figure|pins?|poster|binder)\b", re.I)  # allowed only in "collection" products
EXCLUDE_LANG = re.compile(r"\b(" + LANGS + r")\b|\(j\)", re.I)
MINS = {"etb": 25.0, "pc_etb": 40.0, "bundle": 15.0, "pack": 2.0, "box": 60.0,
        "collection": 15.0, "checklane": 3.0, "blister3": 8.0, "tin": 12.0, "minitin": 5.0}  # prices below this are almost certainly not the real product
POKE = re.compile(r"pok.{1,2}mon", re.I)
_PC = r"pok.{1,2}mon center|center exclusive|\bpc exclusive"
_ETB = r"elite trainer|\betb\b"
KINDS = [(k, re.compile(p)) for k, p in (  # order matters: first match wins
    ("pc_etb", rf"(?:{_PC}).*(?:{_ETB})|(?:{_ETB}).*(?:{_PC})"),
    ("etb", _ETB),
    ("minitin", r"mini[\s-]?tins?"),
    ("tin", r"\btins?\b"),
    ("blister3", r"(?:\b3|three)[\s-]?(?:pack|pk)s?\b.{0,20}blister|blister.{0,20}(?:\b3|three)[\s-]?(?:pack|pk)s?\b|\b3pk\b"),
    ("checklane", r"check[\s-]?lane|blister"),
    ("bundle", r"booster bundle"),
    ("box", r"booster box|booster display|display box"),
    ("collection", r"collection"),
    ("pack", r"\bbooster\b|\bpacks?\b"),
)]
LABELS = {"etb": "Elite Trainer Box", "pc_etb": "Pokémon Center ETB", "bundle": "Booster Bundle", "pack": "Booster Pack",
          "box": "Booster Box", "collection": "Collection Box", "checklane": "Checklane Blister",
          "blister3": "3-Pack Blister", "tin": "Tin", "minitin": "Mini Tin"}
HOOK_ENV = {k: "DISCORD_WEBHOOK_URL_" + k.upper() for k in LABELS}  # e.g. DISCORD_WEBHOOK_URL_PC_ETB
UA = "Mozilla/5.0 (compatible; PKMNDealBot/1.0)"
SHOP_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
SHOP_HEADERS = {"User-Agent": SHOP_UA, "Accept": "application/json,text/plain,*/*", "Accept-Language": "en-US,en;q=0.9"}
SEEN_FILE = Path(__file__).with_name("seen.json")
SEEN_TTL_HOURS = 72  # alerted items are forgotten after this long, so still-in-stock deals alert again

START = time.time()
MAX_FETCH_SECONDS = 480  # stop starting new store fetches after this, so the run can still save seen.json

S = requests.Session()
S.headers["User-Agent"] = UA
seen, found, english, kinds = {}, {}, set(), {}


def kind(title):
    t = title.lower()
    return next((k for k, p in KINDS if p.search(t)), None)


def excluded(title, k):
    return bool(EXCLUDE.search(title) or (k != "collection" and SOFT_EXCLUDE.search(title)))


def ok(title, price, resale=False):
    k = kind(title)
    if k is None or price is None or excluded(title, k):
        return False
    if not ALLOW_FOREIGN and EXCLUDE_LANG.search(title):
        return False
    return MINS[k] <= price <= (RESALE if resale else LIMITS)[k]


def jget(url, **kw):
    r = S.get(url, timeout=20, **kw)
    r.raise_for_status()
    return r.json()


def forget(key):  # item went out of stock: let it alert again on restock
    seen.pop(key, None)
    seen.pop("en:" + key, None)
    seen.pop("k:" + key, None)


def add(key, title, src, price, url, color, is_english=True):
    if key in found:
        return
    if is_english:
        english.add(key)
    kinds[key] = kind(title)
    found[key] = {"title": title[:256], "url": url, "color": color, "fields": [
        {"name": "Store", "value": src[:1024], "inline": True},
        {"name": "Price", "value": price, "inline": True},
        {"name": "Type", "value": LABELS.get(kinds[key], "?"), "inline": True},
        {"name": "Link", "value": url[:1024]},
    ]}


def fetch_shop(base):
    url = base.rstrip("/") + "/products.json"
    if time.time() - START > MAX_FETCH_SECONDS:
        print(f"shop {base} skipped: out of time")
        return base, None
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
                    n_kind += bool(kind(t)) and not excluded(t, kind(t))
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


def deliver(hook, items):  # items: [(seen_key, embed)]
    for i in range(0, len(items), 10):
        if i:
            time.sleep(1)
        chunk = items[i:i + 10]
        if send(hook, [e for _, e in chunk]):
            seen.update({sk: time.time() for sk, _ in chunk})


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
    hook = os.getenv("DISCORD_WEBHOOK_URL", "").strip()  # default channel
    hook_en = os.getenv("DISCORD_WEBHOOK_URL_ENGLISH", "").strip()  # optional English-only channel
    routes, counts, missing = {}, {}, 0
    for k, e in found.items():
        kh = os.getenv(HOOK_ENV[kinds[k]], "").strip()  # optional channel for this kind of product
        dest, sk = (kh, "k:" + k) if kh else (hook, k)
        if sk in seen:
            continue
        if not dest:
            missing += 1
            continue
        routes.setdefault(dest, []).append((sk, e))
        counts[kinds[k] if kh else "main"] = counts.get(kinds[k] if kh else "main", 0) + 1
    if missing:
        print(f"DISCORD_WEBHOOK_URL missing ({missing} alerts have nowhere to go)")
    for dest, items in routes.items():
        deliver(dest, items)
    fresh_en = [("en:" + k, e) for k, e in found.items() if k in english and "en:" + k not in seen] if hook_en else []
    if fresh_en:
        deliver(hook_en, fresh_en)
    newest = dict(sorted(seen.items(), key=lambda kv: kv[1])[-2000:])
    SEEN_FILE.write_text(json.dumps(newest, indent=1))
    print(f"alerts queued: {counts or 0} | english: {len(fresh_en)}")


if __name__ == "__main__":
    main()
