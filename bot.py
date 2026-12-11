import json, os, re, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse
import requests

SHOPIFY_STORES = [  # store root or /collections/<handle> URL; must serve /products.json
    "https://www.smokeandmirrorshobby.com",
    # "https://johtocollectibles.com",  # SSL handshake fails from GitHub runners
    "https://lspbstore.com",
    "https://vividimaginationcollectibles.com",
    "https://www.luckypullscards.com",
    "https://mytcgexchange.com",
    "https://goodguytcg.myshopify.com",
    "https://novabreak.com",
    "https://keeebs.com",
    "https://artifactalley.shop",
    "https://spoilsandloot.com",
    "https://zulusgames.com",
    "https://www.pokeninjapan.store",
    "https://www.danireon.com",
    "https://zardocards.com",
    "https://www.cnagames.com",
    "https://gamersgetawaykc.com",
    "https://mystictcg.com",
    "https://tcg-stadium.com",
    "https://collectorstore.com",
    "https://gregsgameshop.com",
    "https://pokeunlimited.com",
    "https://collectorsrow.cards",
    "https://grandadscards.shop",
    "https://monketic.com",
    "https://dotscardshop.com",
    "https://collectablegamingllc.com",
    "https://onestoptcg.com",
    "https://sakurascardshop.com",
    "https://poke-collect.com",
    "https://moxiecardshop.com",
    "https://phantomich.com",
    "https://bleeckertrading.com",
    "https://pokemonplug.com",
    "https://cravecollect.com",
    "https://nebulatcg.com",
    "https://blackwolfcollectibles.com",
    "https://common-lands.com",
    "https://japantradingcardstore.com",
    "https://thecardiacs.com",
    "https://allpoketcg.com",
    "https://thetrainercourt.com",
    "https://krystalkollectz.com",
    "https://xd3rcollectibles.com",
    "https://vrarestore.com",
    "https://stompinggroundstcg.com",
    "https://763collectibles.com",
    "https://tpvpoke.com",
    "https://doubleinfinitygaming.com",
    "https://couyoncollectibles.com",
    "https://thegamecapital.com",
    "https://holohorsegames.com",
    "https://cashcardsunlimited.com",
    "https://mypokemonshop.com",
    "https://kasecollect.com",
    "https://delightfultcg.com",
    "https://pokejpn.com",
    "https://wdcardshop.com",
    "https://rocketrealmtcg.com",
    "https://pokegalaxy.shop",
    "https://jayspokehub.com",
    "https://tcghobby.com",
    "https://tradingcardworld.store",
]
EBAY_QUERIES = ["pokemon elite trainer box", "pokemon booster"]
LIMITS = {"etb": 70.0, "bundle": 40.0, "pack": 4.0, "box": 150.0}
RESALE = {**LIMITS, "etb": 38.0}  # eBay: item + shipping
ALLOW_FOREIGN = True  # False = skip Japanese/Korean/Chinese/Indonesian/etc. listings
LANGS = r"japanese|korean|chinese|indonesian|thai|german|french|italian|spanish|portuguese|russian"
EXCLUDE = re.compile(
    r"\b(empty|box only|no packs|codes?|sleeves?|dice|resealed|damaged|proxy|custom"
    r"|acrylic|holder|case|magnetic|stand|protector|binder|playmat|mat|toploader|top loader|storage"
    r"|plush|figure|pin|sticker|poster|bag|lanyard|gift card|coupon|ticket"
    r"|pre-?order spot|league|private access|test)\b", re.I)
EXCLUDE_LANG = re.compile(r"\b(" + LANGS + r")\b|\(j\)", re.I)
MINS = {"etb": 21.0, "bundle": 15.0, "pack": 1.5, "box": 45.0}  # prices below this are almost certainly not the real product
POKE = re.compile(r"pok.{1,2}mon", re.I)
KINDS = [(k, re.compile(p)) for k, p in (
    ("etb", r"elite trainer|\betb\b"),
    ("bundle", r"booster bundle"),
    ("box", r"booster box|booster display|display box"),
    ("pack", r"\bbooster\b|\bpacks?\b"),
)]
UA = "Mozilla/5.0 (compatible; PKMNDealBot/1.0)"
SHOP_UA = "Mozilla/5.0 (compatible; PKMNDealBot/1.0)"
SEEN_FILE = Path(__file__).with_name("seen.json")
SEEN_TTL_HOURS = 24  # alerted items are forgotten after this long, so still-in-stock deals alert again

S = requests.Session()
S.headers["User-Agent"] = UA
seen, found = {}, {}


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


def add(key, title, src, price, url, color):
    if key in seen or key in found:
        return
    found[key] = {"title": title[:256], "url": url, "color": color, "fields": [
        {"name": "Store", "value": src[:1024], "inline": True},
        {"name": "Price", "value": price, "inline": True},
        {"name": "Link", "value": url[:1024]},
    ]}


def fetch_shop(base):
    try:
        return base, jget(base.rstrip("/") + "/products.json", params={"limit": 250}, headers={"User-Agent": SHOP_UA})
    except Exception as e:
        print(f"shop {base} failed: {e}")
        return base, None


def shops():
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(fetch_shop, SHOPIFY_STORES))
    for base, d in results:
        if not d:
            continue
        try:
            base = base.rstrip("/")  # store root or a /collections/<handle> URL
            u = urlparse(base)
            root, host = f"{u.scheme}://{u.netloc}", u.netloc.removeprefix("www.")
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
                        add(key, t, host, f"${price:.2f}", f"{root}/products/{p['handle']}?variant={v['id']}", 0x2ECC71)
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
                    seen.pop(k, None)  # re-alert on next restock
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
    if found and not hook:
        print("DISCORD_WEBHOOK_URL missing")
    items = list(found.items())
    for i in range(0, len(items), 10):
        if i:
            time.sleep(1)
        chunk = items[i:i + 10]
        if hook and send(hook, [e for _, e in chunk]):
            seen.update({k: time.time() for k, _ in chunk})
    newest = dict(sorted(seen.items(), key=lambda kv: kv[1])[-1000:])
    SEEN_FILE.write_text(json.dumps(newest, indent=1))
    print(f"alerts queued: {len(items)}")


if __name__ == "__main__":
    main()
