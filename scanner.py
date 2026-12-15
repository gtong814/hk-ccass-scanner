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
    # 科技與互聯網
    "00700": {"name": "騰訊控股", "sector": "科技"},
    "09988": {"name": "阿里巴巴", "sector": "科技"},
    "01810": {"name": "小米集團", "sector": "科技"},
    "03690": {"name": "美團", "sector": "科技"},
    # AI、算力與光學
    "09660": {"name": "地平線機器人", "sector": "AI/智駕"},
    "00020": {"name": "商湯", "sector": "AI"},
    "01686": {"name": "新意網集團", "sector": "算力基建"},
    "02276": {"name": "康耐特光學", "sector": "AI眼鏡"},
    # 機械人與智能製造
    "09880": {"name": "優必選", "sector": "機械人"},
    "00697": {"name": "首程控股", "sector": "機械人"},
    "09981": {"name": "九方智投控股", "sector": "金融科技"},
    # 半導體
    "00981": {"name": "中芯國際", "sector": "半導體"},
    "01347": {"name": "華虹半導體", "sector": "半導體"},
    # 生物醫藥
    "01177": {"name": "中國生物製藥", "sector": "生物醫藥"},
    "01093": {"name": "石藥集團", "sector": "生物醫藥"},
    "03692": {"name": "翰森製藥", "sector": "生物醫藥"},
    # 黃金與資源
    "02899": {"name": "紫金礦業", "sector": "黃金資源"},
    "06693": {"name": "赤峰黃金", "sector": "黃金"},
    "01818": {"name": "招金礦業", "sector": "黃金"},
    "01787": {"name": "山東黃金", "sector": "黃金"},
    # 保險與金融
    "01299": {"name": "友邦保險", "sector": "保險"},
    "02318": {"name": "中國平安", "sector": "保險"},
    # 港口、基建與新能源車
    "00144": {"name": "招商局港口", "sector": "港口物流"},
    "01766": {"name": "中國中車", "sector": "軌交裝備"},
    "01211": {"name": "比亞迪股份", "sector": "新能源車"},
}

LOOKBACK_WINDOW = 5          # 滾動計算天數（5 個交易日）
BOOTSTRAP_DAYS = 6           # 新入榜股票首次抓取交易日數（扣除週末後加速）
MAX_EXTRA_GGT_STOCKS = 30    # 每日額外從港股通名單中篩選的活躍股上限（可依需要改回 45）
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

# 券商陣營分類字典（外資、北水與散戶 CCASS 編號）
BROKER_MAP: dict[str, str] = {
    # 外資託管行 / 投行
    "C00019": "INSTITUTION",  # 滙豐銀行 (HSBC)
    "C00010": "INSTITUTION",  # 花旗銀行 (Citibank)
    "C00039": "INSTITUTION",  # 渣打銀行 (Standard Chartered)
    "C00093": "INSTITUTION",  # 法國巴黎銀行 (BNP Paribas)
    "C00074": "INSTITUTION",  # 德意志銀行 (Deutsche Bank)
    "C00111": "INSTITUTION",  # 法國興業銀行 (Societe Generale)
    "B01274": "INSTITUTION",  # 摩根士丹利 (Morgan Stanley)
    "B01555": "INSTITUTION",  # 摩根大通 (J.P. Morgan)
    "B01110": "INSTITUTION",  # 摩根大通經紀 (J.P. Morgan Broking)
    "B01451": "INSTITUTION",  # 高盛 (Goldman Sachs)
    "B01161": "INSTITUTION",  # 瑞銀 (UBS)
    "B01224": "INSTITUTION",  # 美林遠東 (Merrill Lynch)
    # 北水席位（港股通）
    "A00003": "NORTHBOUND",   # 中國證券登記結算（滬港通）
    "A00004": "NORTHBOUND",   # 中國證券登記結算（深港通）
    # 散戶 / 互聯網券商
    "B01955": "RETAIL",       # 富途證券 (Futu)
    "B01668": "RETAIL",       # 耀才證券 (Bright Smart)
    "B01345": "RETAIL",       # 輝立證券 (Phillip)
    "C00033": "RETAIL",       # 中銀香港 (BOCHK)
    "B01590": "RETAIL",       # 盈透證券 (IB)
}


# ==========================================
# 1B. 從本地 CSV 讀取港股通名單並按成交額初篩
# ==========================================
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

        print(
            f"[INFO] 港股通名單載入完成：核心 {len(core_watchlist)} 隻 + 活躍港股通 {len(combined) - len(core_watchlist)} 隻（共 {len(combined)} 隻）",
            flush=True,
        )
    except Exception as exc:
        print(f"[WARN] 讀取港股通 CSV 失敗: {exc}", flush=True)

    return combined


# ==========================================
# 2. 港交所 CCASS 數據抓取（支援表單狀態快取重用）
# ==========================================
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
            df_out = _parse_ccass_html(res_post.text, code5, date_str)
            return df_out, True, tokens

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
        print(f"[WARN] 讀取歷史 CCASS 失敗，改用空白紀錄: {exc}", flush=True)
        return pd.DataFrame(columns=["stock_code", "ccass_date", "broker_id", "shares"])


def save_ccass_history(df: pd.DataFrame) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    clean_df = (
        df.drop_duplicates(subset=["stock_code", "ccass_date", "broker_id"], keep="last")
        .sort_values(["stock_code", "ccass_date", "broker_id"])
        .reset_index(drop=True)
    )
    clean_df.to_csv(HISTORY_FILE, index=False)


# ==========================================
# 3. 股價、2800.HK 相對強度、Stage 2 與波幅計算
# ==========================================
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
        columns={
            "Open": "open",
            "High": "high",
            "Low": "low",
            "Close": "close",
            "Volume": "volume",
        }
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
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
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
                tickers,
                period=f"{days}d",
                interval="1d",
                progress=False,
                auto_adjust=True,
                group_by="ticker",
                threads=True,
            )
            if hist is None or hist.empty:
                continue

            if len(tickers) == 1:
                t = tickers[0]
                built = _build_indicators(hist, bench_df=bench_df)
                if not built.empty:
                    result_map[code_by_ticker[t]] = built
            else:
                top_cols = set(hist.columns.get_level_values(0)) if isinstance(hist.columns, pd.MultiIndex) else set()
                for t in tickers:
                    if t not in top_cols:
                        continue
                    built = _build_indicators(hist[t], bench_df=bench_df)
                    if not built.empty:
                        result_map[code_by_ticker[t]] = built
        except Exception as exc:
            print(f"[WARN] 批次下載股價失敗 ({start}~{start + len(batch_codes)}): {exc}", flush=True)

    return result_map


def fetch_price_history(stock_code: str, bench_df: pd.DataFrame | None = None, days: int = 380) -> pd.DataFrame:
    """相容既有外部匯入介面（如 backtest.py）：單檔抓取股價並計算指標。"""
    ticker = f"{int(stock_code):04d}.HK"
    raw = yf.download(ticker, period=f"{days}d", interval="1d", progress=False, auto_adjust=True)
    return _build_indicators(raw, bench_df=bench_df)


# ==========================================
# 4. 硬性否決門檻 + 新版綜合評分演算法
# ==========================================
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

    is_breakout_attempt = pd.notna(high20_prev) and (close_price > high20_prev)
    if is_breakout_attempt:
        rng = max(high_price - low_price, close_price * 0.002)
        upper_wick_ratio = (high_price - close_price) / rng
        if upper_wick_ratio > 0.40 or close_pos < 0.55:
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
            "total": 0,
            "grade": "REJECT",
            "score_ccass": 0,
            "score_smart": 0,
            "score_tech": 0,
            "is_resonance": False,
            "tags": ["🚫未過硬門檻"],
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

    score_rs = 0
    if mrs > 0:
        score_rs += 10
        tags.append("🚀RS跑贏2800")
    if mrs_rising:
        score_rs += 5
    if excess_ret_63d >= 5.0:
        score_rs += 10
    elif excess_ret_63d > 0:
        score_rs += 5

    score_trend = 0
    if is_stage2:
        score_trend += 10
        tags.append("📈多頭排列")
    if dist_52w_high >= -20.0:
        score_trend += 5

    if atr_ratio <= 0.88:
        score_trend += 5
        tags.append("VCP波動收縮")

    is_breakout = pd.notna(high20_prev) and (close_price > high20_prev)
    if is_breakout and vol_ratio >= 1.5 and close_pos >= 0.65:
        score_trend += 5
        tags.append(f"放量{vol_ratio:.1f}倍突破")
    elif is_breakout and vol_ratio >= 1.2 and close_pos >= 0.55:
        score_trend += 3
        tags.append("溫和突破20日高")
    elif is_breakout:
        tags.append("弱勢突破留意")
    elif vol_dry_ratio <= 0.85:
        score_trend += 5
        tags.append("🔇縮量蓄勢")
    elif pd.notna(high20_prev) and (close_price >= high20_prev * 0.95) and close_pos >= 0.5:
        score_trend += 3
        tags.append("逼近前高蓄勢")

    score_tech_rs = min(25, score_rs + score_trend)
    total = score_ccass + score_smart + score_tech_rs
    grade = "S" if total >= 80 else ("A" if total >= 65 else ("B" if total >= 50 else "C"))

    is_resonance = bool(
        (total >= 65)
        and (mrs > 0)
        and is_stage2
        and (not is_high_risk)
    )

    return {
        "total": total,
        "grade": grade,
        "score_ccass": score_ccass,
        "score_smart": score_smart,
        "score_tech": score_tech_rs,
        "is_resonance": is_resonance,
        "tags": tags,
    }


def calculate_breakout_score(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """相容既有外部匯入介面（如 backtest.py）：轉呼叫 calculate_breakout_score_v2。"""
    return calculate_breakout_score_v2(*args, **kwargs)


# ==========================================
# 5. T+2 對齊、分級射倉排雷過濾、CR10 與綜合分析
# ==========================================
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
        top10_sh = int(grp.nlargest(10, "shares")["shares"].sum())
        part_cnt = int(grp[grp["shares"] > 0]["broker_id"].nunique())
        cr10_records.append({
            "ccass_date": c_date,
            "total_sh": total_sh,
            "cr10": (top10_sh / total_sh) * 100.0,
            "participants": part_cnt,
        })

    cr10_df = pd.DataFrame(cr10_records)
    if not cr10_df.empty:
        cr10_df["trade_date"] = cr10_df["ccass_date"].map(date_map)
        cr10_df = cr10_df.dropna(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
        cr10_df["total_sh_pct_chg"] = cr10_df["total_sh"].pct_change().fillna(0.0)

    df = ccass_df.copy().sort_values(["broker_id", "ccass_date"])
    df["net_change"] = df.groupby("broker_id")["shares"].diff()
    df = df.dropna(subset=["net_change"])
    df["trade_date"] = df["ccass_date"].map(date_map)
    df = df.dropna(subset=["trade_date"])

    merged = df.merge(price_df[["trade_date", "close", "volume"]], on="trade_date", how="inner")
    if merged.empty:
        return None

    if not cr10_df.empty:
        merged = merged.merge(cr10_df[["trade_date", "total_sh"]], on="trade_date", how="left")
        merged["total_sh"] = merged["total_sh"].ffill().fillna(0)
    else:
        merged["total_sh"] = 0

    merged["group"] = merged["broker_id"].map(BROKER_MAP).fillna("OTHER")
    merged["is_noise"] = False

    daily_high_risk: dict[str, set[str]] = {}
    daily_neutral: dict[str, set[str]] = {}

    for idx, row in merged.iterrows():
        abs_chg = abs(row["net_change"])
        vol = row["volume"]
        tot_sh = row["total_sh"]
        pct_sh = (abs_chg / tot_sh) if tot_sh > 0 else 0.0
        t_date = row["trade_date"]
        is_cust = row["group"] in ("INSTITUTION", "NORTHBOUND")

        if vol > 0 and abs_chg > (vol * 1.0) and pct_sh >= 0.003:
            merged.at[idx, "is_noise"] = True
            if (not is_cust) and (abs_chg > vol * 1.2 or pct_sh >= 0.005):
                daily_high_risk.setdefault(t_date, set()).add("🔴高危射倉")
            else:
                daily_neutral.setdefault(t_date, set()).add("🔄託管調倉")

    if not cr10_df.empty:
        for _, row in cr10_df.iterrows():
            pct_chg = float(row["total_sh_pct_chg"])
            if abs(pct_chg) > 0.008:
                if pct_chg > 0:
                    daily_high_risk.setdefault(row["trade_date"], set()).add("🔴疑似存倉入庫")
                else:
                    daily_neutral.setdefault(row["trade_date"], set()).add("🔄疑似實物提倉")

    for t_date, grp in merged[~merged["is_noise"]].groupby("trade_date"):
        day_vol = grp["volume"].iloc[0]
        if day_vol <= 0:
            continue
        non_nb = grp[grp["group"] != "NORTHBOUND"]
        big = non_nb[non_nb["net_change"].abs() > (day_vol * 0.30)]
        if len(big) < 2:
            continue
        buys = big[big["net_change"] > 0]
        sells = big[big["net_change"] < 0]
        for b_idx, b_row in buys.iterrows():
            for s_idx, s_row in sells.iterrows():
                diff_ratio = abs(b_row["net_change"] + s_row["net_change"]) / b_row["net_change"]
                if diff_ratio < 0.05:
                    merged.loc[[b_idx, s_idx], "is_noise"] = True
                    both_inst = (b_row["group"] == "INSTITUTION" and s_row["group"] == "INSTITUTION")
                    if both_inst:
                        daily_neutral.setdefault(t_date, set()).add("🔄託管調倉")
                    else:
                        daily_high_risk.setdefault(t_date, set()).add("🔴一對一射倉")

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

    recent_dates = set(daily["trade_date"].tail(window))
    warn_tags_set: set[str] = set()
    neutral_tags_set: set[str] = set()
    for d in recent_dates:
        if d in daily_high_risk:
            warn_tags_set.update(daily_high_risk[d])
        if d in daily_neutral:
            neutral_tags_set.update(daily_neutral[d])

    warn_tags = sorted(warn_tags_set)
    neutral_tags = sorted(neutral_tags_set)
    is_high_risk = len(warn_tags) > 0

    daily["inst_cum"] = daily["INSTITUTION"].rolling(window).sum()
    daily["north_cum"] = daily["NORTHBOUND"].rolling(window).sum()
    daily["retail_cum"] = daily["RETAIL"].rolling(window).sum()
    daily["vol_cum"] = daily["volume"].rolling(window).sum()
    daily["smart_ratio"] = (daily["inst_cum"] + daily["north_cum"]) / daily["vol_cum"]
    daily["price_chg"] = daily["close"].pct_change(window)

    latest = daily.iloc[-1]

    cr10_latest = 0.0
    cr10_chg = 0.0
    part_chg_pct = 0.0
    if not cr10_df.empty:
        cr10_latest = float(cr10_df.iloc[-1]["cr10"])
        ref_idx = max(0, len(cr10_df) - 1 - window)
        cr10_chg = cr10_latest - float(cr10_df.iloc[ref_idx]["cr10"])
        p_now = float(cr10_df.iloc[-1]["participants"])
        p_ref = float(cr10_df.iloc[ref_idx]["participants"])
        if p_ref > 0:
            part_chg_pct = ((p_now - p_ref) / p_ref) * 100.0

    latest_price_row = price_df.iloc[-1]
    latest_close = float(latest_price_row["close"])
    latest_high = float(latest_price_row["high"])
    latest_low = float(latest_price_row["low"])
    atr_ratio = float(latest_price_row["atr_ratio"])
    atr14 = float(latest_price_row["atr14"]) if pd.notna(latest_price_row["atr14"]) else 0.0
    vol_dry_ratio = float(latest_price_row["vol_dry_ratio"])
    high20_prev = latest_price_row["high20_prev"]
    vol_ratio = float(latest_price_row["vol_ratio"])
    close_pos = float(latest_price_row["close_pos"])
    avg_turnover_5d = float(latest_price_row["avg_turnover_5d"])

    mrs_now = float(latest_price_row["mrs"]) if pd.notna(latest_price_row["mrs"]) else 0.0
    mrs_10d_ago = float(price_df["mrs"].iloc[-11]) if len(price_df) >= 11 and pd.notna(price_df["mrs"].iloc[-11]) else mrs_now
    mrs_rising = mrs_now > mrs_10d_ago

    excess_ret_63d = 0.0
    if len(price_df) >= 64 and pd.notna(price_df["bench_close"].iloc[-1]) and pd.notna(price_df["bench_close"].iloc[-64]):
        ret_stock = (price_df["close"].iloc[-1] / price_df["close"].iloc[-64] - 1.0) * 100.0
        ret_bench = (price_df["bench_close"].iloc[-1] / price_df["bench_close"].iloc[-64] - 1.0) * 100.0
        excess_ret_63d = float(ret_stock - ret_bench)

    ma50_now = latest_price_row["ma50"]
    ma200_now = latest_price_row["ma200"]
    ma200_20d_ago = price_df["ma200"].iloc[-20] if len(price_df) >= 20 else ma200_now
    is_stage2 = bool(
        pd.notna(ma50_now)
        and pd.notna(ma200_now)
        and (latest_close > ma50_now)
        and (ma50_now > ma200_now)
        and (pd.isna(ma200_20d_ago) or ma200_now >= ma200_20d_ago)
    )
    dist_52w_high = float(latest_price_row["dist_52w_high"]) if pd.notna(latest_price_row["dist_52w_high"]) else -99.0

    smart_ratio_val = float(latest["smart_ratio"]) if pd.notna(latest["smart_ratio"]) else 0.0
    price_chg_5d = float(latest["price_chg"]) if pd.notna(latest["price_chg"]) else 0.0
    inst_net_val = int(latest["inst_cum"])
    north_net_val = int(latest["north_cum"])
    retail_net_val = int(latest["retail_cum"])

    gate_pass, reject_reasons = passes_hard_gate(
        close_price=latest_close,
        high_price=latest_high,
        low_price=latest_low,
        high20_prev=high20_prev,
        vol_ratio=vol_ratio,
        close_pos=close_pos,
        avg_turnover_hkd=avg_turnover_5d,
        is_high_risk=is_high_risk,
        price_chg_5d=price_chg_5d,
    )

    score_info = calculate_breakout_score_v2(
        cr10_chg=cr10_chg,
        part_chg_pct=part_chg_pct,
        smart_ratio=smart_ratio_val,
        north_net=north_net_val,
        retail_net=retail_net_val,
        mrs=mrs_now,
        mrs_rising=mrs_rising,
        excess_ret_63d=excess_ret_63d,
        is_stage2=is_stage2,
        dist_52w_high=dist_52w_high,
        atr_ratio=atr_ratio,
        vol_dry_ratio=vol_dry_ratio,
        close_price=latest_close,
        high20_prev=high20_prev,
        vol_ratio=vol_ratio,
        close_pos=close_pos,
        is_high_risk=is_high_risk,
        gate_pass=gate_pass,
    )

    stop_candidates = [latest_low * 0.995]
    if atr14 > 0:
        stop_candidates.append(latest_close - 1.5 * atr14)
    stop_loss_price = max(stop_candidates)
    stop_loss_pct = ((latest_close - stop_loss_price) / latest_close * 100.0) if latest_close > 0 else 0.0

    is_signal = bool(
        gate_pass
        and (smart_ratio_val > 0.10)
        and (retail_net_val < 0)
        and (price_chg_5d < 0.08)
        and (not is_high_risk)
    )

    is_rs_setup = bool(
        gate_pass
        and (mrs_now > 0)
        and is_stage2
        and (dist_52w_high >= -20.0)
        and (not is_high_risk)
    )

    return {
        "stock_code": stock_code,
        "name": meta["name"],
        "sector": meta["sector"],
        "latest_trade_date": latest["trade_date"],
        "close": latest_close,
        "price_chg_pct": price_chg_5d * 100.0,
        "stop_loss_price": stop_loss_price,
        "stop_loss_pct": stop_loss_pct,
        "mrs": mrs_now,
        "excess_ret_63d": excess_ret_63d,
        "is_stage2": is_stage2,
        "dist_52w_high": dist_52w_high,
        "is_rs_setup": is_rs_setup,
        "smart_ratio_pct": smart_ratio_val * 100.0,
        "cr10_pct": cr10_latest,
        "cr10_chg_pct": cr10_chg,
        "inst_net": inst_net_val,
        "north_net": north_net_val,
        "retail_net": retail_net_val,
        "vol_ratio": vol_ratio,
        "signal": is_signal,
        "gate_pass": gate_pass,
        "reject_reasons": reject_reasons,
        "total_score": score_info["total"],
        "grade": score_info["grade"],
        "score_ccass": score_info["score_ccass"],
        "score_smart": score_info["score_smart"],
        "score_tech": score_info["score_tech"],
        "is_resonance": score_info["is_resonance"],
        "tags": score_info["tags"],
        "warn_tags": warn_tags,
        "neutral_tags": neutral_tags,
        "is_suspicious": is_high_risk,
    }


# ==========================================
# 6. 生成緊湊單行互動式 HTML 儀表板
# ==========================================
def generate_html(results: list[dict[str, Any]], updated_at: str) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)

    results_sorted = sorted(
        results,
        key=lambda x: (
            1 if x.get("gate_pass", True) else 0,
            float(x.get("total_score", 0.0)),
            float(x.get("mrs", 0.0)),
        ),
        reverse=True,
    )

    total_count = len(results_sorted)
    rs_setup_count = sum(1 for r in results_sorted if r.get("is_rs_setup"))
    resonance_count = sum(1 for r in results_sorted if r.get("is_resonance"))
    sa_count = sum(
        1
        for r in results_sorted
        if (str(r.get("grade", "")) in {"S", "A"} and bool(r.get("gate_pass", True)))
    )
    warn_count = sum(
        1
        for r in results_sorted
        if bool(
            (r.get("reject_reasons") or [])
            or (r.get("warn_tags") or [])
            or r.get("is_suspicious")
            or (not r.get("gate_pass", True))
        )
    )
    clean_count = total_count - warn_count
    other_count = sum(
        1
        for r in results_sorted
        if (
            not bool(
                (r.get("reject_reasons") or [])
                or (r.get("warn_tags") or [])
                or r.get("is_suspicious")
                or (not r.get("gate_pass", True))
            )
            and not bool(r.get("is_rs_setup"))
            and not bool(r.get("is_resonance"))
        )
    )

    rows_html: list[str] = []
    for r in results_sorted:
        gate_ok = bool(r.get("gate_pass", True))
        price_chg_pct = float(r.get("price_chg_pct", 0.0))
        mrs_val = float(r.get("mrs", 0.0))
        excess_ret_63d = float(r.get("excess_ret_63d", 0.0))
        smart_ratio_pct = float(r.get("smart_ratio_pct", 0.0))
        cr10_pct = float(r.get("cr10_pct", 0.0))
        cr10_chg_pct = float(r.get("cr10_chg_pct", 0.0))
        inst_net = int(r.get("inst_net", 0))
        north_net = int(r.get("north_net", 0))
        retail_net = int(r.get("retail_net", 0))
        dist_52w_high = float(r.get("dist_52w_high", -99.0))
        stop_loss_price = float(r.get("stop_loss_price", 0.0))
        stop_loss_pct = float(r.get("stop_loss_pct", 0.0))
        total_score = float(r.get("total_score", 0.0))
        grade = str(r.get("grade", "C"))

        chg_cls = "up" if price_chg_pct >= 0 else "down"
        mrs_cls = "up" if mrs_val > 0 else "down"
        ex_cls = "up" if excess_ret_63d >= 0 else "down"
        smart_cls = "up" if smart_ratio_pct >= 0 else "down"
        cr10_cls = "up" if cr10_chg_pct >= 0 else "down"
        inst_cls = "up" if inst_net >= 0 else "down"
        north_cls = "up" if north_net >= 0 else "down"
        retail_cls = "up" if retail_net >= 0 else "down"
        dist_cls = "up" if dist_52w_high >= -15.0 else "muted"
        stop_cls = "down" if stop_loss_pct >= 8.0 else "muted"

        is_res = bool(r.get("is_resonance"))
        reject_reasons = r.get("reject_reasons") or []
        warn_tags = r.get("warn_tags") or []
        neutral_tags = r.get("neutral_tags") or []
        has_warn = bool(reject_reasons or warn_tags or r.get("is_suspicious") or (not gate_ok))
        is_other = bool((not has_warn) and (not r.get("is_rs_setup")) and (not is_res))

        row_classes: list[str] = []
        if is_res:
            row_classes.append("row-resonance")
        if not gate_ok:
            row_classes.append("row-rejected")
        row_cls_attr = f' class="{" ".join(row_classes)}"' if row_classes else ""

        pulse_html = '<span class="pulse-dot" title="跑贏2800 + 籌碼與多頭共振"></span>' if is_res else ""
        grade_cls = f"grade-{_html.escape(grade)}" if grade in {"S", "A", "B", "C", "REJECT"} else "grade-C"

        stage_html = (
            '<span class="tag-badge">S2</span>'
            if r.get("is_stage2")
            else '<span class="sector-tag" style="margin-left:0;">非S2</span>'
        )

        tags_list = list(r.get("tags") or [])
        if r.get("signal") and "隱蔽吸籌" not in tags_list:
            tags_list.insert(0, "隱蔽吸籌")

        reject_html = "".join(f'<span class="tag-warn">🚫{_html.escape(str(x))}</span>' for x in reject_reasons)
        warn_html = "".join(f'<span class="tag-warn">{_html.escape(str(w))}</span>' for w in warn_tags)
        neutral_html = "".join(f'<span class="tag-neutral">{_html.escape(str(n))}</span>' for n in neutral_tags)
        normal_html = "".join(f'<span class="tag-badge">{_html.escape(str(t))}</span>' for t in tags_list)
        tags_html = (reject_html + warn_html + neutral_html + normal_html) or '<span class="muted">-</span>'

        rs_attr = "1" if r.get("is_rs_setup") else "0"
        res_attr = "1" if is_res else "0"
        sa_attr = "1" if (grade in {"S", "A"} and gate_ok) else "0"
        warn_attr = "1" if has_warn else "0"
        sig_attr = "1" if r.get("signal") else "0"
        cr10_attr = "1" if cr10_chg_pct > 0 else "0"
        clean_attr = "1" if not has_warn else "0"
        other_attr = "1" if is_other else "0"

        code_esc = _html.escape(str(r.get("stock_code", "")))
        name_esc = _html.escape(str(r.get("name", "")))
        sector_esc = _html.escape(str(r.get("sector", "")))
        grade_esc = _html.escape(grade)
        search_val = _html.escape(f"{code_esc} {name_esc} {sector_esc}".lower())

        rows_html.append(f"""
        <tr{row_cls_attr} data-rssetup="{rs_attr}" data-resonance="{res_attr}" data-sa="{sa_attr}" data-warn="{warn_attr}" data-other="{other_attr}" data-signal="{sig_attr}" data-cr10="{cr10_attr}" data-clean="{clean_attr}" data-search="{search_val}">
            <td class="text-left" data-sort-type="text" data-val="{_html.escape((code_esc + ' ' + name_esc).lower())}">
                {pulse_html}<strong>{code_esc}</strong> {name_esc}
                <span class="sector-tag">{sector_esc}</span>
            </td>
            <td data-sort-type="num" data-val="{total_score:.4f}">
                <span class="score-pill {grade_cls}">{total_score:.0f} ({grade_esc})</span>
            </td>
            <td data-sort-type="num" data-val="{total_score:.4f}">
                <span class="sub-score" title="籌碼 / 主力 / 技術RS">{r.get("score_ccass", 0)}/{r.get("score_smart", 0)}/{r.get("score_tech", 0)}</span>
            </td>
            <td data-sort-type="num" data-val="{float(r.get('close', 0.0)):.4f}">{float(r.get("close", 0.0)):.2f}</td>
            <td class="{chg_cls}" data-sort-type="num" data-val="{price_chg_pct:.4f}">{price_chg_pct:+.2f}%</td>
            <td data-sort-type="num" data-val="{stop_loss_pct:.4f}">
                <span>{stop_loss_price:.2f}</span> <span class="sub-score {stop_cls}">(-{stop_loss_pct:.1f}%)</span>
            </td>
            <td data-sort-type="num" data-val="{mrs_val:.4f}">
                <span class="{mrs_cls}">{mrs_val:+.2f}</span> <span class="sub-score {ex_cls}">({excess_ret_63d:+.0f}%)</span>
            </td>
            <td data-sort-type="num" data-val="{dist_52w_high:.4f}">
                {stage_html} <span class="sub-score {dist_cls}">{dist_52w_high:.1f}%</span>
            </td>
            <td class="{smart_cls}" data-sort-type="num" data-val="{smart_ratio_pct:.4f}">{smart_ratio_pct:+.2f}%</td>
            <td data-sort-type="num" data-val="{cr10_pct:.4f}">{cr10_pct:.2f}%</td>
            <td class="{cr10_cls}" data-sort-type="num" data-val="{cr10_chg_pct:.4f}">{cr10_chg_pct:+.2f}%</td>
            <td class="{inst_cls}" data-sort-type="num" data-val="{inst_net}">{inst_net:+,}</td>
            <td class="{north_cls}" data-sort-type="num" data-val="{north_net}">{north_net:+,}</td>
            <td class="{retail_cls}" data-sort-type="num" data-val="{retail_net}">{retail_net:+,}</td>
            <td class="text-left" data-sort-type="text" data-val="{_html.escape(' '.join(tags_list + reject_reasons + warn_tags).lower())}">{tags_html}</td>
        </tr>
        """)

    table_body = (
        "".join(rows_html)
        if rows_html
        else '<tr><td colspan="15" style="text-align:center; padding:18px;">暫無數據（請確認港交所盤後數據已更新或檢查執行日誌）。</td></tr>'
    )

    updated_esc = _html.escape(updated_at)
    counts_json = json.dumps({
        "total": total_count,
        "rs_setup": rs_setup_count,
        "resonance": resonance_count,
        "sa": sa_count,
        "warn": warn_count,
        "clean": clean_count,
        "other": other_count,
    })

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>港股通 CCASS 籌碼與突破綜合評分系統</title>
  <style>
    :root {{
      --bg: #0d1117;
      --card: #161b22;
      --card-hover: #1c222b;
      --border: #30363d;
      --text: #e6edf3;
      --muted: #8b949e;
      --up: #3fb950;
      --down: #f85149;
      --gold: #d29922;
      --accent: #58a6ff;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang HK", "Microsoft JhengHei", sans-serif;
      background: var(--bg);
      color: var(--text);
      margin: 0;
      padding: 12px 16px;
      line-height: 1.3;
    }}
    .container {{ max-width: 1860px; margin: 0 auto; }}
    .header {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: baseline;
      gap: 6px 14px;
      margin-bottom: 10px;
    }}
    h1 {{ margin: 0; font-size: 1.25rem; font-weight: 700; }}
    .meta {{ color: var(--muted); font-size: 0.78rem; }}

    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 8px;
      margin-bottom: 10px;
    }}
    .kpi-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px 12px;
    }}
    .kpi-label {{ color: var(--muted); font-size: 0.75rem; }}
    .kpi-val {{ font-size: 1.15rem; font-weight: 700; margin: 2px 0; }}
    .kpi-sub {{ color: var(--muted); font-size: 0.70rem; }}

    .controls {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      align-items: center;
      margin-bottom: 10px;
    }}
    .btn {{
      background: var(--card);
      color: var(--text);
      border: 1px solid var(--border);
      padding: 5px 10px;
      border-radius: 5px;
      cursor: pointer;
      font-size: 0.78rem;
      transition: border-color 0.15s ease, background 0.15s ease;
    }}
    .btn:hover {{ background: var(--card-hover); border-color: #484f58; }}
    .btn.active {{
      border-color: var(--up);
      color: var(--up);
      background: rgba(63, 185, 80, 0.12);
      font-weight: 600;
    }}
    .btn.btn-warn.active {{
      border-color: var(--down);
      color: var(--down);
      background: rgba(248, 81, 73, 0.14);
      font-weight: 600;
    }}
    .search-box {{
      background: var(--card);
      color: var(--text);
      border: 1px solid var(--border);
      padding: 5px 10px;
      border-radius: 5px;
      font-size: 0.78rem;
      margin-left: auto;
      min-width: 190px;
    }}
    .search-box:focus {{ outline: none; border-color: var(--accent); }}
    .visible-stat {{ color: var(--muted); font-size: 0.76rem; }}

    .table-wrap {{
      overflow-x: auto;
      border: 1px solid var(--border);
      border-radius: 6px;
      background: var(--card);
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      white-space: nowrap;
      font-size: 0.78rem;
    }}
    th, td {{
      padding: 5px 7px;
      text-align: right;
      border-bottom: 1px solid var(--border);
    }}
    th.text-left, td.text-left {{ text-align: left; }}
    th {{
      background: #12161c;
      color: var(--muted);
      font-weight: 600;
      cursor: pointer;
      user-select: none;
      position: sticky;
      top: 0;
      z-index: 1;
    }}
    th:hover {{ color: var(--text); background: #1a2029; }}
    th .sort-ind {{ margin-left: 3px; font-size: 0.68rem; opacity: 0.65; }}
    th.sort-asc .sort-ind::after {{ content: "▲"; color: var(--up); opacity: 1; }}
    th.sort-desc .sort-ind::after {{ content: "▼"; color: var(--up); opacity: 1; }}
    th:not(.sort-asc):not(.sort-desc) .sort-ind::after {{ content: "⇅"; }}

    tbody tr:hover {{ background: var(--card-hover); }}
    tbody tr.row-resonance {{ background: rgba(63, 185, 80, 0.06); }}
    tbody tr.row-rejected {{ opacity: 0.56; }}

    .up {{ color: var(--up); font-weight: 600; }}
    .down {{ color: var(--down); font-weight: 600; }}
    .muted {{ color: var(--muted); }}
    .sub-score {{ font-size: 0.71rem; color: var(--muted); }}

    .sector-tag {{
      display: inline-block;
      margin-left: 4px;
      padding: 0 5px;
      font-size: 0.68rem;
      color: var(--muted);
      background: rgba(139, 148, 158, 0.14);
      border-radius: 3px;
    }}
    .score-pill {{
      display: inline-block;
      padding: 1px 6px;
      border-radius: 999px;
      font-size: 0.72rem;
      font-weight: 700;
      border: 1px solid transparent;
    }}
    .grade-S {{ color: #ffd700; background: rgba(210, 153, 34, 0.18); border-color: rgba(210, 153, 34, 0.45); }}
    .grade-A {{ color: var(--up); background: rgba(63, 185, 80, 0.15); border-color: rgba(63, 185, 80, 0.35); }}
    .grade-B {{ color: var(--accent); background: rgba(88, 166, 255, 0.14); border-color: rgba(88, 166, 255, 0.3); }}
    .grade-C {{ color: var(--muted); background: rgba(139, 148, 158, 0.12); border-color: var(--border); }}
    .grade-REJECT {{ color: var(--down); background: rgba(248, 81, 73, 0.14); border-color: rgba(248, 81, 73, 0.35); }}

    .tag-badge, .tag-warn, .tag-neutral {{
      display: inline-block;
      margin: 0 3px 0 0;
      padding: 0 5px;
      border-radius: 3px;
      font-size: 0.68rem;
    }}
    .tag-badge {{
      color: var(--text);
      background: rgba(88, 166, 255, 0.12);
      border: 1px solid rgba(88, 166, 255, 0.25);
    }}
    .tag-warn {{
      color: var(--down);
      background: rgba(248, 81, 73, 0.14);
      border: 1px solid rgba(248, 81, 73, 0.35);
      font-weight: 600;
    }}
    .tag-neutral {{
      color: var(--gold);
      background: rgba(210, 153, 34, 0.14);
      border: 1px solid rgba(210, 153, 34, 0.32);
    }}

    .pulse-dot {{
      display: inline-block;
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: var(--up);
      margin-right: 4px;
      box-shadow: 0 0 6px var(--up);
      vertical-align: middle;
    }}
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <h1>港股通 CCASS 籌碼與突破綜合評分系統</h1>
      <div class="meta">最後更新：{updated_esc} ｜ 綠升紅跌（CCASS T+2 對齊）</div>
    </div>

    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">掃描總數</div>
        <div class="kpi-val">{total_count}</div>
        <div class="kpi-sub">過門檻 {clean_count} ＝ 蓄勢 {rs_setup_count} ＋ 其餘 {other_count}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">S / A 級候選池</div>
        <div class="kpi-val up">{sa_count}</div>
        <div class="kpi-sub">綜合評分 ≥ 65 且過門檻</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">多維共振標的</div>
        <div class="kpi-val up">{resonance_count}</div>
        <div class="kpi-sub">高分 + 跑贏2800 + 多頭</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">跑贏 2800 + 多頭蓄勢</div>
        <div class="kpi-val up">{rs_setup_count}</div>
        <div class="kpi-sub">MRS &gt; 0 且 Stage 2</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">其餘觀察池（無異常）</div>
        <div class="kpi-val">{other_count}</div>
        <div class="kpi-sub">過門檻但未入蓄勢/共振</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">排雷警示 / 未過門檻</div>
        <div class="kpi-val down">{warn_count}</div>
        <div class="kpi-sub">射倉、存倉或流動性異常</div>
      </div>
    </div>

    <div class="controls">
      <button type="button" class="btn active" data-filter="all">全部 ({total_count})</button>
      <button type="button" class="btn" data-filter="sa">S/A 級 ({sa_count})</button>
      <button type="button" class="btn" data-filter="clean">無異常/過門檻 ({clean_count})</button>
      <button type="button" class="btn" data-filter="resonance">共振 ({resonance_count})</button>
      <button type="button" class="btn" data-filter="rssetup">跑贏2800+蓄勢 ({rs_setup_count})</button>
      <button type="button" class="btn" data-filter="other">其餘觀察池 ({other_count})</button>
      <button type="button" class="btn" data-filter="signal">隱蔽吸籌</button>
      <button type="button" class="btn" data-filter="cr10">CR10 增持</button>
      <button type="button" class="btn btn-warn" data-filter="warn">排雷警示 ({warn_count})</button>
      <span id="visibleCount" class="visible-stat"></span>
      <input id="searchInput" type="search" class="search-box" placeholder="搜尋代號、名稱或板塊..." />
    </div>

    <div class="table-wrap">
      <table id="scannerTable">
        <thead>
          <tr>
            <th class="text-left" data-col="0">標的<span class="sort-ind"></span></th>
            <th data-col="1">總分<span class="sort-ind"></span></th>
            <th data-col="2">籌/主/技<span class="sort-ind"></span></th>
            <th data-col="3">現價<span class="sort-ind"></span></th>
            <th data-col="4">5日漲跌<span class="sort-ind"></span></th>
            <th data-col="5">參考止損<span class="sort-ind"></span></th>
            <th data-col="6">MRS (63日)<span class="sort-ind"></span></th>
            <th data-col="7">趨勢/距高<span class="sort-ind"></span></th>
            <th data-col="8">主力佔比<span class="sort-ind"></span></th>
            <th data-col="9">CR10<span class="sort-ind"></span></th>
            <th data-col="10">CR10變動<span class="sort-ind"></span></th>
            <th data-col="11">機構淨變<span class="sort-ind"></span></th>
            <th data-col="12">北水淨變<span class="sort-ind"></span></th>
            <th data-col="13">散戶淨變<span class="sort-ind"></span></th>
            <th class="text-left" data-col="14">訊號與排雷標籤<span class="sort-ind"></span></th>
          </tr>
        </thead>
        <tbody>
          {table_body}
        </tbody>
      </table>
    </div>
  </div>

  <script>
    (function () {{
      const buttons = Array.from(document.querySelectorAll(".controls .btn[data-filter]"));
      const searchInput = document.getElementById("searchInput");
      const tbody = document.querySelector("#scannerTable tbody");
      const headers = Array.from(document.querySelectorAll("#scannerTable thead th"));
      const visibleCountEl = document.getElementById("visibleCount");

      let activeFilter = "all";
      let sortCol = 1;
      let sortAsc = false;

      function applyFilterAndSearch() {{
        const q = (searchInput.value || "").trim().toLowerCase();
        const rows = Array.from(tbody.querySelectorAll("tr"));
        let shown = 0;

        rows.forEach((tr) => {{
          const searchText = tr.dataset.search || "";
          const matchSearch = !q || searchText.includes(q);

          let matchFilter = true;
          if (activeFilter === "sa") matchFilter = tr.dataset.sa === "1";
          else if (activeFilter === "clean") matchFilter = tr.dataset.clean === "1";
          else if (activeFilter === "resonance") matchFilter = tr.dataset.resonance === "1";
          else if (activeFilter === "rssetup") matchFilter = tr.dataset.rssetup === "1";
          else if (activeFilter === "other") matchFilter = tr.dataset.other === "1";
          else if (activeFilter === "signal") matchFilter = tr.dataset.signal === "1";
          else if (activeFilter === "cr10") matchFilter = tr.dataset.cr10 === "1";
          else if (activeFilter === "warn") matchFilter = tr.dataset.warn === "1";

          const visible = matchSearch && matchFilter;
          tr.style.display = visible ? "" : "none";
          if (visible) shown += 1;
        }});

        visibleCountEl.textContent = `顯示 ${{shown}} / ${{rows.length}} 檔`;
      }}

      function sortByColumn(colIndex, forceAsc) {{
        const rows = Array.from(tbody.querySelectorAll("tr"));
        if (rows.length <= 1) return;

        if (typeof forceAsc === "boolean") {{
          sortAsc = forceAsc;
        }} else if (sortCol === colIndex) {{
          sortAsc = !sortAsc;
        }} else {{
          sortCol = colIndex;
          sortAsc = colIndex === 0 || colIndex === 14;
        }}

        headers.forEach((th) => {{
          th.classList.remove("sort-asc", "sort-desc");
          if (Number(th.dataset.col) === sortCol) {{
            th.classList.add(sortAsc ? "sort-asc" : "sort-desc");
          }}
        }});

        rows.sort((a, b) => {{
          const cellA = a.children[sortCol];
          const cellB = b.children[sortCol];
          const sortType = (cellA && cellA.dataset.sortType) || "num";
          const valA = (cellA && cellA.dataset.val) || "";
          const valB = (cellB && cellB.dataset.val) || "";

          let cmp = 0;
          if (sortType === "text") {{
            cmp = valA.localeCompare(valB, "zh-Hant");
          }} else {{
            const numA = parseFloat(valA);
            const numB = parseFloat(valB);
            const safeA = Number.isNaN(numA) ? -Infinity : numA;
            const safeB = Number.isNaN(numB) ? -Infinity : numB;
            cmp = safeA - safeB;
          }}
          return sortAsc ? cmp : -cmp;
        }});

        rows.forEach((tr) => tbody.appendChild(tr));
        applyFilterAndSearch();
      }}

      buttons.forEach((btn) => {{
        btn.addEventListener("click", () => {{
          buttons.forEach((b) => b.classList.remove("active"));
          btn.classList.add("active");
          activeFilter = btn.dataset.filter || "all";
          applyFilterAndSearch();
        }});
      }});

      searchInput.addEventListener("input", applyFilterAndSearch);

      headers.forEach((th) => {{
        th.addEventListener("click", () => {{
          const idx = Number(th.dataset.col);
          sortByColumn(idx);
        }});
      }});

      sortByColumn(1, false);
    }})();
  </script>
</body>
</html>
"""

    OUTPUT_HTML.write_text(html_doc, encoding="utf-8")
    print(f"[INFO] 儀表板已生成：{OUTPUT_HTML}（共 {total_count} 檔，統計基準：{counts_json}）", flush=True)


# ==========================================
# 7. 主執行流程（批次抓價 + 跳過週末 + 每5檔進度）
# ==========================================
def main() -> None:
    universe = get_hkex_ggt_watchlist(WATCHLIST, MAX_EXTRA_GGT_STOCKS)
    bench_df = fetch_benchmark_2800(days=380)
    history_df = load_ccass_history()

    if bench_df.empty:
        print("[WARN] 2800.HK 基準資料為空，MRS 將以 0.0 計算。", flush=True)

    price_map = batch_fetch_price_histories(list(universe.keys()), bench_df=bench_df, days=380, chunk_size=25)

    now_hkt = datetime.now(HKT_TZ)
    candidate_dates: list[str] = []
    for offset in range(14):
        dt_cand = now_hkt - timedelta(days=offset)
        if dt_cand.weekday() < 5:  # 跳過週六、週日
            candidate_dates.append(dt_cand.strftime("%Y/%m/%d"))

    new_frames: list[pd.DataFrame] = []
    results: list[dict[str, Any]] = []
    cached_tokens: dict[str, str] | None = None

    with requests.Session() as session:
        for idx, (stock_code, meta) in enumerate(universe.items(), start=1):
            if idx % 5 == 1 or idx == len(universe):
                print(f"[PROGRESS] 掃描進度：{idx}/{len(universe)}（{stock_code}.HK {meta['name']}）", flush=True)

            price_df = price_map.get(stock_code, pd.DataFrame())
            if price_df.empty:
                continue

            stock_hist = history_df[history_df["stock_code"] == stock_code].copy()
            existing_days = set(stock_hist["ccass_date"].unique()) if not stock_hist.empty else set()
            target_fetch_count = BOOTSTRAP_DAYS if len(existing_days) < LOOKBACK_WINDOW else 2

            fetched_for_stock = 0
            for d_str in candidate_dates:
                norm_d = d_str.replace("/", "-")
                if norm_d in existing_days:
                    continue
                df_day, ok, cached_tokens = fetch_ccass_day(
                    session, stock_code, d_str, cached_tokens=cached_tokens
                )
                if ok and not df_day.empty:
                    new_frames.append(df_day)
                    fetched_for_stock += 1
                time.sleep(random.uniform(0.15, 0.35))
                if fetched_for_stock >= target_fetch_count:
                    break

            stock_new_frames = [f for f in new_frames if not f.empty and (f["stock_code"] == stock_code).all()]
            combined_ccass = (
                pd.concat([stock_hist] + stock_new_frames, ignore_index=True)
                if stock_new_frames
                else stock_hist
            )
            if not combined_ccass.empty:
                combined_ccass = combined_ccass.drop_duplicates(subset=["stock_code", "ccass_date", "broker_id"], keep="last")

            analysis = analyze_stock(stock_code, meta, price_df, combined_ccass, window=LOOKBACK_WINDOW)
            if analysis is not None:
                results.append(analysis)

    if new_frames:
        all_history = pd.concat([history_df] + new_frames, ignore_index=True)
        save_ccass_history(all_history)

    updated_at = datetime.now(HKT_TZ).strftime("%Y-%m-%d %H:%M:%S HKT")
    generate_html(results, updated_at)


if __name__ == "__main__":
    main()
