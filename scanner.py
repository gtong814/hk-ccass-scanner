import re
import time
import random
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf
from bs4 import BeautifulSoup

# ==========================================
# CONFIGURATION
# ==========================================
WATCHLIST = [
    "00700",  # Tencent
    "09988",  # Alibaba
    "01810",  # Xiaomi
    "09660",  # Horizon Robotics
    "00020",  # SenseTime
    "01177",  # Sino Biopharm
    "02899",  # Zijin Mining
    "06693",  # Chifeng Gold
]

LOOKBACK_WINDOW = 5          # Rolling trading days for accumulation check
BOOTSTRAP_DAYS = 8           # Fetch 8 trading days so at least 6 diff days remain
DATA_DIR = Path("data")
HISTORY_FILE = DATA_DIR / "ccass_history.csv"
DOCS_DIR = Path("docs")
OUTPUT_HTML = DOCS_DIR / "index.html"

HKEX_URL = "https://www3.hkexnews.hk/sdw/search/searchsdw.aspx"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": HKEX_URL,
}

BROKER_MAP = {
    # Institutional / Foreign Custodians
    "C00019": "INSTITUTION",  # HSBC
    "C00010": "INSTITUTION",  # Citibank
    "C00039": "INSTITUTION",  # Standard Chartered
    "B01274": "INSTITUTION",  # Morgan Stanley
    "B01555": "INSTITUTION",  # J.P. Morgan
    "B01451": "INSTITUTION",  # Goldman Sachs
    "B01161": "INSTITUTION",  # UBS
    "B01424": "INSTITUTION",  # Merrill Lynch
    # Northbound / Southbound Stock Connect
    "A00003": "NORTHBOUND",   # ChinaClear (Shanghai)
    "A00004": "NORTHBOUND",   # ChinaClear (Shenzhen)
    # Retail / Online Brokers
    "B01955": "RETAIL",       # Futu Securities
    "B01491": "RETAIL",       # Bright Smart
    "C00033": "RETAIL",       # BOCHK
    "B01590": "RETAIL",       # Interactive Brokers
}


# ==========================================
# 1. HKEX CCASS SCRAPER
# ==========================================
def fetch_ccass_day(session: requests.Session, stock_code: str, date_str: str) -> tuple[pd.DataFrame, bool]:
    """
    Scrape HKEXnews CCASS table for a single stock and date (YYYY/MM/DD).
    Returns (DataFrame, success_flag).
    """
    try:
        res_get = session.get(HKEX_URL, headers=HEADERS, timeout=(6, 10))
        res_get.raise_for_status()
        soup = BeautifulSoup(res_get.text, "html.parser")

        viewstate = soup.find("input", {"id": "__VIEWSTATE"})
        viewstategen = soup.find("input", {"id": "__VIEWSTATEGENERATOR"})
        eventval = soup.find("input", {"id": "__EVENTVALIDATION"})

        payload = {
            "__EVENTTARGET": "",
            "__EVENTARGUMENT": "",
            "__VIEWSTATE": viewstate["value"] if viewstate else "",
            "__VIEWSTATEGENERATOR": viewstategen["value"] if viewstategen else "",
            "__EVENTVALIDATION": eventval["value"] if eventval else "",
            "today": datetime.now().strftime("%Y%m%d"),
            "sortBy": "shareholding",
            "sortDirection": "desc",
            "alertMsg": "",
            "txtShareholdingDate": date_str,
            "txtStockCode": stock_code.zfill(5),
            "txtStockName": "",
            "txtParticipantID": "",
            "txtParticipantName": "",
            "btnSearch": "Search",
        }

        res_post = session.post(HKEX_URL, data=payload, headers=HEADERS, timeout=(6, 12))
        res_post.raise_for_status()
        post_soup = BeautifulSoup(res_post.text, "html.parser")

        rows = []
        table = post_soup.find("table", class_="table-scroll")
        if not table or not table.find("tbody"):
            return pd.DataFrame(), True

        for tr in table.find("tbody").find_all("tr"):
            pid_td = tr.find("td", class_="col-participant-id")
            sh_td = tr.find("td", class_="col-shareholding")
            if not pid_td or not sh_td:
                continue

            pid_body = pid_td.find("div", class_="mobile-list-body")
            sh_body = sh_td.find("div", class_="mobile-list-body")
            broker_id = pid_body.get_text(strip=True) if pid_body else pid_td.get_text(strip=True)
            shares_txt = sh_body.get_text(strip=True) if sh_body else sh_td.get_text(strip=True)

            shares_clean = re.sub(r"[^\d]", "", shares_txt)
            if broker_id and shares_clean:
                rows.append({
                    "stock_code": stock_code.zfill(5),
                    "ccass_date": date_str.replace("/", "-"),
                    "broker_id": broker_id,
                    "shares": int(shares_clean),
                })

        return pd.DataFrame(rows), True

    except Exception as exc:
        print(f"[WARN] Failed CCASS fetch for {stock_code} on {date_str}: {exc}", flush=True)
        return pd.DataFrame(), False


# ==========================================
# 2. 港交所 CCASS 數據抓取（支援 Token 重用與超時重試）
# ==========================================
def get_hkex_tokens(session: requests.Session) -> dict | None:
    try:
        res = session.get(HKEX_URL, headers=HEADERS, timeout=(10, 20))
        res.raise_for_status()
        soup = BeautifulSoup(res.text, "html.parser")
        vs = soup.find("input", {"id": "__VIEWSTATE"})
        vsg = soup.find("input", {"id": "__VIEWSTATEGENERATOR"})
        ev = soup.find("input", {"id": "__EVENTVALIDATION"})
        return {
            "__VIEWSTATE": vs["value"] if vs else "",
            "__VIEWSTATEGENERATOR": vsg["value"] if vsg else "",
            "__EVENTVALIDATION": ev["value"] if ev else "",
        }
    except Exception as exc:
        print(f"[WARN] Failed to load HKEX initial page: {exc}", flush=True)
        return None


def fetch_ccass_day(
    session: requests.Session,
    tokens: dict,
    stock_code: str,
    date_str: str,
    retries: int = 2,
) -> tuple[pd.DataFrame, bool]:
    payload = {
        "__EVENTTARGET": "",
        "__EVENTARGUMENT": "",
        "__VIEWSTATE": tokens["__VIEWSTATE"],
        "__VIEWSTATEGENERATOR": tokens["__VIEWSTATEGENERATOR"],
        "__EVENTVALIDATION": tokens["__EVENTVALIDATION"],
        "today": datetime.now().strftime("%Y%m%d"),
        "sortBy": "shareholding",
        "sortDirection": "desc",
        "alertMsg": "",
        "txtShareholdingDate": date_str,
        "txtStockCode": stock_code.zfill(5),
        "txtStockName": "",
        "txtParticipantID": "",
        "txtParticipantName": "",
        "btnSearch": "Search",
    }

    for attempt in range(1, retries + 1):
        try:
            res_post = session.post(HKEX_URL, data=payload, headers=HEADERS, timeout=(10, 25))
            res_post.raise_for_status()
            post_soup = BeautifulSoup(res_post.text, "html.parser")

            vs = post_soup.find("input", {"id": "__VIEWSTATE"})
            vsg = post_soup.find("input", {"id": "__VIEWSTATEGENERATOR"})
            ev = post_soup.find("input", {"id": "__EVENTVALIDATION"})
            if vs and vs.get("value"):
                tokens["__VIEWSTATE"] = vs["value"]
            if vsg and vsg.get("value"):
                tokens["__VIEWSTATEGENERATOR"] = vsg["value"]
            if ev and ev.get("value"):
                tokens["__EVENTVALIDATION"] = ev["value"]

            rows = []
            table = post_soup.find("table", class_="table-scroll")
            if not table or not table.find("tbody"):
                return pd.DataFrame(), True

            for tr in table.find("tbody").find_all("tr"):
                pid_td = tr.find("td", class_="col-participant-id")
                sh_td = tr.find("td", class_="col-shareholding")
                if not pid_td or not sh_td:
                    continue

                pid_body = pid_td.find("div", class_="mobile-list-body")
                sh_body = sh_td.find("div", class_="mobile-list-body")
                broker_id = pid_body.get_text(strip=True) if pid_body else pid_td.get_text(strip=True)
                shares_txt = sh_body.get_text(strip=True) if sh_body else sh_td.get_text(strip=True)

                shares_clean = re.sub(r"[^\d]", "", shares_txt)
                if broker_id and shares_clean:
                    rows.append({
                        "stock_code": stock_code.zfill(5),
                        "ccass_date": date_str.replace("/", "-"),
                        "broker_id": broker_id,
                        "shares": int(shares_clean),
                    })

            return pd.DataFrame(rows), True

        except Exception as exc:
            if attempt < retries:
                time.sleep(2.5)
            else:
                print(f"[WARN] Failed CCASS fetch for {stock_code} on {date_str}: {exc}", flush=True)

    return pd.DataFrame(), False


# ==========================================
# 3. T+2 ALIGNMENT, TRANSFER FILTER & SIGNAL
# ==========================================
def analyze_stock(price_df: pd.DataFrame, ccass_df: pd.DataFrame, window: int = 5) -> dict | None:
    if price_df.empty or ccass_df.empty or len(price_df) < window + 3:
        return None

    trading_dates = price_df["trade_date"].sort_values().unique()
    date_map = {trading_dates[i]: trading_dates[i - 2] for i in range(2, len(trading_dates))}

    df = ccass_df.copy()
    df = df.sort_values(["broker_id", "ccass_date"])
    df["net_change"] = df.groupby("broker_id")["shares"].diff()
    df = df.dropna(subset=["net_change"])
    df["trade_date"] = df["ccass_date"].map(date_map)
    df = df.dropna(subset=["trade_date"])

    merged = df.merge(price_df[["trade_date", "close", "volume"]], on="trade_date", how="inner")
    if merged.empty:
        return None

    merged["group"] = merged["broker_id"].map(BROKER_MAP).fillna("OTHER")
    merged["is_noise"] = merged["net_change"].abs() > (merged["volume"] * 0.85)

    for t_date, grp in merged[~merged["is_noise"]].groupby("trade_date"):
        day_vol = grp["volume"].iloc[0]
        if day_vol <= 0:
            continue
        big = grp[grp["net_change"].abs() > (day_vol * 0.30)]
        if len(big) < 2:
            continue
        buys = big[big["net_change"] > 0]
        sells = big[big["net_change"] < 0]
        for b_idx, b_row in buys.iterrows():
            for s_idx, s_row in sells.iterrows():
                diff_ratio = abs(b_row["net_change"] + s_row["net_change"]) / b_row["net_change"]
                if diff_ratio < 0.01:
                    merged.loc[[b_idx, s_idx], "is_noise"] = True

    clean = merged[~merged["is_noise"]].copy()
    if clean.empty:
        return None

    daily = clean.pivot_table(
        index=["trade_date", "close", "volume"],
        columns="group",
        values="net_change",
        aggfunc="sum",
        fill_value=0,
    ).reset_index()

    for col in ["INSTITUTION", "NORTHBOUND", "RETAIL"]:
        if col not in daily.columns:
            daily[col] = 0.0

    daily = daily.sort_values("trade_date").reset_index(drop=True)
    if len(daily) < window:
        return None

    daily["inst_cum"] = daily["INSTITUTION"].rolling(window).sum()
    daily["north_cum"] = daily["NORTHBOUND"].rolling(window).sum()
    daily["retail_cum"] = daily["RETAIL"].rolling(window).sum()
    daily["vol_cum"] = daily["volume"].rolling(window).sum()
    daily["smart_ratio"] = (daily["inst_cum"] + daily["north_cum"]) / daily["vol_cum"]
    daily["price_chg"] = daily["close"].pct_change(window)

    latest = daily.iloc[-1]
    is_signal = bool(
        (latest["smart_ratio"] > 0.15)
        and (latest["retail_cum"] < 0)
        and (latest["price_chg"] < 0.08)
    )

    return {
        "stock_code": ccass_df["stock_code"].iloc[0],
        "latest_trade_date": latest["trade_date"],
        "close": float(latest["close"]),
        "price_chg_pct": float(latest["price_chg"] * 100) if pd.notna(latest["price_chg"]) else 0.0,
        "inst_net": int(latest["inst_cum"]),
        "north_net": int(latest["north_cum"]),
        "retail_net": int(latest["retail_cum"]),
        "smart_ratio_pct": float(latest["smart_ratio"] * 100) if pd.notna(latest["smart_ratio"]) else 0.0,
        "signal": is_signal,
    }


# ==========================================
# 4. HTML DASHBOARD GENERATOR (GREEN-UP / RED-DOWN)
# ==========================================
def generate_html(results: list[dict], updated_at: str) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    results_sorted = sorted(results, key=lambda x: (not x["signal"], -x["smart_ratio_pct"]))

    rows_html = []
    for r in results_sorted:
        chg_cls = "up" if r["price_chg_pct"] >= 0 else "down"
        smart_cls = "up" if r["smart_ratio_pct"] >= 0 else "down"
        retail_cls = "up" if r["retail_net"] >= 0 else "down"
        badge = '<span class="badge signal">ACCUMULATION</span>' if r["signal"] else '<span class="badge neutral">WATCH</span>'

        rows_html.append(f"""
        <tr>
            <td><strong>{r['stock_code']}.HK</strong></td>
            <td>{r['latest_trade_date']}</td>
            <td>{r['close']:.2f}</td>
            <td class="{chg_cls}">{r['price_chg_pct']:+.2f}%</td>
            <td class="{smart_cls}">{r['smart_ratio_pct']:+.2f}%</td>
            <td>{r['inst_net']:+,}</td>
            <td>{r['north_net']:+,}</td>
            <td class="{retail_cls}">{r['retail_net']:+,}</td>
            <td>{badge}</td>
        </tr>
        """)

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>HKEX CCASS Stealth Accumulation Scanner</title>
  <style>
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #0d1117; color: #e6edf3; margin: 0; padding: 24px;
    }}
    .container {{ max-width: 1100px; margin: 0 auto; }}
    h1 {{ margin: 0 0 6px 0; font-size: 1.6rem; }}
    .meta {{ color: #8b949e; font-size: 0.9rem; margin-bottom: 20px; }}
    table {{ width: 100%; border-collapse: collapse; background: #161b22; border-radius: 8px; overflow: hidden; }}
    th, td {{ padding: 12px 14px; text-align: right; border-bottom: 1px solid #30363d; font-size: 0.92rem; }}
    th:first-child, td:first-child, th:nth-child(2), td:nth-child(2), th:last-child, td:last-child {{ text-align: left; }}
    th {{ background: #21262d; color: #8b949e; font-weight: 600; }}
    tr:hover {{ background: #1f242c; }}
    .up {{ color: #3fb950; font-weight: 600; }}
    .down {{ color: #f85149; font-weight: 600; }}
    .badge {{ padding: 4px 8px; border-radius: 4px; font-size: 0.78rem; font-weight: 700; }}
    .badge.signal {{ background: rgba(63, 185, 80, 0.2); color: #3fb950; border: 1px solid #3fb950; }}
    .badge.neutral {{ background: #21262d; color: #8b949e; }}
  </style>
</head>
<body>
  <div class="container">
    <h1>HKEX CCASS Stealth Accumulation Scanner</h1>
    <div class="meta">Last updated: {updated_at} HKT | Rolling Window: {LOOKBACK_WINDOW} Trading Days (T+2 Aligned, Transfer Filtered)</div>
    <table>
      <thead>
        <tr>
          <th>Stock</th>
          <th>T-Date</th>
          <th>Close</th>
          <th>{LOOKBACK_WINDOW}D Chg</th>
          <th>Smart Money / Vol</th>
          <th>Inst Net (Sh)</th>
          <th>North Net (Sh)</th>
          <th>Retail Net (Sh)</th>
          <th>Status</th>
        </tr>
      </thead>
      <tbody>
        {''.join(rows_html) if rows_html else '<tr><td colspan="9" style="text-align:center;">No data available yet (HKEX may have rate-limited this run).</td></tr>'}
      </tbody>
    </table>
  </div>
</body>
</html>
"""
    OUTPUT_HTML.write_text(html, encoding="utf-8")
    print(f"[INFO] Report written to {OUTPUT_HTML}", flush=True)


# ==========================================
# 5. MAIN EXECUTION PIPELINE
# ==========================================
def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if HISTORY_FILE.exists():
        history_df = pd.read_csv(HISTORY_FILE, dtype={"stock_code": str, "broker_id": str})
    else:
        history_df = pd.DataFrame(columns=["stock_code", "ccass_date", "broker_id", "shares"])

    session = requests.Session()
    results = []
    new_frames = []
    consecutive_failures = 0
    blocked = False

    for code in WATCHLIST:
        print(f"[INFO] Processing {code}.HK ...", flush=True)
        price_df = fetch_price_history(code, days=45)
        if price_df.empty:
            print(f"[WARN] No price data for {code}.HK, skipping.", flush=True)
            continue

        recent_dates = price_df["trade_date"].tail(BOOTSTRAP_DAYS).tolist()
        existing_dates = set(
            history_df.loc[history_df["stock_code"] == code, "ccass_date"].unique()
        )
        missing_dates = [d for d in recent_dates if d not in existing_dates]

        if not blocked:
            for d in missing_dates:
                ccass_day, ok = fetch_ccass_day(session, code, d.replace("-", "/"))
                print(f"  -> {code}.HK ({d}): {len(ccass_day)} rows", flush=True)
                if ok:
                    consecutive_failures = 0
                    if not ccass_day.empty:
                        new_frames.append(ccass_day)
                else:
                    consecutive_failures += 1
                    if consecutive_failures >= 4:
                        print("[ERROR] HKEXnews timed out 4 times in a row. Stopping further scraping.", flush=True)
                        blocked = True
                        break
                time.sleep(random.uniform(1.0, 2.0))

        stock_ccass = history_df[history_df["stock_code"] == code]
        if new_frames:
            combined_new = pd.concat(new_frames, ignore_index=True)
            stock_new = combined_new[combined_new["stock_code"] == code]
            stock_ccass = pd.concat([stock_ccass, stock_new], ignore_index=True).drop_duplicates(
                subset=["stock_code", "ccass_date", "broker_id"]
            )

        res = analyze_stock(price_df, stock_ccass, window=LOOKBACK_WINDOW)
        if res:
            results.append(res)

    if new_frames:
        history_df = pd.concat([history_df] + new_frames, ignore_index=True).drop_duplicates(
            subset=["stock_code", "ccass_date", "broker_id"]
        )
        cutoff = (datetime.now() - timedelta(days=45)).strftime("%Y-%m-%d")
        history_df = history_df[history_df["ccass_date"] >= cutoff]
        history_df.to_csv(HISTORY_FILE, index=False)
        print(f"[INFO] Saved updated CCASS cache to {HISTORY_FILE}", flush=True)

    updated_at = (datetime.utcnow() + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
    generate_html(results, updated_at)


if __name__ == "__main__":
    main()
    # ==========================================
# 6. 主執行流程（增量快取 + 限流熔斷保護）
# ==========================================
def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if HISTORY_FILE.exists():
        history_df = pd.read_csv(HISTORY_FILE, dtype={"stock_code": str, "broker_id": str})
    else:
        history_df = pd.DataFrame(columns=["stock_code", "ccass_date", "broker_id", "shares"])

    now_hkt = datetime.utcnow() + timedelta(hours=8)
    today_str = now_hkt.strftime("%Y-%m-%d")
    skip_today = now_hkt.hour < 18

    session = requests.Session()
    results = []
    new_frames = []
    consecutive_failures = 0
    blocked = False

    for code, meta in WATCHLIST.items():
        print(f"[INFO] Processing {code}.HK ({meta['name']}) ...", flush=True)
        price_df = fetch_price_history(code, days=45)
        if price_df.empty:
            print(f"[WARN] No price data for {code}.HK, skipping.", flush=True)
            continue

        recent_dates = price_df["trade_date"].tail(BOOTSTRAP_DAYS).tolist()
        existing_dates = set(
            history_df.loc[history_df["stock_code"] == code, "ccass_date"].unique()
        )
        missing_dates = [
            d for d in recent_dates
            if d not in existing_dates and not (skip_today and d == today_str)
        ]

        if missing_dates and not blocked:
            tokens = get_hkex_tokens(session)
            if not tokens:
                consecutive_failures += 1
            else:
                for d in missing_dates:
                    ccass_day, ok = fetch_ccass_day(session, tokens, code, d.replace("-", "/"))
                    print(f"  -> {code}.HK ({d}): {len(ccass_day)} rows", flush=True)
                    if ok:
                        consecutive_failures = 0
                        if not ccass_day.empty:
                            new_frames.append(ccass_day)
                    else:
                        consecutive_failures += 1
                        if consecutive_failures >= 6:
                            print("[ERROR] HKEXnews timed out 6 times in a row. Saving partial cache.", flush=True)
                            blocked = True
                            break
                    time.sleep(random.uniform(1.0, 2.0))

        stock_ccass = history_df[history_df["stock_code"] == code]
        if new_frames:
            combined_new = pd.concat(new_frames, ignore_index=True)
            stock_new = combined_new[combined_new["stock_code"] == code]
            stock_ccass = pd.concat([stock_ccass, stock_new], ignore_index=True).drop_duplicates(
                subset=["stock_code", "ccass_date", "broker_id"]
            )

        res = analyze_stock(code, meta, price_df, stock_ccass, window=LOOKBACK_WINDOW)
        if res:
            results.append(res)

    if new_frames:
        history_df = pd.concat([history_df] + new_frames, ignore_index=True).drop_duplicates(
            subset=["stock_code", "ccass_date", "broker_id"]
        )
        cutoff = (datetime.now() - timedelta(days=45)).strftime("%Y-%m-%d")
        history_df = history_df[history_df["ccass_date"] >= cutoff]
        history_df.to_csv(HISTORY_FILE, index=False)
        print(f"[INFO] Saved updated CCASS cache to {HISTORY_FILE}", flush=True)

    updated_at = now_hkt.strftime("%Y-%m-%d %H:%M")
    generate_html(results, updated_at)


if __name__ == "__main__":
    main()
