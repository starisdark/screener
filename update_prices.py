#!/usr/bin/env python3
"""Daily price refresh for the SFB Screener single-file website.

Runs inside GitHub Actions (see .github/workflows/refresh.yml), but also
works by hand:

    python update_prices.py [path-to-index.html]   (default: index.html)

What it does
------------
* Reads index.html and finds the embedded data block
  (``const BANKS=[...];`` followed by ``const META={...};``).
* For each of the 8 Small Finance Bank tickers, fetches the latest price
  and the previous close from Yahoo Finance's public chart API
  (https://query1.finance.yahoo.com/v8/finance/chart/<TICKER>.NS).
* Updates that bank's price, day-change % and market cap. The market cap
  is rescaled from the share count implied by the stored snapshot
  (marketCap / price), so it stays consistent with the new price.
* Stamps META with today's date (Asia/Kolkata) so the page shows
  "prices as of <today>", plus the refresh time.

Safety rules
------------
* A ticker whose fetch fails keeps its old values.
* If EVERY fetch fails, the script exits 1 and does NOT touch the file.
* The file is written only when at least one price actually changed.
* Only the BANKS / META JSON is re-serialised; the rest of the HTML is
  left byte-identical, and the write is atomic (temp file + rename).

Uses only the Python standard library.
"""

import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

TICKERS = [
    "AUBANK", "EQUITASBNK", "UJJIVANSFB", "JSFB",
    "UTKARSHBNK", "ESAFSFB", "SURYODAY", "CAPITALSFB",
]

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}.NS?range=5d&interval=1d"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
IST = timezone(timedelta(hours=5, minutes=30))


def fetch_price(ticker):
    """Return (latest_price, previous_close) for an NSE ticker, in rupees."""
    req = urllib.request.Request(
        CHART_URL.format(ticker),
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    result = payload["chart"]["result"][0]
    meta = result.get("meta") or {}

    closes = []
    try:
        raw_closes = result["indicators"]["quote"][0]["close"]
        closes = [c for c in raw_closes if isinstance(c, (int, float)) and c > 0]
    except Exception:
        closes = []

    price = meta.get("regularMarketPrice")
    if not (isinstance(price, (int, float)) and price > 0):
        price = closes[-1] if closes else None

    # Previous close: the close before the latest daily candle. On a
    # trading day the last candle is today's, so closes[-2] is yesterday;
    # on weekends/holidays the last candle is the last trading day and
    # closes[-2] is the day before it. Either way it is the right base
    # for the day-change %.
    prev = closes[-2] if len(closes) >= 2 else None
    if not (isinstance(prev, (int, float)) and prev > 0):
        prev = meta.get("previousClose") or meta.get("chartPreviousClose")

    if not (isinstance(price, (int, float)) and price > 0):
        raise ValueError("no usable price in Yahoo response")
    if not (isinstance(prev, (int, float)) and prev > 0):
        raise ValueError("no usable previous close in Yahoo response")
    return float(price), float(prev)


def ist_today_label():
    now = datetime.now(IST)
    return "{} {} {}".format(now.day, now.strftime("%b"), now.year)


def utc_now_iso():
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + "{:03d}Z".format(now.microsecond // 1000)


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "index.html"
    with open(path, encoding="utf-8") as f:
        html = f.read()

    decoder = json.JSONDecoder()
    try:
        banks_start = html.index("const BANKS=[") + len("const BANKS=")
        banks, banks_end = decoder.raw_decode(html, banks_start)
        meta_start = html.index("const META={", banks_end) + len("const META=")
        meta, meta_end = decoder.raw_decode(html, meta_start)
    except (ValueError, Exception) as exc:  # data block not found / not JSON
        print("ERROR: could not locate the embedded BANKS/META data block:", exc)
        return 1

    fetched = 0
    updated = 0
    for bank in banks:
        ticker = bank.get("ticker")
        if ticker not in TICKERS:
            continue
        try:
            price, prev_close = fetch_price(ticker)
        except Exception as exc:
            print("{}: fetch failed ({}), keeping old values".format(ticker, exc))
            continue
        fetched += 1
        new_price = round(price, 2)
        old_price = bank.get("price")
        if old_price is not None and new_price == round(float(old_price), 2):
            print("{}: price unchanged at {}".format(ticker, new_price))
            continue
        bank["price"] = new_price
        bank["priceChangePct"] = round((price - prev_close) / prev_close * 100.0, 4)
        old_mcap = bank.get("marketCapCr")
        if old_mcap and old_price:
            shares_cr = float(old_mcap) / float(old_price)  # implied share count (crore shares)
            bank["marketCapCr"] = round(shares_cr * new_price, 0)
        updated += 1
        print("{}: {} -> {} ({:+.2f}%)".format(
            ticker, old_price, new_price, bank["priceChangePct"]))

    if fetched == 0:
        print("ERROR: every price fetch failed — file left untouched.")
        return 1
    if updated == 0:
        print("All prices already up to date — file unchanged.")
        return 0

    meta["priceAsOf"] = ist_today_label()
    meta["lastRefreshedAt"] = utc_now_iso()
    meta["lastRefreshNote"] = (
        "Prices auto-refreshed for {} of {} banks (GitHub Actions daily refresh)."
        .format(updated, len(TICKERS))
    )

    new_html = (
        html[:banks_start]
        + json.dumps(banks, ensure_ascii=False)
        + html[banks_end:meta_start]
        + json.dumps(meta, ensure_ascii=False)
        + html[meta_end:]
    )
    if new_html == html:
        print("No effective change — file unchanged.")
        return 0

    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(new_html)
    os.replace(tmp_path, path)
    print("Updated {} bank price(s); index.html rewritten.".format(updated))
    return 0


if __name__ == "__main__":
    sys.exit(main())
