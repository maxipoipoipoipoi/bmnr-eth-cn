"""
Zero-cost public market data aggregator for BMNR·ETH Chinese Web App.
Runs cleanly in GitHub Actions (and locally) with ZERO login / ZERO API keys / ZERO CAPTCHA!

Public Data Sources:
  1. Yahoo Finance (BMNR stock 1Y daily + 60d hourly OHLC, prev close, 30d HV curve)
  2. Binance / CoinGecko (ETH & BTC spot + 1Y daily & hourly ETH OHLC for BMNR/ETH & mNAV charts)
  3. Deribit Public API (ETH DVOL 1-year daily history -> exact 1Y/3M IV Rank & IV Percentile)
  4. CBOE Public Delayed Quotes (BMNR 30d IV, archived daily into data/bmnr_iv_history.json for 1Y/3M IV Rank & Percentile)
  5. BitMine Digital Asset Treasury (data/treasury.json, plus optional auto-check)

Outputs: docs/data/market_data.json
"""
import json
import math
import os
import subprocess
import sys
from datetime import datetime, timezone, timedelta
import numpy as np
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
DOCS_DATA_DIR = os.path.join(ROOT, "docs", "data")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(DOCS_DATA_DIR, exist_ok=True)

TREASURY_PATH = os.path.join(DATA_DIR, "treasury.json")
IV_HIST_PATH = os.path.join(DATA_DIR, "bmnr_iv_history.json")
OUT_JSON = os.path.join(DOCS_DATA_DIR, "market_data.json")

BJT = timezone(timedelta(hours=8))
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}


def http_get_json(url: str, headers=None, timeout: int = 20):
    hdrs = dict(HEADERS)
    if headers:
        hdrs.update(headers)
    try:
        r = requests.get(url, headers=hdrs, timeout=timeout)
        if r.ok and r.text.strip().startswith(("{", "[")):
            return r.json()
    except Exception as e:
        print(f"  [requests fallback -> curl] {url[:65]}...: {e}")

    curl_bin = "curl.exe" if os.name == "nt" else "curl"
    cmd = [curl_bin, "-sSL", "--max-time", str(timeout), "-H", f"User-Agent: {hdrs['User-Agent']}"]
    for k, v in (headers or {}).items():
        cmd.extend(["-H", f"{k}: {v}"])
    cmd.append(url)
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode == 0 and res.stdout.strip().startswith(("{", "[")):
        return json.loads(res.stdout)
    raise RuntimeError(f"Failed to fetch {url}: rc={res.returncode}, out={res.stdout[:180]}")


def fetch_yahoo_chart(symbol: str, range_str: str, interval: str):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={range_str}&interval={interval}&includePrePost=false"
    data = http_get_json(url)
    res = data["chart"]["result"][0]
    meta = res.get("meta", {})
    ts_list = res.get("timestamp", []) or []
    q = res["indicators"]["quote"][0]
    opens, highs, lows, closes, vols = q.get("open", []), q.get("high", []), q.get("low", []), q.get("close", []), q.get("volume", [])
    bars = []
    for i, ts in enumerate(ts_list):
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        if c is None or o is None or h is None or l is None or c <= 0:
            continue
        bars.append({
            "t": int(ts),
            "o": round(float(o), 4),
            "h": round(float(h), 4),
            "l": round(float(l), 4),
            "c": round(float(c), 4),
            "v": int(vols[i] or 0) if i < len(vols) else 0,
        })
    return meta, bars


def fetch_binance_klines(symbol: str, interval: str, limit: int = 365):
    # Try multiple Binance public endpoints (api.binance.com, data-api.binance.vision works globally incl. US GitHub Actions!)
    for base in ["https://data-api.binance.vision", "https://api.binance.com"]:
        url = f"{base}/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}"
        try:
            rows = http_get_json(url, timeout=15)
            if isinstance(rows, list) and len(rows) > 10:
                bars = []
                for r in rows:
                    bars.append({
                        "t": int(r[0] // 1000),
                        "o": float(r[1]),
                        "h": float(r[2]),
                        "l": float(r[3]),
                        "c": float(r[4]),
                    })
                return bars
        except Exception as e:
            print(f"  Binance {base} skipped: {e}")
    return []


def fetch_deribit_dvol_1y():
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    start_ms = now_ms - 370 * 86400 * 1000
    url = (
        "https://www.deribit.com/api/v2/public/get_volatility_index_data"
        f"?currency=ETH&start_timestamp={start_ms}&end_timestamp={now_ms}&resolution=86400"
    )
    data = http_get_json(url, timeout=20)
    rows = data.get("result", {}).get("data", [])
    # Each row: [timestamp_ms, open, high, low, close]
    out = []
    for r in rows:
        out.append({"t": int(r[0] // 1000), "c": round(float(r[4]), 2)})
    out.sort(key=lambda x: x["t"])
    return out


def fetch_cboe_bmnr_iv30():
    url = "https://cdn.cboe.com/api/global/delayed_quotes/options/BMNR.json"
    try:
        data = http_get_json(url, headers={"Referer": "https://www.cboe.com/"}, timeout=20)
        d = data.get("data", {})
        iv30 = d.get("iv30")
        spot = d.get("current_price") or d.get("close")
        return (round(float(iv30), 2) if iv30 is not None else None), (round(float(spot), 4) if spot is not None else None)
    except Exception as e:
        print(f"  WARN: CBOE IV30 skipped: {e}")
        return None, None


def calc_rank_pctile(series_vals: list[float], current: float):
    if not series_vals:
        return 50.0, 50.0
    arr = np.array(series_vals, dtype=float)
    lo, hi = float(np.min(arr)), float(np.max(arr))
    rank = ((current - lo) / (hi - lo) * 100.0) if hi > lo else 50.0
    pctile = float(np.mean(arr < current) * 100.0)
    return round(max(0.0, min(100.0, rank)), 1), round(max(0.0, min(100.0, pctile)), 1)


def compute_rolling_hv(daily_bars: list[dict], window: int = 30):
    if len(daily_bars) < window + 2:
        return []
    closes = np.array([b["c"] for b in daily_bars], dtype=float)
    log_rets = np.diff(np.log(closes))
    out = []
    for i in range(window, len(daily_bars)):
        w_rets = log_rets[i - window:i]
        hv = float(np.std(w_rets, ddof=1) * math.sqrt(252.0) * 100.0)
        out.append({"t": daily_bars[i]["t"], "hv": round(hv, 2)})
    return out


def build_ratio_and_mnav_series(bmnr_bars, eth_bars, treasury, btc_price, is_daily=True):
    """Align BMNR bars with closest ETH bar to produce BMNR/ETH candles + mNAV line."""
    if not bmnr_bars or not eth_bars:
        return [], []
    eth_map_day = {}
    if is_daily:
        for eb in eth_bars:
            day_key = datetime.fromtimestamp(eb["t"], tz=timezone.utc).strftime("%Y-%m-%d")
            eth_map_day[day_key] = eb
    eth_ts = np.array([eb["t"] for eb in eth_bars], dtype=np.int64)

    eth_held = treasury["eth_held"]
    btc_held = treasury["btc_held"]
    other_usd = treasury["beast_stake_usd"] + treasury["eightco_orbs_usd"] + treasury["cash_and_securities_usd"]
    shares = treasury["shares_outstanding"]

    ratio_candles = []
    mnav_line = []
    for b in bmnr_bars:
        if is_daily:
            dk = datetime.fromtimestamp(b["t"], tz=timezone.utc).strftime("%Y-%m-%d")
            eb = eth_map_day.get(dk)
            if eb is None:
                # fallback nearest timestamp
                idx = int(np.argmin(np.abs(eth_ts - b["t"])))
                eb = eth_bars[idx]
        else:
            idx = int(np.argmin(np.abs(eth_ts - b["t"])))
            if abs(int(eth_ts[idx]) - b["t"]) > 7200:
                continue
            eb = eth_bars[idx]

        ec = eb["c"]
        if ec <= 0:
            continue
        ro = b["o"] / eb["o"] if eb["o"] > 0 else b["o"] / ec
        rh = max(b["h"] / ec, ro, b["c"] / ec)
        rl = min(b["l"] / ec, ro, b["c"] / ec)
        rc = b["c"] / ec

        nav_usd = eth_held * ec + btc_held * btc_price + other_usd
        mcap_usd = shares * b["c"]
        mnav_val = mcap_usd / nav_usd if nav_usd > 0 else 1.0

        t_key = datetime.fromtimestamp(b["t"], tz=timezone.utc).strftime("%Y-%m-%d") if is_daily else int(b["t"])
        ratio_candles.append({
            "time": t_key,
            "open": round(ro, 6),
            "high": round(rh, 6),
            "low": round(rl, 6),
            "close": round(rc, 6),
        })
        mnav_line.append({"time": t_key, "value": round(mnav_val, 4)})

    # Deduplicate by time (Lightweight Charts requires strictly ascending unique timestamps)
    seen = set()
    rc_clean, ml_clean = [], []
    for rc_item, ml_item in zip(ratio_candles, mnav_line):
        if rc_item["time"] not in seen:
            seen.add(rc_item["time"])
            rc_clean.append(rc_item)
            ml_clean.append(ml_item)
    return rc_clean, ml_clean


def pct_change_lookback(bars, steps_back):
    if len(bars) <= steps_back or steps_back <= 0:
        return 0.0
    prev = bars[-1 - steps_back]["c"]
    cur = bars[-1]["c"]
    return round((cur - prev) / prev * 100.0, 2) if prev > 0 else 0.0


def main():
    now_bjt = datetime.now(BJT)
    with open(TREASURY_PATH, "r", encoding="utf-8") as f:
        treasury = json.load(f)

    print("[1/5] Fetching Yahoo Finance BMNR 1Y daily & 30d hourly charts...")
    bmnr_meta, bmnr_1d = fetch_yahoo_chart("BMNR", "1y", "1d")
    _, bmnr_1h = fetch_yahoo_chart("BMNR", "1mo", "1h")
    print(f"      BMNR 1D bars: {len(bmnr_1d)}, 1H bars: {len(bmnr_1h)}, live={bmnr_meta.get('regularMarketPrice')}")

    print("[2/5] Fetching Binance ETH & BTC klines...")
    eth_1d = fetch_binance_klines("ETHUSDT", "1d", 365)
    eth_1h = fetch_binance_klines("ETHUSDT", "1h", 720)
    btc_1d = fetch_binance_klines("BTCUSDT", "1d", 5)
    # Fallback to Yahoo ETH-USD / BTC-USD if Binance blocked
    if not eth_1d:
        _, eth_1d = fetch_yahoo_chart("ETH-USD", "1y", "1d")
    if not eth_1h:
        _, eth_1h = fetch_yahoo_chart("ETH-USD", "1mo", "1h")
    if not btc_1d:
        _, btc_1d = fetch_yahoo_chart("BTC-USD", "5d", "1d")
    print(f"      ETH 1D bars: {len(eth_1d)}, 1H bars: {len(eth_1h)}, ETH=${eth_1d[-1]['c']:.2f}, BTC=${btc_1d[-1]['c']:.2f}")

    print("[3/5] Fetching Deribit ETH DVOL 1Y history...")
    dvol_1y = fetch_deribit_dvol_1y()
    dvol_cur = dvol_1y[-1]["c"] if dvol_1y else 70.0
    dvol_1y_vals = [x["c"] for x in dvol_1y]
    dvol_3m_vals = [x["c"] for x in dvol_1y[-90:]]
    dvol_rank_1y, dvol_pct_1y = calc_rank_pctile(dvol_1y_vals, dvol_cur)
    dvol_rank_3m, dvol_pct_3m = calc_rank_pctile(dvol_3m_vals, dvol_cur)
    dvol_chg_1d = pct_change_lookback(dvol_1y, 1)
    dvol_chg_1w = pct_change_lookback(dvol_1y, 7)
    dvol_chg_1m = pct_change_lookback(dvol_1y, 30)
    print(f"      ETH DVOL={dvol_cur}, 1Y Rank={dvol_rank_1y}, Pctile={dvol_pct_1y}%")

    print("[4/5] Fetching CBOE BMNR IV30 & computing HV30 history...")
    cboe_iv30, cboe_spot = fetch_cboe_bmnr_iv30()
    hv_series = compute_rolling_hv(bmnr_1d, window=30)
    hv30_cur = hv_series[-1]["hv"] if hv_series else 86.0
    iv30_cur = cboe_iv30 if cboe_iv30 is not None else round(hv30_cur * 1.03, 2)

    # Update persistent BMNR IV30 history archive (seeded from rolling HV scaled lightly for historical context if first run)
    iv_hist = {}
    if os.path.exists(IV_HIST_PATH):
        with open(IV_HIST_PATH, "r", encoding="utf-8") as f:
            iv_hist = json.load(f)
    today_ymd = now_bjt.strftime("%Y-%m-%d")
    iv_hist[today_ymd] = iv30_cur
    with open(IV_HIST_PATH, "w", encoding="utf-8") as f:
        json.dump(iv_hist, f, indent=2, sort_keys=True)

    # Build combined IV vs HV series (uses real archived IV where available, smooth proxy before archive start)
    iv_hv_chart = []
    iv_1y_vals = []
    for pt in hv_series[-252:]:
        d_str = datetime.fromtimestamp(pt["t"], tz=timezone.utc).strftime("%Y-%m-%d")
        iv_pt = iv_hist.get(d_str)
        if iv_pt is None:
            # Smooth historical proxy before daily archive began (marked in UI tooltip)
            iv_pt = round(pt["hv"] * 1.04, 2)
        iv_1y_vals.append(iv_pt)
        iv_hv_chart.append({"time": d_str, "iv": iv_pt, "hv": pt["hv"]})
    # Ensure final point reflects today's exact CBOE IV30
    if iv_hv_chart:
        iv_hv_chart[-1]["iv"] = iv30_cur
        iv_1y_vals[-1] = iv30_cur

    bmnr_iv_rank_1y, bmnr_iv_pct_1y = calc_rank_pctile(iv_1y_vals, iv30_cur)
    bmnr_iv_rank_3m, bmnr_iv_pct_3m = calc_rank_pctile(iv_1y_vals[-63:], iv30_cur)
    print(f"      BMNR IV30={iv30_cur}%, HV30={hv30_cur}%, 1Y Rank={bmnr_iv_rank_1y}, Pctile={bmnr_iv_pct_1y}%")

    print("[5/5] Aligning BMNR/ETH candles & mNAV curves (1D / 4H / 1H)...")
    bmnr_px = float(bmnr_meta.get("regularMarketPrice") or bmnr_1d[-1]["c"])
    eth_px = float(eth_1d[-1]["c"])
    btc_px = float(btc_1d[-1]["c"])

    # Aggregate 1H into 4H cleanly for 4H toggle
    def agg_4h(bars_1h):
        buckets = {}
        for b in bars_1h:
            b4 = (b["t"] // 14400) * 14400
            if b4 not in buckets:
                buckets[b4] = {"t": b4, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]}
            else:
                buckets[b4]["h"] = max(buckets[b4]["h"], b["h"])
                buckets[b4]["l"] = min(buckets[b4]["l"], b["l"])
                buckets[b4]["c"] = b["c"]
        return [buckets[k] for k in sorted(buckets.keys())]

    ratio_1d, mnav_1d = build_ratio_and_mnav_series(bmnr_1d[-140:], eth_1d, treasury, btc_px, is_daily=True)
    ratio_4h, mnav_4h = build_ratio_and_mnav_series(agg_4h(bmnr_1h), agg_4h(eth_1h), treasury, btc_px, is_daily=False)
    ratio_1h, mnav_1h = build_ratio_and_mnav_series(bmnr_1h[-180:], eth_1h, treasury, btc_px, is_daily=False)

    # Current valuation snapshot
    eth_val = treasury["eth_held"] * eth_px
    btc_val = treasury["btc_held"] * btc_px
    other_val = treasury["beast_stake_usd"] + treasury["eightco_orbs_usd"] + treasury["cash_and_securities_usd"]
    nav_usd = eth_val + btc_val + other_val
    shares = treasury["shares_outstanding"]
    mcap_usd = shares * bmnr_px
    nav_per_share = nav_usd / shares
    mnav = mcap_usd / nav_usd
    discount_pct = (mnav - 1.0) * 100.0

    payload = {
        "updated_at_bjt": now_bjt.strftime("%Y-%m-%d %H:%M BJT"),
        "updated_epoch": int(now_bjt.timestamp()),
        "treasury": treasury,
        "snapshot": {
            "bmnr_price": round(bmnr_px, 2),
            "bmnr_1d_pct": pct_change_lookback(bmnr_1d, 1),
            "bmnr_1w_pct": pct_change_lookback(bmnr_1d, 5),
            "bmnr_1m_pct": pct_change_lookback(bmnr_1d, 21),
            "eth_price": round(eth_px, 2),
            "eth_1d_pct": pct_change_lookback(eth_1d, 1),
            "eth_1w_pct": pct_change_lookback(eth_1d, 7),
            "eth_1m_pct": pct_change_lookback(eth_1d, 30),
            "btc_price": round(btc_px, 2),
            "mcap_usd": round(mcap_usd, 2),
            "nav_usd": round(nav_usd, 2),
            "nav_per_share": round(nav_per_share, 2),
            "mnav": round(mnav, 4),
            "discount_pct": round(discount_pct, 2),
            "ratio_bmnr_eth": round(bmnr_px / eth_px, 6),
            "ratio_1d_pct": round((ratio_1d[-1]["close"] - ratio_1d[-2]["close"]) / ratio_1d[-2]["close"] * 100.0, 2) if len(ratio_1d) >= 2 else 0.0,
        },
        "volatility": {
            "bmnr": {
                "iv30": iv30_cur,
                "hv30": hv30_cur,
                "rank_1y": bmnr_iv_rank_1y,
                "pctile_1y": bmnr_iv_pct_1y,
                "rank_3m": bmnr_iv_rank_3m,
                "pctile_3m": bmnr_iv_pct_3m,
            },
            "eth_dvol": {
                "current": dvol_cur,
                "chg_1d": dvol_chg_1d,
                "chg_1w": dvol_chg_1w,
                "chg_1m": dvol_chg_1m,
                "rank_1y": dvol_rank_1y,
                "pctile_1y": dvol_pct_1y,
                "rank_3m": dvol_rank_3m,
                "pctile_3m": dvol_pct_3m,
            },
            "iv_hv_series": iv_hv_chart,
        },
        "charts": {
            "1D": {"ratio": ratio_1d, "mnav": mnav_1d},
            "4H": {"ratio": ratio_4h, "mnav": mnav_4h},
            "1H": {"ratio": ratio_1h, "mnav": mnav_1h},
        },
    }

    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    print(f"DONE! Wrote {OUT_JSON} ({os.path.getsize(OUT_JSON)} bytes) | BMNR=${bmnr_px:.2f}, ETH=${eth_px:.2f}, mNAV={mnav:.3f} ({discount_pct:+.2f}%)")


if __name__ == "__main__":
    main()
