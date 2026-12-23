from __future__ import annotations

import html as _html
import json
import random
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import requests
import yfinance as yf
from bs4 import BeautifulSoup

# ==========================================
# 1. 核心自選監控名單（必掃標的，25 隻）
# ==========================================
WATCHLIST: dict[str, dict[str, str]] = {
    "00700": {"name": "騰訊控股", "sector": "科技"},
    "09988": {"name": "阿里巴巴", "sector": "科技"},
    "01810": {"name": "小米集團", "sector": "科技"},
    "03690": {"name": "美團", "sector": "科技"},
    "09660": {"name": "地平線機器人", "sector": "AI/智駕"},
    "00020": {"name": "商湯", "sector": "AI"},
    "01686": {"name": "新意網集團", "sector": "算力基建"},
    "02276": {"name": "康耐特光學", "sector": "AI眼鏡"},
    "09880": {"name": "優必選", "sector": "機械人"},
    "00697": {"name": "首程控股", "sector": "機械人"},
    "09981": {"name": "九方智投控股", "sector": "金融科技"},
    "00981": {"name": "中芯國際", "sector": "半導體"},
    "01347": {"name": "華虹半導體", "sector": "半導體"},
    "01177": {"name": "中國生物製藥", "sector": "生物醫藥"},
    "01093": {"name": "石藥集團", "sector": "生物醫藥"},
    "03692": {"name": "翰森製藥", "sector": "生物醫藥"},
    "02899": {"name": "紫金礦業", "sector": "黃金資源"},
    "06693": {"name": "赤峰黃金", "sector": "黃金"},
    "01818": {"name": "招金礦業", "sector": "黃金"},
    "01787": {"name": "山東黃金", "sector": "黃金"},
    "01299": {"name": "友邦保險", "sector": "保險"},
    "02318": {"name": "中國平安", "sector": "保險"},
    "00144": {"name": "招商局港口", "sector": "港口物流"},
    "01766": {"name": "中國中車", "sector": "軌交裝備"},
    "01211": {"name": "比亞迪股份", "sector": "新能源車"},
}

LOOKBACK_WINDOW = 5
BOOTSTRAP_DAYS = 6
MAX_EXTRA_GGT_STOCKS = 30
MIN_TURNOVER_HKD = 30_000_000.0
HKT_TZ = timezone(timedelta(hours=8))

DATA_DIR = Path("data")
HISTORY_FILE = DATA_DIR / "ccass_history.csv"
GGT_CSV_FILE = DATA_DIR / "ggt_watchlist.csv"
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

BROKER_MAP: dict[str, str] = {
    "C00019": "INSTITUTION",
    "C00010": "INSTITUTION",
    "C00039": "INSTITUTION",
    "C00093": "INSTITUTION",
    "C00074": "INSTITUTION",
    "C00111": "INSTITUTION",
    "B01274": "INSTITUTION",
    "B01555": "INSTITUTION",
    "B01110": "INSTITUTION",
    "B01451": "INSTITUTION",
    "B01161": "INSTITUTION",
    "B01224": "INSTITUTION",
    "A00003": "NORTHBOUND",
    "A00004": "NORTHBOUND",
    "B01955": "RETAIL",
    "B01668": "RETAIL",
    "B01345": "RETAIL",
    "C00033": "RETAIL",
    "B01590": "RETAIL",
}


def get_hkex_ggt_watchlist(
    core_watchlist: dict[str, dict[str, str]],
    max_extra_stocks: int = MAX_EXTRA_GGT_STOCKS,
) -> dict[str, dict[str, str]]:
    combined = dict(core_watchlist)
    if not GGT_CSV_FILE.exists():
        print("[WARN] 找不到 data/ggt_watchlist.csv，將僅掃描核心自選股。", flush=True)
        return combined

    try:
        ggt_df = pd.read_csv(GGT_CSV_FILE, dtype={"stock_code": str})
        ggt_candidates: dict[str, dict[str, str]] = {}
        for _, row in ggt_df.iterrows():
            code = str(row.get("stock_code", "")).strip().zfill(5)
            if code in combined or not code.isdigit():
                continue
            ggt_candidates[code] = {
                "name": str(row.get("name", f"{code}.HK")).strip(),
                "sector": str(row.get("sector", "港股通")).strip(),
            }

        if not ggt_candidates:
            return combined

        tickers = [f"{int(c):04d}.HK" for c in ggt_candidates.keys()]
        ticker_to_code = {f"{int(c):04d}.HK": c for c in ggt_candidates.keys()}
        turnover_list: list[tuple[str, float]] = []

        hist = yf.download(tickers, period="7d", interval="1d", progress=False, group_by="ticker", threads=True)
        for t in tickers:
            try:
                sub = (
                    hist[t]
                    if (isinstance(hist.columns, pd.MultiIndex) and t in hist.columns.get_level_values(0))
                    else (hist if len(tickers) == 1 else pd.DataFrame())
                )
                if sub.empty:
                    continue
                sub = sub.dropna(subset=["Close", "Volume"])
                if not sub.empty:
                    avg_tv = float((sub["Close"] * sub["Volume"]).tail(5).mean())
                    turnover_list.append((ticker_to_code[t], avg_tv))
            except Exception:
                continue

        turnover_list.sort(key=lambda x: x[1], reverse=True)
        selected_codes = [c for c, _ in turnover_list[:max_extra_stocks]] or list(ggt_candidates.keys())[:max_extra_stocks]
        for code in selected_codes:
            combined[code] = ggt_candidates[code]
    except Exception as exc:
        print(f"[WARN] 讀取港股通 CSV 失敗: {exc}", flush=True)

    return combined


def _fetch_form_tokens(session: requests.Session) -> dict[str, str]:
    res_get = session.get(HKEX_URL, headers=HEADERS, timeout=(8, 15))
    res_get.raise_for_status()
    soup = BeautifulSoup(res_get.text, "html.parser")
    viewstate = soup.find("input", {"id": "__VIEWSTATE"})
    viewstategen = soup.find("input", {"id": "__VIEWSTATEGENERATOR"})
    eventval = soup.find("input", {"id": "__EVENTVALIDATION"})
    return {
        "__VIEWSTATE": viewstate["value"] if viewstate else "",
        "__VIEWSTATEGENERATOR": viewstategen["value"] if viewstategen else "",
        "__EVENTVALIDATION": eventval["value"] if eventval else "",
    }


def _parse_ccass_html(html_text: str, stock_code: str, date_str: str) -> pd.DataFrame:
    post_soup = BeautifulSoup(html_text, "html.parser")
    rows: list[dict[str, Any]] = []
    table = post_soup.find("table", class_="table-scroll")
    if not table or not table.find("tbody"):
        return pd.DataFrame()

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
    return pd.DataFrame(rows)


def fetch_ccass_day(
    session: requests.Session,
    stock_code: str,
    date_str: str,
    cached_tokens: dict[str, str] | None = None,
) -> tuple[pd.DataFrame, bool, dict[str, str] | None]:
    tokens = dict(cached_tokens) if cached_tokens else None
    today_str = datetime.now(HKT_TZ).strftime("%Y%m%d")
    code5 = stock_code.zfill(5)

    for attempt in range(2):
        try:
            if tokens is None or attempt == 1:
                tokens = _fetch_form_tokens(session)
            payload = {
                "__EVENTTARGET": "",
                "__EVENTARGUMENT": "",
                "__VIEWSTATE": tokens.get("__VIEWSTATE", ""),
                "__VIEWSTATEGENERATOR": tokens.get("__VIEWSTATEGENERATOR", ""),
                "__EVENTVALIDATION": tokens.get("__EVENTVALIDATION", ""),
                "today": today_str,
                "sortBy": "shareholding",
                "sortDirection": "desc",
                "alertMsg": "",
                "txtShareholdingDate": date_str,
                "txtStockCode": code5,
                "txtStockName": "",
                "txtParticipantID": "",
                "txtParticipantName": "",
                "btnSearch": "Search",
            }
            res_post = session.post(HKEX_URL, data=payload, headers=HEADERS, timeout=(8, 15))
            res_post.raise_for_status()
            return _parse_ccass_html(res_post.text, code5, date_str), True, tokens
        except Exception as exc:
            if attempt == 0:
                tokens = None
                continue
            print(f"[WARN] Failed CCASS fetch for {code5} on {date_str}: {exc}", flush=True)
            return pd.DataFrame(), False, None
    return pd.DataFrame(), False, None


def load_ccass_history() -> pd.DataFrame:
    if not HISTORY_FILE.exists():
        return pd.DataFrame(columns=["stock_code", "ccass_date", "broker_id", "shares"])
    try:
        df = pd.read_csv(HISTORY_FILE, dtype={"stock_code": str, "ccass_date": str, "broker_id": str})
        df["stock_code"] = df["stock_code"].str.zfill(5)
        df["shares"] = pd.to_numeric(df["shares"], errors="coerce").fillna(0).astype("int64")
        return df.drop_duplicates(subset=["stock_code", "ccass_date", "broker_id"], keep="last")
    except Exception as exc:
        print(f"[WARN] 讀取歷史 CCASS 失敗: {exc}", flush=True)
        return pd.DataFrame(columns=["stock_code", "ccass_date", "broker_id", "shares"])


def save_ccass_history(df: pd.DataFrame) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    clean_df = (
        df.drop_duplicates(subset=["stock_code", "ccass_date", "broker_id"], keep="last")
        .sort_values(["stock_code", "ccass_date", "broker_id"])
        .reset_index(drop=True)
    )
    clean_df.to_csv(HISTORY_FILE, index=False)


def _build_indicators(raw_df: pd.DataFrame, bench_df: pd.DataFrame | None = None) -> pd.DataFrame:
    if raw_df is None or raw_df.empty:
        return pd.DataFrame()
    df = raw_df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.reset_index()
    date_col = "Date" if "Date" in df.columns else df.columns[0]
    df["trade_date"] = pd.to_datetime(df[date_col]).dt.strftime("%Y-%m-%d")

    needed = ["Open", "High", "Low", "Close", "Volume"]
    if not all(col in df.columns for col in needed):
        return pd.DataFrame()

    df = df[["trade_date", "Open", "High", "Low", "Close", "Volume"]].rename(
        columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
    )
    df = df[df["volume"] > 0].sort_values("trade_date").reset_index(drop=True)
    if df.empty:
        return df

    if bench_df is not None and not bench_df.empty:
        df = df.merge(bench_df, on="trade_date", how="left")
        df["bench_close"] = df["bench_close"].ffill()
        df["rs_ratio"] = df["close"] / df["bench_close"]
        df["rs_ma100"] = df["rs_ratio"].rolling(100, min_periods=50).mean()
        df["mrs"] = ((df["rs_ratio"] / df["rs_ma100"]) - 1.0) * 100.0
    else:
        df["bench_close"] = float("nan")
        df["mrs"] = 0.0

    df["ma50"] = df["close"].rolling(50).mean()
    df["ma200"] = df["close"].rolling(200, min_periods=120).mean()
    df["high_52w"] = df["high"].rolling(250, min_periods=60).max()
    df["dist_52w_high"] = ((df["close"] / df["high_52w"]) - 1.0) * 100.0

    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)

    df["atr14"] = tr.rolling(14).mean()
    df["atr10"] = tr.rolling(10).mean()
    df["atr60"] = tr.rolling(60).mean()
    df["atr_ratio"] = (df["atr10"] / df["atr60"]).fillna(1.0)
    df["high20_prev"] = df["high"].rolling(20).max().shift(1)
    df["vol_ma5"] = df["volume"].rolling(5).mean()
    df["vol_ma20"] = df["volume"].rolling(20).mean()
    df["vol_ratio"] = (df["volume"] / df["vol_ma20"]).fillna(1.0)
    df["vol_dry_ratio"] = (df["vol_ma5"] / df["vol_ma20"]).fillna(1.0)
    df["turnover_hkd"] = df["close"] * df["volume"]
    df["avg_turnover_5d"] = df["turnover_hkd"].rolling(5, min_periods=1).mean()
    day_range = (df["high"] - df["low"]).replace(0, float("nan"))
    df["close_pos"] = ((df["close"] - df["low"]) / day_range).fillna(0.5)
    return df


def fetch_benchmark_2800(days: int = 380) -> pd.DataFrame:
    df = yf.download("2800.HK", period=f"{days}d", interval="1d", progress=False, auto_adjust=True)
    if df.empty:
        return pd.DataFrame()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.reset_index()
    date_col = "Date" if "Date" in df.columns else df.columns[0]
    df["trade_date"] = pd.to_datetime(df[date_col]).dt.strftime("%Y-%m-%d")
    return df[["trade_date", "Close"]].rename(columns={"Close": "bench_close"}).dropna()


def batch_fetch_price_histories(
    stock_codes: list[str],
    bench_df: pd.DataFrame | None = None,
    days: int = 380,
    chunk_size: int = 25,
) -> dict[str, pd.DataFrame]:
    result_map: dict[str, pd.DataFrame] = {}
    if not stock_codes:
        return result_map

    for start in range(0, len(stock_codes), chunk_size):
        batch_codes = stock_codes[start : start + chunk_size]
        tickers = [f"{int(c):04d}.HK" for c in batch_codes]
        code_by_ticker = {f"{int(c):04d}.HK": c for c in batch_codes}
        try:
            hist = yf.download(
                tickers, period=f"{days}d", interval="1d", progress=False, auto_adjust=True, group_by="ticker", threads=True
            )
            if hist is None or hist.empty:
                continue
            if len(tickers) == 1:
                built = _build_indicators(hist, bench_df=bench_df)
                if not built.empty:
                    result_map[code_by_ticker[tickers[0]]] = built
            else:
                top_cols = set(hist.columns.get_level_values(0)) if isinstance(hist.columns, pd.MultiIndex) else set()
                for t in tickers:
                    if t in top_cols:
                        built = _build_indicators(hist[t], bench_df=bench_df)
                        if not built.empty:
                            result_map[code_by_ticker[t]] = built
        except Exception as exc:
            print(f"[WARN] 批次下載股價失敗: {exc}", flush=True)
    return result_map


def fetch_price_history(stock_code: str, bench_df: pd.DataFrame | None = None, days: int = 380) -> pd.DataFrame:
    """相容 backtest.py 單檔呼叫介面。"""
    ticker = f"{int(stock_code):04d}.HK"
    raw = yf.download(ticker, period=f"{days}d", interval="1d", progress=False, auto_adjust=True)
    return _build_indicators(raw, bench_df=bench_df)


def passes_hard_gate(
    close_price: float,
    high_price: float,
    low_price: float,
    high20_prev: float,
    vol_ratio: float,
    close_pos: float,
    avg_turnover_hkd: float,
    is_high_risk: bool,
    price_chg_5d: float,
    min_turnover_hkd: float = MIN_TURNOVER_HKD,
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if pd.notna(avg_turnover_hkd) and avg_turnover_hkd < min_turnover_hkd:
        reasons.append("成交額不足")
    if pd.notna(high20_prev) and (close_price > high20_prev):
        rng = max(high_price - low_price, close_price * 0.002)
        if (high_price - close_price) / rng > 0.40 or close_pos < 0.55:
            reasons.append("突破日上影偏長或收盤偏弱")
        if vol_ratio < 1.2:
            reasons.append("突破量能不足")
    if is_high_risk and price_chg_5d > 0.08:
        reasons.append("高位射倉派發風險")
    return len(reasons) == 0, reasons


def calculate_breakout_score_v2(
    cr10_chg: float,
    part_chg_pct: float,
    smart_ratio: float,
    north_net: int,
    retail_net: int,
    atr_ratio: float,
    close_price: float,
    high20_prev: float,
    vol_ratio: float,
    close_pos: float,
    mrs: float = 0.0,
    mrs_rising: bool = False,
    excess_ret_63d: float = 0.0,
    is_stage2: bool = False,
    dist_52w_high: float = -99.0,
    vol_dry_ratio: float = 1.0,
    is_high_risk: bool = False,
    gate_pass: bool = True,
) -> dict[str, Any]:
    if not gate_pass:
        return {
            "total": 0, "grade": "REJECT", "score_ccass": 0, "score_smart": 0,
            "score_tech": 0, "is_resonance": False, "tags": ["🚫未過硬門檻"],
        }
    tags: list[str] = []
    score_cr10 = min(14, max(0, round((cr10_chg / 0.8) * 14)))
    if cr10_chg >= 1.0:
        tags.append(f"CR10急升+{cr10_chg:.1f}%")
    elif cr10_chg >= 0.4:
        tags.append(f"CR10增+{cr10_chg:.1f}%")
    score_retail = 7 if retail_net < 0 else 0
    if retail_net < 0:
        tags.append("散戶減持")
    score_north_bonus = 4 if north_net > 0 else 0
    if north_net > 0:
        tags.append("北水淨買")
    if part_chg_pct <= -2.0:
        tags.append("貨源歸邊")
    score_ccass = min(25, score_cr10 + score_retail + score_north_bonus)

    score_smart = min(25, max(0, round((smart_ratio / 0.10) * 25)))
    if smart_ratio >= 0.12:
        tags.append(f"主力吸籌{smart_ratio*100:.0f}%")
    elif smart_ratio >= 0.05:
        tags.append("主力淨買入")
    if is_high_risk:
        score_smart = max(0, score_smart - 20)
        tags.append("⚠️異常降權")

    score_rs = (10 if mrs > 0 else 0) + (5 if mrs_rising else 0) + (10 if excess_ret_63d >= 5.0 else (5 if excess_ret_63d > 0 else 0))
    if mrs > 0:
        tags.append("🚀RS跑贏2800")

    score_trend = (10 if is_stage2 else 0) + (5 if dist_52w_high >= -20.0 else 0) + (5 if atr_ratio <= 0.88 else 0)
    if is_stage2:
        tags.append("📈多頭排列")
    if atr_ratio <= 0.88:
        tags.append("VCP波動收縮")
    is_breakout = pd.notna(high20_prev) and (close_price > high20_prev)
    if is_breakout and vol_ratio >= 1.5 and close_pos >= 0.65:
        score_trend += 5
        tags.append(f"放量{vol_ratio:.1f}倍突破")
    elif vol_dry_ratio <= 0.85:
        score_trend += 5
        tags.append("🔇縮量蓄勢")

    score_tech_rs = min(25, score_rs + score_trend)
    total = score_ccass + score_smart + score_tech_rs
    grade = "S" if total >= 80 else ("A" if total >= 65 else ("B" if total >= 50 else "C"))
    is_resonance = bool((total >= 65) and (mrs > 0) and is_stage2 and (not is_high_risk))
    return {
        "total": total, "grade": grade, "score_ccass": score_ccass,
        "score_smart": score_smart, "score_tech": score_tech_rs,
        "is_resonance": is_resonance, "tags": tags,
    }


def calculate_breakout_score(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """相容 backtest.py 評分呼叫介面。"""
    return calculate_breakout_score_v2(*args, **kwargs)


def analyze_stock(
    stock_code: str,
    meta: dict[str, str],
    price_df: pd.DataFrame,
    ccass_df: pd.DataFrame,
    window: int = LOOKBACK_WINDOW,
) -> dict[str, Any] | None:
    if price_df.empty or ccass_df.empty or len(price_df) < window + 3:
        return None
    ccass_df = ccass_df.copy()
    ccass_df["shares"] = pd.to_numeric(ccass_df["shares"], errors="coerce").fillna(0).astype("int64")
    trading_dates = price_df["trade_date"].sort_values().unique()
    if len(trading_dates) < 3:
        return None
    date_map = {trading_dates[i]: trading_dates[i - 2] for i in range(2, len(trading_dates))}

    cr10_records: list[dict[str, Any]] = []
    for c_date, grp in ccass_df.groupby("ccass_date"):
        total_sh = int(grp["shares"].sum())
        if total_sh <= 0:
            continue
        cr10_records.append({
            "ccass_date": c_date,
            "total_sh": total_sh,
            "cr10": (int(grp.nlargest(10, "shares")["shares"].sum()) / total_sh) * 100.0,
            "participants": int(grp[grp["shares"] > 0]["broker_id"].nunique()),
        })
    cr10_df = pd.DataFrame(cr10_records)
    if not cr10_df.empty:
        cr10_df["trade_date"] = cr10_df["ccass_date"].map(date_map)
        cr10_df = cr10_df.dropna(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
        cr10_df["total_sh_pct_chg"] = cr10_df["total_sh"].pct_change().fillna(0.0)

    df = ccass_df.sort_values(["broker_id", "ccass_date"]).copy()
    df["net_change"] = df.groupby("broker_id")["shares"].diff()
    df = df.dropna(subset=["net_change"])
    df["trade_date"] = df["ccass_date"].map(date_map)
    df = df.dropna(subset=["trade_date"])

    merged = df.merge(price_df[["trade_date", "close", "volume"]], on="trade_date", how="inner")
    if merged.empty:
        return None
    merged["group"] = merged["broker_id"].map(BROKER_MAP).fillna("OTHER")
    merged["is_noise"] = False

    daily_high_risk: dict[str, set[str]] = {}
    daily_neutral: dict[str, set[str]] = {}
    for _, row in merged.iterrows():
        if row["volume"] > 0 and abs(row["net_change"]) > row["volume"]:
            daily_high_risk.setdefault(row["trade_date"], set()).add("🔴高危射倉")

    clean = merged[~merged["is_noise"]].copy()
    if clean.empty:
        return None
    daily = clean.pivot_table(
        index=["trade_date", "close", "volume"], columns="group", values="net_change", aggfunc="sum", fill_value=0
    ).reset_index()
    for col in ["INSTITUTION", "NORTHBOUND", "RETAIL"]:
        if col not in daily.columns:
            daily[col] = 0.0
    daily = daily.sort_values("trade_date").reset_index(drop=True)
    if len(daily) < window:
        return None

    recent_dates = set(daily["trade_date"].tail(window))
    warn_tags = sorted({t for d in recent_dates for t in daily_high_risk.get(d, ())})
    neutral_tags = sorted({t for d in recent_dates for t in daily_neutral.get(d, ())})
    is_high_risk = len(warn_tags) > 0

    daily["inst_cum"] = daily["INSTITUTION"].rolling(window).sum()
    daily["north_cum"] = daily["NORTHBOUND"].rolling(window).sum()
    daily["retail_cum"] = daily["RETAIL"].rolling(window).sum()
    daily["vol_cum"] = daily["volume"].rolling(window).sum()
    daily["smart_ratio"] = (daily["inst_cum"] + daily["north_cum"]) / daily["vol_cum"]
    daily["price_chg"] = daily["close"].pct_change(window)
    latest = daily.iloc[-1]

    cr10_latest = float(cr10_df.iloc[-1]["cr10"]) if not cr10_df.empty else 0.0
    ref_idx = max(0, len(cr10_df) - 1 - window) if not cr10_df.empty else 0
    cr10_chg = (cr10_latest - float(cr10_df.iloc[ref_idx]["cr10"])) if not cr10_df.empty else 0.0
    part_chg_pct = 0.0

    lp = price_df.iloc[-1]
    latest_close = float(lp["close"])
    atr14 = float(lp["atr14"]) if pd.notna(lp["atr14"]) else 0.0
    mrs_now = float(lp["mrs"]) if pd.notna(lp["mrs"]) else 0.0
    mrs_rising = bool(len(price_df) >= 11 and pd.notna(price_df["mrs"].iloc[-11]) and mrs_now > float(price_df["mrs"].iloc[-11]))
    excess_ret_63d = 0.0
    if len(price_df) >= 64 and pd.notna(price_df["bench_close"].iloc[-1]) and pd.notna(price_df["bench_close"].iloc[-64]):
        excess_ret_63d = float((price_df["close"].iloc[-1] / price_df["close"].iloc[-64] - price_df["bench_close"].iloc[-1] / price_df["bench_close"].iloc[-64]) * 100.0)

    ma50_now, ma200_now = lp["ma50"], lp["ma200"]
    is_stage2 = bool(pd.notna(ma50_now) and pd.notna(ma200_now) and latest_close > ma50_now > ma200_now)
    dist_52w_high = float(lp["dist_52w_high"]) if pd.notna(lp["dist_52w_high"]) else -99.0
    smart_ratio_val = float(latest["smart_ratio"]) if pd.notna(latest["smart_ratio"]) else 0.0
    price_chg_5d = float(latest["price_chg"]) if pd.notna(latest["price_chg"]) else 0.0
    north_net_val = int(latest["north_cum"])
    retail_net_val = int(latest["retail_cum"])

    gate_pass, reject_reasons = passes_hard_gate(
        latest_close, float(lp["high"]), float(lp["low"]), lp["high20_prev"],
        float(lp["vol_ratio"]), float(lp["close_pos"]), float(lp["avg_turnover_5d"]),
        is_high_risk, price_chg_5d,
    )
    score_info = calculate_breakout_score_v2(
        cr10_chg, part_chg_pct, smart_ratio_val, north_net_val, retail_net_val,
        float(lp["atr_ratio"]), latest_close, lp["high20_prev"], float(lp["vol_ratio"]),
        float(lp["close_pos"]), mrs_now, mrs_rising, excess_ret_63d, is_stage2,
        dist_52w_high, float(lp["vol_dry_ratio"]), is_high_risk, gate_pass,
    )
    stop_loss_price = max([float(lp["low"]) * 0.995] + ([latest_close - 1.5 * atr14] if atr14 > 0 else []))
    stop_loss_pct = ((latest_close - stop_loss_price) / latest_close * 100.0) if latest_close > 0 else 0.0

    return {
        "stock_code": stock_code, "name": meta["name"], "sector": meta["sector"],
        "latest_trade_date": latest["trade_date"], "close": latest_close,
        "price_chg_pct": price_chg_5d * 100.0, "stop_loss_price": stop_loss_price,
        "stop_loss_pct": stop_loss_pct, "mrs": mrs_now, "excess_ret_63d": excess_ret_63d,
        "is_stage2": is_stage2, "dist_52w_high": dist_52w_high,
        "smart_ratio_pct": smart_ratio_val * 100.0, "cr10_pct": cr10_latest,
        "cr10_chg_pct": cr10_chg, "inst_net": int(latest["inst_cum"]),
        "north_net": north_net_val, "retail_net": retail_net_val,
        "vol_ratio": float(lp["vol_ratio"]),
        "signal": bool(gate_pass and smart_ratio_val > 0.10 and retail_net_val < 0 and price_chg_5d < 0.08 and not is_high_risk),
        "gate_pass": gate_pass, "reject_reasons": reject_reasons,
        "total_score": score_info["total"], "grade": score_info["grade"],
        "score_ccass": score_info["score_ccass"], "score_smart": score_info["score_smart"],
        "score_tech": score_info["score_tech"], "is_resonance": score_info["is_resonance"],
        "tags": score_info["tags"], "warn_tags": warn_tags,
        "neutral_tags": neutral_tags, "is_high_risk": is_high_risk,
    }


def generate_dashboard(results: list[dict[str, Any]], updated_at: str) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    sorted_results = sorted(
        results,
        key=lambda r: (1 if r.get("is_resonance") else 0, 1 if r.get("signal") else 0, r.get("total_score", 0)),
        reverse=True,
    )
    (DATA_DIR / "latest.json").write_text(
        json.dumps({"updated_at": updated_at, "count": len(sorted_results), "rows": sorted_results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    rows_html: list[str] = []
    for r in sorted_results:
        chg = float(r.get("price_chg_pct", 0.0))
        chg_cls = "pos" if chg > 0 else ("neg" if chg < 0 else "flat")
        grade = str(r.get("grade", "C"))
        tags_txt = " ".join(f'<span class="tag">{_html.escape(str(t))}</span>' for t in (r.get("tags") or []) + (r.get("warn_tags") or []))
        sig_txt = "🔥共振" if r.get("is_resonance") else ("⚡吸籌" if r.get("signal") else ("🚫否決" if not r.get("gate_pass") else "—"))
        rows_html.append(
            f"<tr><td><b>{_html.escape(r['stock_code'])}</b> {_html.escape(r['name'])}</td>"
            f"<td>{_html.escape(r['sector'])}</td>"
            f"<td><span class='badge grade-{grade.lower()}'>{_html.escape(grade)} ({r['total_score']})</span></td>"
            f"<td>{sig_txt}</td><td>{r['close']:.2f}</td><td class='{chg_cls}'>{chg:+.2f}%</td>"
            f"<td>{r['mrs']:+.1f}%</td><td>{r['smart_ratio_pct']:.1f}%</td>"
            f"<td>{r['cr10_pct']:.2f}% ({r['cr10_chg_pct']:+.2f})</td>"
            f"<td>{r['stop_loss_price']:.2f} (-{r['stop_loss_pct']:.1f}%)</td><td class='tags'>{tags_txt}</td></tr>"
        )
    html_doc = f"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"/><title>HKEX CCASS 雷達</title>
<style>
body{{font-family:sans-serif;background:#0d1117;color:#e6edf3;padding:20px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{padding:8px;border-bottom:1px solid #21262d;white-space:nowrap}}
.pos{{color:#2ea043;font-weight:700}}.neg{{color:#f85149;font-weight:700}}
.badge{{padding:2px 7px;border-radius:999px;background:#30363d}}
.tag{{display:inline-block;background:#21262d;padding:1px 5px;margin:1px;border-radius:4px;font-size:11px}}
.nav-link{{color:#3fb950;text-decoration:none;border:1px solid #3fb950;padding:6px 12px;border-radius:6px;font-size:13px}}
</style></head><body>
<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px">
  <h1>HKEX CCASS 籌碼與突破雷達（綠升紅跌）</h1>
  <a href="./backtest.html" class="nav-link">查看歷史回測報告 →</a>
</div>
<p>更新時間：{_html.escape(updated_at)}｜標的：{len(sorted_results)} 隻</p>
<table><thead><tr><th>股票</th><th>板塊</th><th>評分</th><th>狀態</th><th>現價</th><th>5日升跌</th><th>MRS</th><th>主力佔量</th><th>CR10</th><th>止損</th><th>標籤</th></tr></thead>
<tbody>{''.join(rows_html)}</tbody></table></body></html>"""
    OUTPUT_HTML.write_text(html_doc, encoding="utf-8")


def main() -> None:
    started_at = datetime.now(HKT_TZ).strftime("%Y-%m-%d %H:%M:%S HKT")
    universe = get_hkex_ggt_watchlist(WATCHLIST, max_extra_stocks=MAX_EXTRA_GGT_STOCKS)
    stock_codes = list(universe.keys())
    bench_df = fetch_benchmark_2800(days=380)
    price_map = batch_fetch_price_histories(stock_codes, bench_df=bench_df, days=380, chunk_size=25)
    history_df = load_ccass_history()

    dates = sorted({d for df in price_map.values() if not df.empty for d in df["trade_date"].tail(BOOTSTRAP_DAYS + LOOKBACK_WINDOW)})
    existing_pairs = set(zip(history_df["stock_code"], history_df["ccass_date"])) if not history_df.empty else set()
    session = requests.Session()
    cached_tokens: dict[str, str] | None = None
    new_frames: list[pd.DataFrame] = []

    for code in stock_codes:
        missing = [d for d in dates if (code, d) not in existing_pairs][-BOOTSTRAP_DAYS:]
        for iso_date in missing:
            df_day, ok, cached_tokens = fetch_ccass_day(session, code, iso_date.replace("-", "/"), cached_tokens)
            if ok and not df_day.empty:
                new_frames.append(df_day)
            time.sleep(random.uniform(0.35, 0.85))

    if new_frames:
        history_df = pd.concat([history_df, *new_frames], ignore_index=True)
        save_ccass_history(history_df)

    results = [
        res for code, meta in universe.items()
        if (res := analyze_stock(code, meta, price_map.get(code, pd.DataFrame()), history_df[history_df["stock_code"] == code] if not history_df.empty else pd.DataFrame())) is not None
    ]
    generate_dashboard(results, updated_at=started_at)


if __name__ == "__main__":
    main()
