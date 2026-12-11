import bot

print("== Shopify stores")
for base in bot.SHOPIFY_STORES:
    code = None
    try:
        r = bot.S.get(base.rstrip("/") + "/products.json", params={"limit": 250},
                      headers={"User-Agent": bot.SHOP_UA}, timeout=20)
        code = r.status_code
        ps = r.json()["products"]
        pk = [p for p in ps if bot.POKE.search(" ".join([p.get("title", ""), p.get("vendor", ""), p.get("product_type", ""), str(p.get("tags", ""))]))]
        hits = [f"{p['title'][:35]} ${v['price']}" for p in pk for v in p["variants"]
                if v.get("available") and bot.ok(p["title"], float(v["price"]))]
        print(f"OK   {base} -> {r.url[:40]} | {len(ps)} products{' (maybe truncated)' if len(ps) >= 250 else ''}, {len(pk)} pokemon, {len(hits)} deals {hits[:2]}")
    except Exception as e:
        print(f"FAIL {base} | HTTP {code} | {type(e).__name__}")

print("== Reddit archives + Best Buy")
bot.reddit()
bot.bestbuy()
for k, v in bot.found.items():
    print(k, "|", v["title"][:60], "|", v["fields"][1]["value"])
