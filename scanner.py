import re
import time
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf
from bs4 import BeautifulSoup

# ==========================================
# 1. 核心自選監控名單（必掃標的，25 隻）
# ==========================================
WATCHLIST = {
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
BOOTSTRAP_DAYS = 7           # 新入榜股票首次抓取交易日數（確保扣除 T+2 後具完整 5 日）
MAX_EXTRA_GGT_STOCKS = 45    # 每日額外從港股通名單中篩選的活躍股上限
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
BROKER_MAP = {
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
def get_hkex_ggt_watchlist(core_watchlist: dict, max_extra_stocks: int = 45) -> dict:
    combined = dict(core_watchlist)
    if not GGT_CSV_FILE.exists():
        print("[WARN] 找不到 data/ggt_watchlist.csv，將僅掃描核心自選股。", flush=True)
        return combined

    try:
        ggt_df = pd.read_csv(GGT_CSV_FILE, dtype={"stock_code": str})
        ggt_candidates = {}
        for _, row in ggt_df.iterrows():
            code = str(row["stock_code"]).strip().zfill(5)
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
        turnover_list = []

        hist = yf.download(tickers, period="7d", interval="1d", progress=False, group_by="ticker", threads=True)
        for t in tickers:
            try:
                sub = hist[t] if len(tickers) > 1 else hist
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
# 2. 港交所 CCASS 數據抓取
# ==========================================
def fetch_ccass_day(session: requests.Session, stock_code: str, date_str: str) -> tuple[pd.DataFrame, bool]:
    try:
        res_get = session.get(HKEX_URL, headers=HEADERS, timeout=(10, 30))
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

        res_post = session.post(HKEX_URL, data=payload, headers=HEADERS, timeout=(10, 30))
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
# 3. 股價、2800.HK 相對強度、Stage 2 與波幅獲取
# ==========================================
def fetch_benchmark_2800(days: int = 380) -> pd.DataFrame:
    """抓取 2800.HK 盈富基金日線作為跑贏大市基準"""
    df = yf.download("2800.HK", period=f"{days}d", interval="1d", progress=False, auto_adjust=True)
    if df.empty:
        return pd.DataFrame()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.reset_index()
    df["trade_date"] = pd.to_datetime(df["Date"]).dt.strftime("%Y-%m-%d")
    return df[["trade_date", "Close"]].rename(columns={"Close": "bench_close"}).dropna()


def fetch_price_history(stock_code: str, bench_df: pd.DataFrame | None = None, days: int = 380) -> pd.DataFrame:
    ticker = f"{int(stock_code):04d}.HK"
    df = yf.download(ticker, period=f"{days}d", interval="1d", progress=False, auto_adjust=True)
    if df.empty:
        return pd.DataFrame()

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df = df.reset_index()
    df["trade_date"] = pd.to_datetime(df["Date"]).dt.strftime("%Y-%m-%d")
    df = df[["trade_date", "High", "Low", "Close", "Volume"]].rename(
        columns={"High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
    )
    df = df[df["volume"] > 0].sort_values("trade_date").reset_index(drop=True)

    # 合併 2800.HK 計算 Mansfield RS 與 63 日超額回報
    if bench_df is not None and not bench_df.empty:
        df = df.merge(bench_df, on="trade_date", how="left")
        df["bench_close"] = df["bench_close"].ffill()
        df["rs_ratio"] = df["close"] / df["bench_close"]
        df["rs_ma100"] = df["rs_ratio"].rolling(100, min_periods=50).mean()
        df["mrs"] = ((df["rs_ratio"] / df["rs_ma100"]) - 1.0) * 100.0
    else:
        df["bench_close"] = float("nan")
        df["mrs"] = 0.0

    # Stage 2 均線趨勢 (50MA / 200MA) 與 52 週高位距離
    df["ma50"] = df["close"].rolling(50).mean()
    df["ma200"] = df["close"].rolling(200, min_periods=120).mean()
    df["high_52w"] = df["high"].rolling(250, min_periods=60).max()
    df["dist_52w_high"] = ((df["close"] / df["high_52w"]) - 1.0) * 100.0

    # VCP 波幅 (ATR) 與縮量蓄勢
    prev_close = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs()
    ], axis=1).max(axis=1)

    df["atr10"] = tr.rolling(10).mean()
    df["atr60"] = tr.rolling(60).mean()
    df["atr_ratio"] = (df["atr10"] / df["atr60"]).fillna(1.0)

    df["high20_prev"] = df["high"].rolling(20).max().shift(1)
    df["vol_ma5"] = df["volume"].rolling(5).mean()
    df["vol_ma20"] = df["volume"].rolling(20).mean()
    df["vol_ratio"] = (df["volume"] / df["vol_ma20"]).fillna(1.0)
    df["vol_dry_ratio"] = (df["vol_ma5"] / df["vol_ma20"]).fillna(1.0)

    day_range = (df["high"] - df["low"]).replace(0, float("nan"))
    df["close_pos"] = ((df["close"] - df["low"]) / day_range).fillna(0.5)

    return df


# ==========================================
# 4. 新版綜合評分演算法（滿分 100 分：籌碼25 + 主力25 + RS25 + 趨勢蓄勢25）
# ==========================================
def calculate_breakout_score(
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
) -> dict:

    tags = []

    # 1. 籌碼集中度 (滿分 25 分)
    score_cr10 = min(15, max(0, round((cr10_chg / 0.8) * 15)))
    if cr10_chg >= 1.0:
        tags.append(f"CR10急升+{cr10_chg:.1f}%")
    elif cr10_chg >= 0.4:
        tags.append(f"CR10增+{cr10_chg:.1f}%")

    score_retail = 10 if retail_net < 0 else 0
    if retail_net < 0:
        tags.append("散戶減持")
    if part_chg_pct <= -2.0:
        tags.append("貨源歸邊")

    score_ccass = score_cr10 + score_retail

    # 2. 淨化主力資金流向 (滿分 25 分)
    score_smart = min(25, max(0, round((smart_ratio / 0.10) * 25)))
    if smart_ratio >= 0.12:
        tags.append(f"主力吸籌{smart_ratio*100:.0f}%")
    elif smart_ratio >= 0.05:
        tags.append("主力淨買入")
    elif north_net > 0 and score_smart < 6:
        score_smart = 6

    if is_high_risk:
        score_smart = max(0, score_smart - 20)

    # 3. 相對強度 RS vs 2800.HK (滿分 25 分)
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

    # 4. 趨勢與準備向上蓄勢 (滿分 25 分)
    score_trend = 0
    if is_stage2:
        score_trend += 10
        tags.append("📈多頭排列")
    if dist_52w_high >= -20.0:
        score_trend += 5

    is_vcp = atr_ratio <= 0.88
    if is_vcp:
        score_trend += 5
        tags.append("VCP波動收縮")

    is_breakout = pd.notna(high20_prev) and (close_price > high20_prev)
    if is_breakout and vol_ratio >= 1.5 and close_pos >= 0.6:
        score_trend += 5
        tags.append(f"放量{vol_ratio:.1f}倍突破")
    elif is_breakout:
        score_trend += 5
        tags.append("突破20日高")
    elif vol_dry_ratio <= 0.85:
        score_trend += 5
        tags.append("🔇縮量蓄勢")
    elif pd.notna(high20_prev) and (close_price >= high20_prev * 0.95) and close_pos >= 0.5:
        score_trend += 3
        tags.append("逼近前高蓄勢")

    score_tech_rs = score_rs + score_trend
    total = score_ccass + score_smart + score_tech_rs
    grade = "S" if total >= 80 else ("A" if total >= 65 else ("B" if total >= 50 else "C"))

    # 共振定義：高分 + 跑贏2800 + 多頭排列 + 非高危射倉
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


# ==========================================
# 5. T+2 對齊、分級射倉排雷過濾、CR10 與綜合分析
# ==========================================
def analyze_stock(
    stock_code: str,
    meta: dict,
    price_df: pd.DataFrame,
    ccass_df: pd.DataFrame,
    window: int = 5,
) -> dict | None:
    if price_df.empty or ccass_df.empty or len(price_df) < window + 3:
        return None

    ccass_df = ccass_df.copy()
    ccass_df["shares"] = pd.to_numeric(ccass_df["shares"], errors="coerce").fillna(0).astype("int64")

    trading_dates = price_df["trade_date"].sort_values().unique()
    date_map = {trading_dates[i]: trading_dates[i - 2] for i in range(2, len(trading_dates))}

    cr10_records = []
    for c_date, grp in ccass_df.groupby("ccass_date"):
        total_sh = grp["shares"].sum()
        if total_sh <= 0:
            continue
        top10_sh = grp.nlargest(10, "shares")["shares"].sum()
        part_cnt = grp[grp["shares"] > 0]["broker_id"].nunique()
        cr10_records.append({
            "ccass_date": c_date,
            "total_sh": int(total_sh),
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

    # 併入當日 CCASS 總倉位，用作「實質性門檻」判斷
    if not cr10_df.empty:
        merged = merged.merge(cr10_df[["trade_date", "total_sh"]], on="trade_date", how="left")
        merged["total_sh"] = merged["total_sh"].ffill().fillna(0)
    else:
        merged["total_sh"] = 0

    merged["group"] = merged["broker_id"].map(BROKER_MAP).fillna("OTHER")
    merged["is_noise"] = False

    # 分級異常記錄：高危射倉 (high_risk) vs 託管調倉 (neutral)
    daily_high_risk: dict[str, set[str]] = {}
    daily_neutral: dict[str, set[str]] = {}

    # ---------------------------------------------------------
    # 優化排雷 1：區分「託管調倉」與「非託管高危射倉」（加入 0.3% 實質門檻）
    # ---------------------------------------------------------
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

    # ---------------------------------------------------------
    # 優化排雷 2：CCASS 總倉位跳變 (> 0.8%，實物存倉 / 配股 / 提倉)
    # ---------------------------------------------------------
    if not cr10_df.empty:
        for _, row in cr10_df.iterrows():
            pct_chg = float(row["total_sh_pct_chg"])
            if abs(pct_chg) > 0.008:
                flag_txt = "🔴疑似存倉入庫" if pct_chg > 0 else "🔄疑似實物提倉"
                if pct_chg > 0:
                    daily_high_risk.setdefault(row["trade_date"], set()).add(flag_txt)
                else:
                    daily_neutral.setdefault(row["trade_date"], set()).add(flag_txt)

    # ---------------------------------------------------------
    # 優化排雷 3：非託管券商一對一精準射倉 (一增一減誤差 < 5%)
    # ---------------------------------------------------------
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
    warn_tags_set = set()
    neutral_tags_set = set()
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

    # 提取最新技術與 2800.HK 相對強度數據
    latest_price_row = price_df.iloc[-1]
    latest_close = float(latest_price_row["close"])
    atr_ratio = float(latest_price_row["atr_ratio"])
    vol_dry_ratio = float(latest_price_row["vol_dry_ratio"])
    high20_prev = latest_price_row["high20_prev"]
    vol_ratio = float(latest_price_row["vol_ratio"])
    close_pos = float(latest_price_row["close_pos"])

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
        pd.notna(ma50_now) and pd.notna(ma200_now)
        and (latest_close > ma50_now)
        and (ma50_now > ma200_now)
        and (pd.isna(ma200_20d_ago) or ma200_now >= ma200_20d_ago)
    )
    dist_52w_high = float(latest_price_row["dist_52w_high"]) if pd.notna(latest_price_row["dist_52w_high"]) else -99.0

    smart_ratio_val = float(latest["smart_ratio"]) if pd.notna(latest["smart_ratio"]) else 0.0
    inst_net_val = int(latest["inst_cum"])
    north_net_val = int(latest["north_cum"])
    retail_net_val = int(latest["retail_cum"])

    score_info = calculate_breakout_score(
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
    )

    is_signal = bool(
        (smart_ratio_val > 0.10)
        and (retail_net_val < 0)
        and (float(latest["price_chg"] or 0) < 0.08)
        and (not is_high_risk)
    )

    # 一鍵篩選「跑贏2800+蓄勢」條件
    is_rs_setup = bool(
        (mrs_now > 0)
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
        "price_chg_pct": float(latest["price_chg"] * 100) if pd.notna(latest["price_chg"]) else 0.0,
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
# 6. 生成互動式 HTML 儀表板（含 RS 2800、Stage 2 與分級排雷）
# ==========================================
def generate_html(results: list[dict], updated_at: str) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    results_sorted = sorted(results, key=lambda x: (-x["total_score"], -x["mrs"]))

    total_count = len(results_sorted)
    rs_setup_count = sum(1 for r in results_sorted if r["is_rs_setup"])
    resonance_count = sum(1 for r in results_sorted if r["is_resonance"])
    high_score_count = sum(1 for r in results_sorted if r["total_score"] >= 65)

    rows_html = []
    for r in results_sorted:
        chg_cls = "up" if r["price_chg_pct"] >= 0 else "down"
        mrs_cls = "up" if r["mrs"] > 0 else "down"
        ex_cls = "up" if r["excess_ret_63d"] >= 0 else "down"
        smart_cls = "up" if r["smart_ratio_pct"] >= 0 else "down"
        cr10_cls = "up" if r["cr10_chg_pct"] >= 0 else "down"
        inst_cls = "up" if r["inst_net"] >= 0 else "down"
        north_cls = "up" if r["north_net"] >= 0 else "down"
        retail_cls = "up" if r["retail_net"] >= 0 else "down"

        row_cls = "row-resonance" if r["is_resonance"] else ""
        pulse_html = '<span class="pulse-dot" title="跑贏2800 + 籌碼與多頭共振"></span>' if r["is_resonance"] else ""
        grade_cls = f"grade-{r['grade']}"

        stage_html = (
            '<span class="tag-badge">S2多頭</span>'
            if r["is_stage2"]
            else '<span class="sector-tag" style="margin-left:0;">非多頭</span>'
        )
        dist_cls = "up" if r["dist_52w_high"] >= -15.0 else "muted"

        tags_list = list(r["tags"])
        if r["signal"] and "隱蔽吸籌" not in tags_list:
            tags_list.insert(0, "隱蔽吸籌")

        warn_html = "".join(f'<span class="tag-warn">{w}</span>' for w in r["warn_tags"])
        neutral_html = "".join(f'<span class="tag-neutral">{n}</span>' for n in r["neutral_tags"])
        normal_html = "".join(f'<span class="tag-badge">{t}</span>' for t in tags_list)
        tags_html = (warn_html + neutral_html + normal_html) or '<span class="muted">-</span>'

        rs_attr = "1" if r["is_rs_setup"] else "0"
        res_attr = "1" if r["is_resonance"] else "0"
        high_attr = "1" if r["total_score"] >= 65 else "0"
        sig_attr = "1" if r["signal"] else "0"
        cr10_attr = "1" if r["cr10_chg_pct"] > 0 else "0"
        clean_attr = "0" if r["is_suspicious"] else "1"

        rows_html.append(f"""
        <tr class="{row_cls}" data-rssetup="{rs_attr}" data-resonance="{res_attr}" data-highscore="{high_attr}" data-signal="{sig_attr}" data-cr10="{cr10_attr}" data-clean="{clean_attr}" data-search="{r['stock_code']} {r['name']} {r['sector']}">
            <td class="text-left">
                {pulse_html}<strong>{r['stock_code']}.HK</strong> {r['name']}
                <span class="sector-tag">{r['sector']}</span>
            </td>
            <td data-val="{r['total_score']}">
                <span class="score-pill {grade_cls}">{r['total_score']} 分 ({r['grade']})</span>
            </td>
            <td data-val="{r['total_score']}">
                <span class="sub-score" title="籌碼 / 主力 / 技術RS">{r['score_ccass']} / {r['score_smart']} / {r['score_tech']}</span>
            </td>
            <td data-val="{r['close']:.4f}">{r['close']:.2f}</td>
            <td class="{chg_cls}" data-val="{r['price_chg_pct']:.4f}">{r['price_chg_pct']:+.2f}%</td>
            <td data-val="{r['mrs']:.4f}">
                <span class="{mrs_cls}">{r['mrs']:+.2f}</span><br>
                <span class="sub-score {ex_cls}">63日 {r['excess_ret_63d']:+.1f}%</span>
            </td>
            <td data-val="{r['dist_52w_high']:.4f}">
                {stage_html}<br>
                <span class="sub-score {dist_cls}">距高 {r['dist_52w_high']:.1f}%</span>
            </td>
            <td class="{smart_cls}" data-val="{r['smart_ratio_pct']:.4f}">{r['smart_ratio_pct']:+.2f}%</td>
            <td data-val="{r['cr10_pct']:.4f}">{r['cr10_pct']:.2f}%</td>
            <td class="{cr10_cls}" data-val="{r['cr10_chg_pct']:.4f}">{r['cr10_chg_pct']:+.2f}%</td>
            <td class="{inst_cls}" data-val="{r['inst_net']}">{r['inst_net']:+,}</td>
            <td class="{north_cls}" data-val="{r['north_net']}">{r['north_net']:+,}</td>
            <td class="{retail_cls}" data-val="{r['retail_net']}">{r['retail_net']:+,}</td>
            <td class="text-left">{tags_html}</td>
        </tr>
        """)

    table_body = (
        "".join(rows_html)
        if rows_html
        else '<tr><td colspan="14" style="text-align:center; padding:24px;">暫無數據（請確認港交所盤後數據已更新或檢查執行日誌）。</td></tr>'
    )

    template = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>港股通 CCASS 籌碼與突破綜合評分系統</title>
  <style>
    :root {
      --bg: #0d1117;
      --card: #161b22;
      --border: #30363d;
      --text: #e6edf3;
      --muted: #8b949e;
      --up: #3fb950;
      --down: #f85149;
      --gold: #d29922;
    }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang HK", "Microsoft JhengHei", sans-serif;
      background: var(--bg); color: var(--text); margin: 0; padding: 20px;
    }
    .container { max-width: 1560px; margin: 0 auto; }
    h1 { margin: 0 0 6px 0; font-size: 1.55rem; }
    .meta { color: var(--muted); font-size: 0.88rem; margin-bottom: 18px; }
    .kpi-grid {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 12px; margin-bottom: 18px;
    }
    .kpi-card {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 8px; padding: 14px 16px;
    }
    .kpi-label { color: var(--muted); font-size: 0.82rem; margin-bottom: 4px; }
    .kpi-val { font-size: 1.4rem; font-weight: 700; }
    .controls {
      display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
      margin-bottom: 14px;
    }
    .btn {
      background: var(--card); color: var(--text); border: 1px solid var(--border);
      padding: 7px 14px; border-radius: 6px; cursor: pointer; font-size: 0.86rem;
    }
    .btn.active { border-color: var(--up); color: var(--up); background: rgba(63, 185, 80, 0.12); font-weight: 600; }
    .search-box {
      background: var(--card); color: var(--text); border: 1px solid var(--border);
      padding: 7px 12px; border-radius: 6px; font-size: 0.86rem; margin-left: auto; min-width: 210px;
    }
    .table-wrap { overflow-x: auto; border: 1px solid var(--border); border-radius: 8px; }
    table { width: 100%; border-collapse: collapse; background: var(--card); white-space: nowrap; }
    th, td { padding: 10px 11px; text-align: right; border-bottom: 1px solid var(--border); font-size: 0.86rem; }
    th.text-left, td.text-left { text-align: left; }
    th {
      background: #21262d; color: var(--muted); font-weight: 600;
      cursor: pointer; user-select: none;
    }
    th:hover { color: var(--text); }
    tr:hover { background: #1f242c; }
    
    tr.row-resonance {
      background: rgba(63, 185, 80, 0.12) !important;
      border-left: 4px solid var(--up);
    }
    .pulse-dot {
      display: inline-block; width: 8px; height: 8px; background: var(--up);
      border-radius: 50%; margin-right: 6px; animation: pulse 1.5s infinite;
    }
    @keyframes pulse {
      0% { box-shadow: 0 0 0 0 rgba(63, 185, 80, 0.7); }
      70% { box-shadow: 0 0 0 6px rgba(63, 185, 80, 0); }
      100% { box-shadow: 0 0 0 0 rgba(63, 185, 80, 0); }
    }

    .up { color: var(--up); font-weight: 600; }
    .down { color: var(--down); font-weight: 600; }
    .muted { color: var(--muted); }
    .sub-score { font-size: 0.78rem; color: var(--muted); }
    
    .score-pill { display: inline-block; padding: 3px 9px; border-radius: 12px; font-size: 0.82rem; font-weight: 700; }
    .grade-S { background: var(--up); color: #052e16; }
    .grade-A { background: var(--gold); color: #271700; }
    .grade-B { background: #30363d; color: #e6edf3; }
    .grade-C { background: #21262d; color: #8b949e; }

    .sector-tag {
      display: inline-block; margin-left: 6px; padding: 2px 6px;
      font-size: 0.74rem; border-radius: 4px; background: #21262d; color: var(--muted);
    }
    .tag-badge {
      display: inline-block; padding: 2px 7px; margin-right: 4px;
      border-radius: 4px; font-size: 0.75rem; background: rgba(63, 185, 80, 0.14);
      color: var(--up); border: 1px solid rgba(63, 185, 80, 0.35);
    }
    .tag-neutral {
      display: inline-block; padding: 2px 7px; margin-right: 4px;
      border-radius: 4px; font-size: 0.75rem; background: rgba(210, 153, 34, 0.15);
      color: #e3b341; border: 1px solid rgba(210, 153, 34, 0.45);
    }
    .tag-warn {
      display: inline-block; padding: 2px 7px; margin-right: 4px;
      border-radius: 4px; font-size: 0.75rem; background: rgba(248, 81, 73, 0.16);
      color: #ff7b72; border: 1px solid rgba(248, 81, 73, 0.45); font-weight: 600;
    }
  </style>
</head>
<body>
  <div class="container">
    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin-bottom:6px;">
      <h1 style="margin:0;">港股通 CCASS 籌碼集中與動量突破評分儀表板</h1>
      <a href="./backtest.html" style="background:#161b22; color:#3fb950; border:1px solid #3fb950; padding:7px 14px; border-radius:6px; text-decoration:none; font-size:0.86rem; font-weight:600;">📊 查看歷史回測勝率</a>
    </div>
    <div class="meta">最後更新：__UPDATED_AT__ HKT ｜ 滾動窗口：__WINDOW__ 個交易日（已整合 2800.HK 相對強度、Stage 2 趨勢與分級射倉排雷）</div>

    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">監控標的總數</div>
        <div class="kpi-val">__TOTAL_COUNT__ 隻</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">🚀 跑贏 2800 + 多頭蓄勢</div>
        <div class="kpi-val up">__RS_SETUP_COUNT__ 隻</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">🔥 籌碼 + 突破共振</div>
        <div class="kpi-val up">__RESONANCE_COUNT__ 隻</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">⭐ 高分重點關注 (≥65分)</div>
        <div class="kpi-val up">__HIGH_SCORE_COUNT__ 隻</div>
      </div>
    </div>

    <div class="controls">
      <button class="btn active" onclick="filterRows('all', this)">全部標的</button>
      <button class="btn" onclick="filterRows('rssetup', this)">🚀 跑贏2800+蓄勢</button>
      <button class="btn" onclick="filterRows('resonance', this)">🔥 籌碼+突破共振</button>
      <button class="btn" onclick="filterRows('highscore', this)">⭐ S/A級高分 (≥65分)</button>
      <button class="btn" onclick="filterRows('signal', this)">隱蔽吸籌</button>
      <button class="btn" onclick="filterRows('cr10', this)">CR10 上升</button>
      <button class="btn" onclick="filterRows('clean', this)">🛡️ 排除高危射倉</button>
      <input type="text" class="search-box" id="searchInput" placeholder="搜尋代號、名稱或板塊..." onkeyup="applySearch()" />
    </div>

    <div class="table-wrap">
      <table id="ccassTable">
        <thead>
          <tr>
            <th class="text-left" onclick="sortTable(0, false)">股票 / 板塊 ⇅</th>
            <th onclick="sortTable(1, true)">綜合評分 ⇅</th>
            <th onclick="sortTable(2, true)">分項 (籌碼/主力/技術RS) ⇅</th>
            <th onclick="sortTable(3, true)">最新收市 ⇅</th>
            <th onclick="sortTable(4, true)">__WINDOW__日漲跌 ⇅</th>
            <th onclick="sortTable(5, true)">RS vs 2800 ⇅</th>
            <th onclick="sortTable(6, true)">趨勢 / 距52週高 ⇅</th>
            <th onclick="sortTable(7, true)">主力淨買/成交 ⇅</th>
            <th onclick="sortTable(8, true)">CR10 集中度 ⇅</th>
            <th onclick="sortTable(9, true)">CR10 __WINDOW__日變化 ⇅</th>
            <th onclick="sortTable(10, true)">外資淨變動(股) ⇅</th>
            <th onclick="sortTable(11, true)">北水淨變動(股) ⇅</th>
            <th onclick="sortTable(12, true)">散戶淨變動(股) ⇅</th>
            <th class="text-left">異動訊號標籤</th>
          </tr>
        </thead>
        <tbody>
          __TABLE_BODY__
        </tbody>
      </table>
    </div>
  </div>

  <script>
    let currentFilter = 'all';

    function filterRows(mode, btn) {
      currentFilter = mode;
      document.querySelectorAll('.controls .btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      applySearch();
    }

    function applySearch() {
      const q = document.getElementById('searchInput').value.toLowerCase();
      const rows = document.querySelectorAll('#ccassTable tbody tr');
      rows.forEach(tr => {
        if (!tr.dataset.search) return;
        const matchMode =
          currentFilter === 'all' ||
          (currentFilter === 'rssetup' && tr.dataset.rssetup === '1') ||
          (currentFilter === 'resonance' && tr.dataset.resonance === '1') ||
          (currentFilter === 'highscore' && tr.dataset.highscore === '1') ||
          (currentFilter === 'signal' && tr.dataset.signal === '1') ||
          (currentFilter === 'cr10' && tr.dataset.cr10 === '1') ||
          (currentFilter === 'clean' && tr.dataset.clean === '1');
        const matchText = tr.dataset.search.toLowerCase().includes(q);
        tr.style.display = (matchMode && matchText) ? '' : 'none';
      });
    }

    let sortDir = {};
    function sortTable(colIdx, isNumeric) {
      const tbody = document.querySelector('#ccassTable tbody');
      const rows = Array.from(tbody.querySelectorAll('tr')).filter(r => r.dataset.search);
      const asc = !sortDir[colIdx];
      sortDir[colIdx] = asc;

      rows.sort((a, b) => {
        const cellA = a.children[colIdx];
        const cellB = b.children[colIdx];
        if (isNumeric) {
          const vA = parseFloat(cellA.dataset.val || '0');
          const vB = parseFloat(cellB.dataset.val || '0');
          return asc ? vA - vB : vB - vA;
        }
        return asc
          ? cellA.innerText.localeCompare(cellB.innerText)
          : cellB.innerText.localeCompare(cellA.innerText);
      });
      rows.forEach(r => tbody.appendChild(r));
    }
  </script>
</body>
</html>
"""

    html = (
        template.replace("__UPDATED_AT__", updated_at)
        .replace("__WINDOW__", str(LOOKBACK_WINDOW))
        .replace("__TOTAL_COUNT__", str(total_count))
        .replace("__RS_SETUP_COUNT__", str(rs_setup_count))
        .replace("__RESONANCE_COUNT__", str(resonance_count))
        .replace("__HIGH_SCORE_COUNT__", str(high_score_count))
        .replace("__TABLE_BODY__", table_body)
    )
    OUTPUT_HTML.write_text(html, encoding="utf-8")
    print(f"[INFO] Report written to {OUTPUT_HTML}", flush=True)


# ==========================================
# 7. 主執行流程（增量快取 + 限流熔斷保護）
# ==========================================
def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if HISTORY_FILE.exists():
        history_df = pd.read_csv(HISTORY_FILE, dtype={"stock_code": str, "broker_id": str})
    else:
        history_df = pd.DataFrame(columns=["stock_code", "ccass_date", "broker_id", "shares"])

    active_watchlist = get_hkex_ggt_watchlist(WATCHLIST, max_extra_stocks=MAX_EXTRA_GGT_STOCKS)

    print("[INFO] 抓取 2800.HK 基準數據...", flush=True)
    bench_df = fetch_benchmark_2800(days=380)

    session = requests.Session()
    results = []
    new_frames = []
    consecutive_failures = 0
    blocked = False

    for code, meta in active_watchlist.items():
        print(f"[INFO] Processing {code}.HK ({meta['name']}) ...", flush=True)
        price_df = fetch_price_history(code, bench_df, days=380)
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
                    if consecutive_failures >= 5:
                        print("[ERROR] HKEXnews timed out 5 times in a row. Saving partial cache and stopping.", flush=True)
                        blocked = True
                        break
                time.sleep(random.uniform(0.9, 1.8))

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

    hkt = timezone(timedelta(hours=8))
    updated_at = datetime.now(hkt).strftime("%Y-%m-%d %H:%M")
    generate_html(results, updated_at)


if __name__ == "__main__":
    main()
