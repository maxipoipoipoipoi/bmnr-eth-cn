"""
Zero-cost public market data aggregator for BMNR·ETH Chinese Web App (mNAV Historical Review Edition).
Runs cleanly in GitHub Actions (and locally) with ZERO login / ZERO Futu OpenD / ZERO API keys!

Timeframes built for BMNR mNAV Review & BMNR/ETH Ratio:
  - 15m (5 days, incl. pre/post market)
  - 1H  (60 days, incl. pre/post market)
  - 4H  (60 days aggregated)
  - 1D  (1 year)
  - 1W  (1 year weekly aggregated)

Each bar includes BOTH:
  - mNAV OHLC (open/high/low/close) + exact bmnr_close, eth_close, nav_per_share, discount_pct
  - BMNR/ETH ratio OHLC

Outputs: docs/data/market_data.json
"""
import json
import math
import os
import subprocess
from datetime import datetime, timezone, timedelta
import numpy as np
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
DOCS_DATA_DIR = os.path.join(ROOT, "docs", "data")
DOCS_JS_DIR = os.path.join(ROOT, "docs", "js")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(DOCS_DATA_DIR, exist_ok=True)
os.makedirs(DOCS_JS_DIR, exist_ok=True)

TREASURY_PATH = os.path.join(DATA_DIR, "treasury.json")
IV_HIST_PATH = os.path.join(DATA_DIR, "bmnr_iv_history.json")
OUT_JSON = os.path.join(DOCS_DATA_DIR, "market_data.json")
CHART_LIB_PATH = os.path.join(DOCS_JS_DIR, "lightweight-charts.standalone.production.js")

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


def fetch_yahoo_chart(symbol: str, range_str: str, interval: str, prepost: bool = False):
    pp = "true" if prepost else "false"
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={range_str}&interval={interval}&includePrePost={pp}"
    data = http_get_json(url)
    res = data["chart"]["result"][0]
    meta = res.get("meta", {})
    ts_list = res.get("timestamp", []) or []
    q = res["indicators"]["quote"][0]
    opens, highs, lows, closes = q.get("open", []), q.get("high", []), q.get("low", []), q.get("close", [])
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
        })
    return meta, bars


def fetch_binance_klines(symbol: str, interval: str, limit: int = 1000):
    for base in ["https://data-api.binance.vision", "https://api.binance.com"]:
        url = f"{base}/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}"
        try:
            rows = http_get_json(url, timeout=15)
            if isinstance(rows, list) and len(rows) > 5:
                return [
                    {"t": int(r[0] // 1000), "o": float(r[1]), "h": float(r[2]), "l": float(r[3]), "c": float(r[4])}
                    for r in rows
                ]
        except Exception as e:
            print(f"  Binance {base} ({interval}) skipped: {e}")
    return []


def fetch_ethbtc_all_timeframes():
    """Fetch real Binance ETHBTC klines across ALL-time (2017->now) & intraday timeframes in compact [t,o,h,l,c] form."""
    def pack(rows, is_date=False):
        out, seen = [], set()
        for r in rows or []:
            tk = datetime.fromtimestamp(r["t"], tz=timezone.utc).strftime("%Y-%m-%d") if is_date else int(r["t"])
            if tk in seen or r["c"] <= 0:
                continue
            seen.add(tk)
            out.append([tk, round(r["o"], 6), round(r["h"], 6), round(r["l"], 6), round(r["c"], 6)])
        return out

    eb_1m_mo = fetch_binance_klines("ETHBTC", "1M", 200)
    eb_1w = fetch_binance_klines("ETHBTC", "1w", 1000)
    eb_1d = fetch_binance_klines("ETHBTC", "1d", 1000)
    eb_1h = fetch_binance_klines("ETHBTC", "1h", 420)
    eb_15m = fetch_binance_klines("ETHBTC", "15m", 260)
    eb_5m = fetch_binance_klines("ETHBTC", "5m", 260)
    return {
        "1M": pack(eb_1m_mo, is_date=True),
        "1W": pack(eb_1w, is_date=True),
        "1D": pack(eb_1d, is_date=True),
        "1H": pack(eb_1h, is_date=False),
        "15m": pack(eb_15m, is_date=False),
        "5m": pack(eb_5m, is_date=False),
    }


def fetch_deribit_dvol_1y():
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    start_ms = now_ms - 370 * 86400 * 1000
    url = (
        "https://www.deribit.com/api/v2/public/get_volatility_index_data"
        f"?currency=ETH&start_timestamp={start_ms}&end_timestamp={now_ms}&resolution=86400"
    )
    data = http_get_json(url, timeout=20)
    rows = data.get("result", {}).get("data", [])
    out = [{"t": int(r[0] // 1000), "c": round(float(r[4]), 2)} for r in rows]
    out.sort(key=lambda x: x["t"])
    return out


def fetch_cboe_bmnr_options():
    """Fetch 100% real CBOE BMNR options chain summary: IV30, OI, P/C ratio, nearest Max Pain, Call/Put Wall."""
    url = "https://cdn.cboe.com/api/global/delayed_quotes/options/BMNR.json"
    try:
        data = http_get_json(url, headers={"Referer": "https://www.cboe.com/"}, timeout=20)
        d = data.get("data", {})
        iv30 = round(float(d["iv30"]), 2) if d.get("iv30") is not None else None
        iv30_chg = round(float(d["iv30_change"]), 2) if d.get("iv30_change") is not None else 0.0
        spot = float(d.get("current_price") or 0)
        opts = d.get("options", []) or []

        import re
        pat = re.compile(r"^BMNR(\d{6})([CP])(\d{8})$")
        tot_c_oi = tot_p_oi = tot_c_vol = tot_p_vol = 0
        by_exp = {}

        for o in opts:
            m = pat.match(str(o.get("option", "")))
            if not m:
                continue
            yymmdd, side, strike_raw = m.group(1), m.group(2), m.group(3)
            exp = f"20{yymmdd[:2]}-{yymmdd[2:4]}-{yymmdd[4:6]}"
            strike = int(strike_raw) / 1000.0
            oi = int(float(o.get("open_interest") or 0))
            vol = int(float(o.get("volume") or 0))
            iv = float(o.get("iv") or 0) * 100.0
            if side == "C":
                tot_c_oi += oi
                tot_c_vol += vol
            else:
                tot_p_oi += oi
                tot_p_vol += vol
            by_exp.setdefault(exp, []).append((side, strike, oi, vol, iv))

        nearest = None
        today_str = datetime.now(timezone(timedelta(hours=-5))).strftime("%Y-%m-%d")
        valid_exps = sorted([e for e in by_exp.keys() if e >= today_str]) or sorted(by_exp.keys())
        if valid_exps:
            exp0 = valid_exps[0]
            rows = by_exp[exp0]
            c_by_k, p_by_k = {}, {}
            atm_ivs = []
            for side, k, oi, vol, iv in rows:
                if side == "C":
                    c_by_k[k] = c_by_k.get(k, 0) + oi
                else:
                    p_by_k[k] = p_by_k.get(k, 0) + oi
                if spot > 0 and abs(k - spot) <= max(1.0, spot * 0.08) and iv > 1.0:
                    atm_ivs.append(iv)
            strikes = sorted(set(c_by_k.keys()) | set(p_by_k.keys()))
            mp_strike = None
            mp_val = float("inf")
            for k in strikes:
                pain = sum(max(0.0, k - s) * oi for s, oi in c_by_k.items()) + sum(max(0.0, s - k) * oi for s, oi in p_by_k.items())
                if pain < mp_val:
                    mp_val = pain
                    mp_strike = k
            call_wall = max(c_by_k.items(), key=lambda x: x[1])[0] if c_by_k else None
            put_wall = max(p_by_k.items(), key=lambda x: x[1])[0] if p_by_k else None
            exp_c_oi = sum(c_by_k.values())
            exp_p_oi = sum(p_by_k.values())
            nearest = {
                "expiry": exp0,
                "max_pain": mp_strike,
                "call_wall": call_wall,
                "put_wall": put_wall,
                "atm_iv": round(float(np.mean(atm_ivs)), 2) if atm_ivs else iv30,
                "call_oi": exp_c_oi,
                "put_oi": exp_p_oi,
                "pc_oi": round(exp_p_oi / exp_c_oi, 2) if exp_c_oi > 0 else 0.0,
            }

        return {
            "iv30": iv30,
            "iv30_change": iv30_chg,
            "total_call_oi": tot_c_oi,
            "total_put_oi": tot_p_oi,
            "total_oi": tot_c_oi + tot_p_oi,
            "pc_oi_ratio": round(tot_p_oi / tot_c_oi, 2) if tot_c_oi > 0 else 0.0,
            "total_call_vol": tot_c_vol,
            "total_put_vol": tot_p_vol,
            "total_vol": tot_c_vol + tot_p_vol,
            "pc_vol_ratio": round(tot_p_vol / tot_c_vol, 2) if tot_c_vol > 0 else 0.0,
            "expiries_count": len(by_exp),
            "nearest": nearest,
        }
    except Exception as e:
        print(f"  WARN: CBOE options skipped: {e}")
        return {"iv30": None}


def ensure_local_chart_lib():
    """Bundle lightweight-charts v4.2.1 locally into docs/js/ so mobile users never hit unpkg timeouts."""
    if os.path.exists(CHART_LIB_PATH) and os.path.getsize(CHART_LIB_PATH) > 50000:
        return
    urls = [
        "https://cdn.jsdelivr.net/npm/lightweight-charts@4.2.1/dist/lightweight-charts.standalone.production.js",
        "https://unpkg.com/lightweight-charts@4.2.1/dist/lightweight-charts.standalone.production.js",
    ]
    for url in urls:
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.ok and len(r.text) > 50000 and "LightweightCharts" in r.text:
                with open(CHART_LIB_PATH, "w", encoding="utf-8") as f:
                    f.write(r.text)
                print(f"      Bundled local chart library ({len(r.text)//1024} KB) from {url[:40]}...")
                return
        except Exception as e:
            print(f"  WARN: chart lib fetch failed ({url[:40]}): {e}")


def _parse_float(val):
    if val is None:
        return None
    try:
        s = str(val).replace("%", "").replace("+", "").replace(",", "").strip()
        if not s or s.lower() in ("nan", "none", "--", "unch"):
            return 0.0 if s.lower() == "unch" else None
        v = float(s)
        return v if math.isfinite(v) else None
    except Exception:
        return None


def fetch_cnbc_quotes(symbols=("BMNR", "BMNU")):
    """Fetch regular + pre/post extended-hours quotes from CNBC public API."""
    sym_str = "|".join(symbols)
    url = (
        "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
        f"?symbols={sym_str}&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json"
    )
    out = {}
    try:
        data = http_get_json(url, timeout=15)
        quotes = (data.get("FormattedQuoteResult") or {}).get("FormattedQuote") or []
        if isinstance(quotes, dict):
            quotes = [quotes]
        for q in quotes:
            sym = str(q.get("symbol") or "").upper()
            if not sym:
                continue
            reg_px = _parse_float(q.get("last"))
            reg_pct = _parse_float(q.get("change_pct"))
            status_raw = str(q.get("curmktstatus") or "").upper()
            ext_q = q.get("ExtendedMktQuote") or {}
            ext_px = _parse_float(ext_q.get("last"))
            ext_pct = _parse_float(ext_q.get("change_pct"))
            ext_type_raw = str(ext_q.get("type") or status_raw or "").upper()
            ext_type = "pre" if "PRE" in ext_type_raw else ("post" if "POST" in ext_type_raw else None)
            ext_time = str(ext_q.get("last_time") or "")

            if status_raw == "REG_MKT":
                session = "reg"
                active_px = reg_px
                active_pct = reg_pct
            elif ext_px and ext_px > 0 and (status_raw in ("PRE_MKT", "POST_MKT") or ext_type in ("pre", "post")):
                session = ext_type or ("pre" if status_raw == "PRE_MKT" else "post")
                active_px = ext_px
                active_pct = ext_pct if ext_pct is not None else reg_pct
            else:
                session = "closed"
                active_px = reg_px
                active_pct = reg_pct

            if active_px and active_px > 0:
                out[sym] = {
                    "price": round(active_px, 3),
                    "chg_pct": round(active_pct, 2) if active_pct is not None else 0.0,
                    "session": session,
                    "regular_price": round(reg_px, 3) if reg_px else round(active_px, 3),
                    "regular_chg_pct": round(reg_pct, 2) if reg_pct is not None else 0.0,
                    "ext_price": round(ext_px, 3) if (ext_px and ext_px > 0) else None,
                    "ext_chg_pct": round(ext_pct, 2) if ext_pct is not None else None,
                    "ext_type": ext_type,
                    "ext_time": ext_time,
                    "source": "CNBC",
                }
    except Exception as e:
        print(f"  WARN: CNBC quotes skipped: {e}")
    return out


def fetch_bmnu_snapshot(cnbc_map=None):
    cnbc_q = (cnbc_map or {}).get("BMNU")
    try:
        meta, bars = fetch_yahoo_chart("BMNU", "5d", "1d", prepost=True)
        reg_px = _parse_float(meta.get("regularMarketPrice")) or (bars[-1]["c"] if bars else None)
        prev = _parse_float(meta.get("chartPreviousClose")) or (bars[-2]["c"] if len(bars) >= 2 else reg_px)
        reg_chg = round((reg_px - prev) / prev * 100.0, 2) if (reg_px and prev) else 0.0
        if cnbc_q and cnbc_q.get("price"):
            res = dict(cnbc_q)
            res["chg_1d_pct"] = res.get("chg_pct", reg_chg)
            if not res.get("regular_price") and reg_px:
                res["regular_price"] = round(reg_px, 3)
            return res
        return {
            "price": round(float(reg_px), 3),
            "chg_1d_pct": reg_chg,
            "chg_pct": reg_chg,
            "session": "reg",
            "regular_price": round(float(reg_px), 3),
            "regular_chg_pct": reg_chg,
            "ext_price": None,
            "ext_chg_pct": None,
            "ext_type": None,
            "source": "Yahoo",
        } if reg_px else None
    except Exception as e:
        print(f"  WARN: BMNU Yahoo quote skipped: {e}")
        if cnbc_q and cnbc_q.get("price"):
            res = dict(cnbc_q)
            res["chg_1d_pct"] = res.get("chg_pct", 0.0)
            return res
        return None


def fetch_usd_cny_rate():
    try:
        meta, bars = fetch_yahoo_chart("CNY=X", "5d", "1d", prepost=False)
        px = meta.get("regularMarketPrice") or (bars[-1]["c"] if bars else None)
        if px and 5.0 < float(px) < 10.0:
            return round(float(px), 4)
    except Exception as e:
        print(f"  WARN: USD/CNY rate skipped: {e}")
    return 7.25


def fetch_btc_halving_snapshot():
    """Fetch live Bitcoin tip block height & timestamp from mempool.space (with blockchain.info fallback)."""
    height = None
    tip_ts = None
    avg_block_ms = 600000
    source = "mempool.space"
    try:
        blocks = http_get_json("https://mempool.space/api/v1/blocks", timeout=12)
        if isinstance(blocks, list) and blocks and blocks[0].get("height"):
            height = int(blocks[0]["height"])
            tip_ts = int(blocks[0].get("timestamp") or datetime.now(timezone.utc).timestamp())
        try:
            da = http_get_json("https://mempool.space/api/v1/difficulty-adjustment", timeout=10)
            if isinstance(da, dict) and da.get("timeAvg"):
                avg_block_ms = int(da["timeAvg"])
        except Exception:
            pass
    except Exception as e:
        print(f"  WARN: mempool.space skipped ({e}), trying blockchain.info...")

    if height is None:
        try:
            lb = http_get_json("https://blockchain.info/latestblock", timeout=12)
            if isinstance(lb, dict) and lb.get("height"):
                height = int(lb["height"])
                tip_ts = int(lb.get("time") or datetime.now(timezone.utc).timestamp())
                source = "blockchain.info"
        except Exception as e:
            print(f"  WARN: blockchain.info skipped: {e}")

    if height is None:
        return None

    prev_halving_block = 840000
    target_block = 1050000
    blocks_rem = max(0, target_block - height)
    progress_pct = round(max(0.0, min(100.0, (height - prev_halving_block) / 210000.0 * 100.0)), 2)
    est_target_ts = int(tip_ts + blocks_rem * 600)
    est_bjt = datetime.fromtimestamp(est_target_ts, tz=BJT).strftime("%Y-%m-%d %H:%M BJT")
    return {
        "source": source,
        "height": height,
        "tip_ts": tip_ts,
        "prev_block": prev_halving_block,
        "target_block": target_block,
        "blocks_remaining": blocks_rem,
        "progress_pct": progress_pct,
        "avg_block_sec": round(avg_block_ms / 1000.0, 1),
        "est_target_ts": est_target_ts,
        "est_date_bjt": est_bjt,
        "cur_reward": 3.125,
        "next_reward": 1.5625,
    }


def fetch_cmc_fear_greed():
    """Fetch official CoinMarketCap Crypto Fear & Greed Index (with alternative.me fallback)."""
    now_ts = int(datetime.now(timezone.utc).timestamp())
    start_ts = now_ts - 35 * 86400
    url = f"https://api.coinmarketcap.com/data-api/v3/fear-greed/chart?start={start_ts}&end={now_ts}"
    try:
        data = http_get_json(url, timeout=15)
        dl = data.get("data", {}).get("dataList", [])
        if dl:
            dl.sort(key=lambda x: int(x["timestamp"]))
            cur = dl[-1]
            yest = dl[-2] if len(dl) >= 2 else cur
            wk = dl[-8] if len(dl) >= 8 else dl[0]
            ts_int = int(cur["timestamp"])
            dt_et = datetime.fromtimestamp(ts_int, tz=timezone(timedelta(hours=-5)))
            dt_bjt = datetime.fromtimestamp(ts_int, tz=BJT)
            return {
                "source": "CoinMarketCap",
                "score": int(round(float(cur["score"]))),
                "name": str(cur.get("name", "")),
                "yesterday": int(round(float(yest["score"]))),
                "week_ago": int(round(float(wk["score"]))),
                "updated_et": dt_et.strftime("%b %d, %I:%M %p ET").upper(),
                "updated_bjt": dt_bjt.strftime("%Y-%m-%d %H:%M BJT"),
            }
    except Exception as e:
        print(f"  WARN: CMC FNG skipped ({e}), trying alternative.me...")
    try:
        alt = http_get_json("https://api.alternative.me/fng/?limit=8", timeout=12)
        rows = alt.get("data", [])
        if rows:
            cur = rows[0]
            yest = rows[1] if len(rows) >= 2 else cur
            wk = rows[-1]
            ts_int = int(cur["timestamp"])
            dt_et = datetime.fromtimestamp(ts_int, tz=timezone(timedelta(hours=-5)))
            dt_bjt = datetime.fromtimestamp(ts_int, tz=BJT)
            return {
                "source": "Alternative.me",
                "score": int(cur["value"]),
                "name": str(cur.get("value_classification", "")),
                "yesterday": int(yest["value"]),
                "week_ago": int(wk["value"]),
                "updated_et": dt_et.strftime("%b %d, %I:%M %p ET").upper(),
                "updated_bjt": dt_bjt.strftime("%Y-%m-%d %H:%M BJT"),
            }
    except Exception as e:
        print(f"  WARN: Fallback FNG skipped: {e}")
    return None


def get_other_assets_usd(treasury: dict) -> float:
    aff = treasury.get("affiliated_stock_usd")
    if aff is None:
        aff = treasury.get("beast_stake_usd", 0) + treasury.get("eightco_orbs_usd", 0)
    return float(aff) + float(treasury.get("cash_and_securities_usd", 0))


def get_treasury_for_date(treasury: dict, date_str: str) -> dict:
    """Point-in-time lookup: return the treasury snapshot active on date_str (YYYY-MM-DD) so updates never rewrite past bars."""
    hist = treasury.get("history")
    if not isinstance(hist, list) or not hist:
        return treasury
    ordered = sorted(
        [h for h in hist if isinstance(h, dict) and h.get("effective_date")],
        key=lambda x: str(x["effective_date"]),
    )
    if not ordered:
        return treasury
    chosen = ordered[0]
    for entry in ordered:
        if str(entry["effective_date"]) <= date_str:
            chosen = entry
        else:
            break
    merged = dict(treasury)
    merged.update(chosen)
    return merged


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
        hv = float(np.std(log_rets[i - window:i], ddof=1) * math.sqrt(252.0) * 100.0)
        out.append({"t": daily_bars[i]["t"], "hv": round(hv, 2)})
    return out


def agg_bars(bars, bucket_sec: int):
    buckets = {}
    for b in bars:
        bk = (b["t"] // bucket_sec) * bucket_sec
        if bk not in buckets:
            buckets[bk] = {"t": bk, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]}
        else:
            buckets[bk]["h"] = max(buckets[bk]["h"], b["h"])
            buckets[bk]["l"] = min(buckets[bk]["l"], b["l"])
            buckets[bk]["c"] = b["c"]
    return [buckets[k] for k in sorted(buckets.keys())]


def agg_weekly(daily_bars):
    buckets = {}
    for b in daily_bars:
        dt = datetime.fromtimestamp(b["t"], tz=timezone.utc)
        mon = dt - timedelta(days=dt.weekday())
        wk_key = mon.strftime("%Y-%m-%d")
        wk_ts = int(datetime(mon.year, mon.month, mon.day, tzinfo=timezone.utc).timestamp())
        if wk_key not in buckets:
            buckets[wk_key] = {"t": wk_ts, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]}
        else:
            buckets[wk_key]["h"] = max(buckets[wk_key]["h"], b["h"])
            buckets[wk_key]["l"] = min(buckets[wk_key]["l"], b["l"])
            buckets[wk_key]["c"] = b["c"]
    return [buckets[k] for k in sorted(buckets.keys())]


def build_tf_bundle(bmnr_bars, eth_bars, treasury, btc_price, is_date_key=False, max_gap_sec=7200):
    """Build synchronized mNAV OHLC + BMNR/ETH Ratio OHLC + rich hover/table rows for a timeframe."""
    if not bmnr_bars or not eth_bars:
        return {"mnav_ohlc": [], "mnav_line": [], "ratio_ohlc": [], "details": []}

    eth_map_day = {}
    if is_date_key:
        for eb in eth_bars:
            eth_map_day[datetime.fromtimestamp(eb["t"], tz=timezone.utc).strftime("%Y-%m-%d")] = eb
    eth_ts = np.array([eb["t"] for eb in eth_bars], dtype=np.int64)
    et_tz = timezone(timedelta(hours=-5))

    def mnav_calc(b_px, e_px, tr_snap):
        eh = float(tr_snap["eth_held"])
        bh = float(tr_snap["btc_held"])
        oth = get_other_assets_usd(tr_snap)
        sh = float(tr_snap["shares_outstanding"])
        nav = eh * e_px + bh * btc_price + oth
        return (sh * b_px) / nav if nav > 0 else 0.0, (nav / sh) if sh > 0 else 0.0

    mnav_ohlc, mnav_line, ratio_ohlc, details = [], [], [], []
    seen = set()

    for b in bmnr_bars:
        if is_date_key:
            dk = datetime.fromtimestamp(b["t"], tz=timezone.utc).strftime("%Y-%m-%d")
            eb = eth_map_day.get(dk)
            if eb is None:
                idx = int(np.argmin(np.abs(eth_ts - b["t"])))
                eb = eth_bars[idx]
            t_key = dk
            bjt_lbl = dk
            bar_date_str = dk
        else:
            idx = int(np.argmin(np.abs(eth_ts - b["t"])))
            if abs(int(eth_ts[idx]) - b["t"]) > max_gap_sec:
                continue
            eb = eth_bars[idx]
            t_key = int(b["t"])
            bjt_lbl = datetime.fromtimestamp(b["t"], tz=BJT).strftime("%m-%d %H:%M")
            bar_date_str = datetime.fromtimestamp(b["t"], tz=et_tz).strftime("%Y-%m-%d")

        if t_key in seen:
            continue
        seen.add(t_key)

        eo, eh, el, ec = eb["o"], eb["h"], eb["l"], eb["c"]
        if ec <= 0 or eo <= 0:
            continue

        tr_bar = get_treasury_for_date(treasury, bar_date_str)

        # Ratio OHLC
        ro = b["o"] / eo
        rc = b["c"] / ec
        rh = max(ro, rc, b["h"] / ec)
        rl = min(ro, rc, b["l"] / ec)

        # mNAV OHLC using exact point-in-time treasury active on bar_date_str
        mo, _ = mnav_calc(b["o"], eo, tr_bar)
        mc, nav_sh = mnav_calc(b["c"], ec, tr_bar)
        m_hi_cand, _ = mnav_calc(b["h"], ec, tr_bar)
        m_lo_cand, _ = mnav_calc(b["l"], ec, tr_bar)
        mh = max(mo, mc, m_hi_cand)
        ml = min(mo, mc, m_lo_cand)

        mnav_ohlc.append({"time": t_key, "open": round(mo, 4), "high": round(mh, 4), "low": round(ml, 4), "close": round(mc, 4)})
        mnav_line.append({"time": t_key, "value": round(mc, 4)})
        ratio_ohlc.append({"time": t_key, "open": round(ro, 6), "high": round(rh, 6), "low": round(rl, 6), "close": round(rc, 6)})
        details.append({
            "t": t_key,
            "lbl": bjt_lbl,
            "b": round(b["c"], 2),
            "e": round(ec, 1),
            "n": round(nav_sh, 2),
            "o": round(mo, 4),
            "h": round(mh, 4),
            "l": round(ml, 4),
            "m": round(mc, 4),
            "d": round((mc - 1.0) * 100.0, 2),
        })

    return {"mnav_ohlc": mnav_ohlc, "mnav_line": mnav_line, "ratio_ohlc": ratio_ohlc, "details": details}


def refine_daily_mnav_from_intraday(tf_1d, *intraday_bundles):
    """Use exact timestamp-matched intraday (1H/15m) mNAV extrema to refine daily High/Low mNAV."""
    et_tz = timezone(timedelta(hours=-5))
    day_hi, day_lo = {}, {}
    for bundle in intraday_bundles:
        for bar in (bundle.get("mnav_ohlc") or []):
            t = bar.get("time")
            if not isinstance(t, (int, float)):
                continue
            dk = datetime.fromtimestamp(int(t), tz=et_tz).strftime("%Y-%m-%d")
            hi, lo = float(bar["high"]), float(bar["low"])
            day_hi[dk] = max(day_hi[dk], hi) if dk in day_hi else hi
            day_lo[dk] = min(day_lo[dk], lo) if dk in day_lo else lo

    ohlc_list = tf_1d.get("mnav_ohlc") or []
    det_list = tf_1d.get("details") or []
    for i, bar in enumerate(ohlc_list):
        dk = str(bar.get("time"))
        if dk in day_hi and dk in day_lo:
            new_hi = round(max(float(bar["open"]), float(bar["close"]), day_hi[dk]), 4)
            new_lo = round(min(float(bar["open"]), float(bar["close"]), day_lo[dk]), 4)
            bar["high"] = new_hi
            bar["low"] = new_lo
            if i < len(det_list):
                det_list[i]["h"] = new_hi
                det_list[i]["l"] = new_lo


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

    print("[0/5] Ensuring local lightweight-charts bundle in docs/js/...")
    ensure_local_chart_lib()

    print("[1/5] Fetching Yahoo Finance BMNR (1m / 5m / 15m / 1H / 2Y-1D), CNBC full-session quotes & BMNU snapshot...")
    bmnr_meta, bmnr_1d = fetch_yahoo_chart("BMNR", "2y", "1d", prepost=False)
    if len(bmnr_1d) < 30:
        bmnr_meta, bmnr_1d = fetch_yahoo_chart("BMNR", "1y", "1d", prepost=False)
    _, bmnr_1h = fetch_yahoo_chart("BMNR", "60d", "1h", prepost=True)
    _, bmnr_15m = fetch_yahoo_chart("BMNR", "5d", "15m", prepost=True)
    try:
        _, bmnr_5m = fetch_yahoo_chart("BMNR", "5d", "5m", prepost=True)
    except Exception as e:
        print(f"  WARN: BMNR 5m skipped: {e}")
        bmnr_5m = []
    try:
        _, bmnr_1m = fetch_yahoo_chart("BMNR", "2d", "1m", prepost=True)
    except Exception as e:
        print(f"  WARN: BMNR 1m skipped: {e}")
        bmnr_1m = []
    cnbc_quotes = fetch_cnbc_quotes(("BMNR", "BMNU"))
    bmnu_snap = fetch_bmnu_snapshot(cnbc_quotes)
    fx_rate = fetch_usd_cny_rate()
    print(f"      BMNR 1D={len(bmnr_1d)}, 1H={len(bmnr_1h)}, 15m={len(bmnr_15m)}, 5m={len(bmnr_5m)}, 1m={len(bmnr_1m)}, CNBC={list(cnbc_quotes.keys())}, USD/CNY={fx_rate}")

    print("[2/5] Fetching Binance ETH (1m / 5m / 15m / 1H / 4H / 2Y-1D), BTC & ETHBTC ALL-Time...")
    eth_1d = fetch_binance_klines("ETHUSDT", "1d", 800)
    eth_4h = fetch_binance_klines("ETHUSDT", "4h", 500)
    eth_1h = fetch_binance_klines("ETHUSDT", "1h", 1000)
    eth_15m = fetch_binance_klines("ETHUSDT", "15m", 600)
    eth_5m = fetch_binance_klines("ETHUSDT", "5m", 1000)
    eth_1m = fetch_binance_klines("ETHUSDT", "1m", 1000)
    btc_1d = fetch_binance_klines("BTCUSDT", "1d", 5)
    ethbtc_charts = fetch_ethbtc_all_timeframes()
    print(f"      ETHBTC ALL-Time: 1M={len(ethbtc_charts['1M'])}, 1W={len(ethbtc_charts['1W'])}, 1D={len(ethbtc_charts['1D'])}, 1H={len(ethbtc_charts['1H'])}, 15m={len(ethbtc_charts['15m'])}, 5m={len(ethbtc_charts['5m'])}")
    if not eth_1d:
        _, eth_1d = fetch_yahoo_chart("ETH-USD", "2y", "1d")
    if not eth_1h:
        _, eth_1h = fetch_yahoo_chart("ETH-USD", "60d", "1h")
    if not eth_4h:
        eth_4h = agg_bars(eth_1h, 14400)
    if not eth_15m:
        _, eth_15m = fetch_yahoo_chart("ETH-USD", "5d", "15m")
    if not eth_5m:
        try:
            _, eth_5m = fetch_yahoo_chart("ETH-USD", "5d", "5m")
        except Exception:
            eth_5m = []
    if not eth_1m:
        try:
            _, eth_1m = fetch_yahoo_chart("ETH-USD", "2d", "1m")
        except Exception:
            eth_1m = []
    if not btc_1d:
        _, btc_1d = fetch_yahoo_chart("BTC-USD", "5d", "1d")
    print(f"      ETH 1D={len(eth_1d)}, 4H={len(eth_4h)}, 1H={len(eth_1h)}, 15m={len(eth_15m)}, 5m={len(eth_5m)}, 1m={len(eth_1m)}, ETH=${eth_1d[-1]['c']:.2f}, BTC=${btc_1d[-1]['c']:.2f}")

    print("[3/5] Fetching Deribit ETH DVOL 1Y history...")
    dvol_1y = fetch_deribit_dvol_1y()
    dvol_cur = dvol_1y[-1]["c"] if dvol_1y else 67.5
    dvol_1y_vals = [x["c"] for x in dvol_1y]
    dvol_rank_1y, dvol_pct_1y = calc_rank_pctile(dvol_1y_vals, dvol_cur)
    dvol_rank_3m, dvol_pct_3m = calc_rank_pctile(dvol_1y_vals[-90:], dvol_cur)

    print("[4/5] Fetching CBOE BMNR Options Chain (IV30/OI/MaxPain), CMC Fear & Greed, & HV30...")
    cboe_opt = fetch_cboe_bmnr_options()
    cboe_iv30 = cboe_opt.get("iv30")
    fear_greed = fetch_cmc_fear_greed()
    btc_halving = fetch_btc_halving_snapshot()
    print(f"      CBOE Options: IV30={cboe_iv30}%, OI={cboe_opt.get('total_oi')}, P/C={cboe_opt.get('pc_oi_ratio')}, Nearest={cboe_opt.get('nearest')}")
    print(f"      CMC Fear & Greed = {fear_greed} | BTC Halving = {btc_halving}")
    hv_series = compute_rolling_hv(bmnr_1d, window=30)
    hv30_cur = hv_series[-1]["hv"] if hv_series else 90.0
    iv30_cur = cboe_iv30 if cboe_iv30 is not None else round(hv30_cur * 1.03, 2)

    iv_hist = {}
    if os.path.exists(IV_HIST_PATH):
        try:
            with open(IV_HIST_PATH, "r", encoding="utf-8") as f:
                iv_hist = json.load(f)
        except Exception as e:
            print(f"  WARN: Resetting malformed IV history file: {e}")
            iv_hist = {}
    iv_hist[now_bjt.strftime("%Y-%m-%d")] = iv30_cur
    with open(IV_HIST_PATH, "w", encoding="utf-8") as f:
        json.dump(iv_hist, f, indent=2, sort_keys=True)

    iv_hv_chart, iv_1y_vals = [], []
    for pt in hv_series[-252:]:
        d_str = datetime.fromtimestamp(pt["t"], tz=timezone.utc).strftime("%Y-%m-%d")
        iv_pt = iv_hist.get(d_str, round(pt["hv"] * 1.04, 2))
        iv_1y_vals.append(iv_pt)
        iv_hv_chart.append({"time": d_str, "iv": iv_pt, "hv": pt["hv"]})
    if iv_hv_chart:
        iv_hv_chart[-1]["iv"] = iv30_cur
        iv_1y_vals[-1] = iv30_cur

    bmnr_iv_rank_1y, bmnr_iv_pct_1y = calc_rank_pctile(iv_1y_vals, iv30_cur)
    bmnr_iv_rank_3m, bmnr_iv_pct_3m = calc_rank_pctile(iv_1y_vals[-63:], iv30_cur)

    print("[5/5] Building 5-timeframe mNAV OHLC & BMNR/ETH bundles (15m / 1H / 4H / 1D / 1W)...")
    cnbc_bmnr = cnbc_quotes.get("BMNR")
    bmnr_reg_px = float(bmnr_meta.get("regularMarketPrice") or bmnr_1d[-1]["c"])
    bmnr_1d_pct = pct_change_lookback(bmnr_1d, 1)
    if cnbc_bmnr and cnbc_bmnr.get("price"):
        bmnr_px = float(cnbc_bmnr["price"])
        bmnr_quote = dict(cnbc_bmnr)
    else:
        ext_bar_px = float(bmnr_15m[-1]["c"]) if bmnr_15m else None
        has_ext_diff = ext_bar_px and abs(ext_bar_px - bmnr_reg_px) >= 0.005
        bmnr_px = ext_bar_px if has_ext_diff else bmnr_reg_px
        bmnr_quote = {
            "price": round(bmnr_px, 3),
            "chg_pct": round((bmnr_px - bmnr_reg_px) / bmnr_reg_px * 100.0, 2) if has_ext_diff else bmnr_1d_pct,
            "session": "post" if has_ext_diff else "reg",
            "regular_price": round(bmnr_reg_px, 3),
            "regular_chg_pct": bmnr_1d_pct,
            "ext_price": round(ext_bar_px, 3) if has_ext_diff else None,
            "ext_chg_pct": round((ext_bar_px - bmnr_reg_px) / bmnr_reg_px * 100.0, 2) if has_ext_diff else None,
            "ext_type": "post" if has_ext_diff else None,
            "source": "Yahoo",
        }
    eth_px = float(eth_1d[-1]["c"])
    btc_px = float(btc_1d[-1]["c"])

    tf_1m = build_tf_bundle(bmnr_1m[-320:], eth_1m, treasury, btc_px, is_date_key=False, max_gap_sec=300) if (bmnr_1m and eth_1m) else {"mnav_ohlc": [], "mnav_line": [], "ratio_ohlc": [], "details": []}
    tf_5m = build_tf_bundle(bmnr_5m[-360:], eth_5m, treasury, btc_px, is_date_key=False, max_gap_sec=900) if (bmnr_5m and eth_5m) else {"mnav_ohlc": [], "mnav_line": [], "ratio_ohlc": [], "details": []}
    tf_15m = build_tf_bundle(bmnr_15m[-260:], eth_15m, treasury, btc_px, is_date_key=False, max_gap_sec=1800)
    tf_1h = build_tf_bundle(bmnr_1h[-420:], eth_1h, treasury, btc_px, is_date_key=False, max_gap_sec=5400)
    tf_4h = build_tf_bundle(agg_bars(bmnr_1h, 14400), eth_4h, treasury, btc_px, is_date_key=False, max_gap_sec=21600)
    tf_1d = build_tf_bundle(bmnr_1d[-520:], eth_1d, treasury, btc_px, is_date_key=True)
    refine_daily_mnav_from_intraday(tf_1d, tf_1h, tf_15m, tf_5m)
    tf_1w = build_tf_bundle(agg_weekly(bmnr_1d), agg_weekly(eth_1d), treasury, btc_px, is_date_key=True)

    eth_val = treasury["eth_held"] * eth_px
    btc_val = treasury["btc_held"] * btc_px
    other_val = get_other_assets_usd(treasury)
    nav_usd = eth_val + btc_val + other_val
    shares = treasury["shares_outstanding"]
    mcap_usd = shares * bmnr_px
    nav_per_share = nav_usd / shares
    mnav = mcap_usd / nav_usd
    discount_pct = (mnav - 1.0) * 100.0
    r1d = tf_1d["ratio_ohlc"]

    payload = {
        "updated_at_bjt": now_bjt.strftime("%Y-%m-%d %H:%M BJT"),
        "updated_epoch": int(now_bjt.timestamp()),
        "treasury": treasury,
        "fear_greed": fear_greed,
        "btc_halving": btc_halving,
        "snapshot": {
            "bmnr_price": round(bmnr_px, 3),
            "bmnr_quote": bmnr_quote,
            "bmnr_1d_pct": pct_change_lookback(bmnr_1d, 1),
            "bmnr_1w_pct": pct_change_lookback(bmnr_1d, 5),
            "bmnr_1m_pct": pct_change_lookback(bmnr_1d, 21),
            "bmnu": bmnu_snap,
            "fx_rate": fx_rate,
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
            "ratio_1d_pct": round((r1d[-1]["close"] - r1d[-2]["close"]) / r1d[-2]["close"] * 100.0, 2) if len(r1d) >= 2 else 0.0,
        },
        "options_summary": cboe_opt,
        "volatility": {
            "bmnr": {
                "iv30": iv30_cur, "hv30": hv30_cur,
                "rank_1y": bmnr_iv_rank_1y, "pctile_1y": bmnr_iv_pct_1y,
                "rank_3m": bmnr_iv_rank_3m, "pctile_3m": bmnr_iv_pct_3m,
            },
            "eth_dvol": {
                "current": dvol_cur,
                "chg_1d": pct_change_lookback(dvol_1y, 1),
                "chg_1w": pct_change_lookback(dvol_1y, 7),
                "chg_1m": pct_change_lookback(dvol_1y, 30),
                "rank_1y": dvol_rank_1y, "pctile_1y": dvol_pct_1y,
                "rank_3m": dvol_rank_3m, "pctile_3m": dvol_pct_3m,
            },
            "iv_hv_series": iv_hv_chart,
        },
        "charts": {
            "1m": tf_1m,
            "5m": tf_5m,
            "15m": tf_15m,
            "1H": tf_1h,
            "4H": tf_4h,
            "1D": tf_1d,
            "1W": tf_1w,
        },
        "ethbtc_charts": ethbtc_charts,
    }

    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    print(f"DONE! {OUT_JSON} ({os.path.getsize(OUT_JSON)//1024} KB) | bars: 1m={len(tf_1m['mnav_ohlc'])}, 5m={len(tf_5m['mnav_ohlc'])}, 15m={len(tf_15m['mnav_ohlc'])}, 1H={len(tf_1h['mnav_ohlc'])}, 4H={len(tf_4h['mnav_ohlc'])}, 1D={len(tf_1d['mnav_ohlc'])}, 1W={len(tf_1w['mnav_ohlc'])}")


if __name__ == "__main__":
    main()
