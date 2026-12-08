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
# 1. 監控名單配置（20 隻港股通核心標的）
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
}

LOOKBACK_WINDOW = 5          # 滾動計算天數（5 個交易日）
BOOTSTRAP_DAYS = 8           # 首次抓取交易日數（確保扣除 T+2 與差分後仍有完整 5 日）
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

# 券商陣營分類字典
BROKER_MAP = {
    # 外資託管行 / 投行
    "C00019": "INSTITUTION",  # 滙豐銀行 (HSBC)
    "C00010": "INSTITUTION",  # 花旗銀行 (Citibank)
    "C00039": "INSTITUTION",  # 渣打銀行 (Standard Chartered)
    "B01274": "INSTITUTION",  # 摩根士丹利 (Morgan Stanley)
    "B01555": "INSTITUTION",  # 摩根大通 (J.P. Morgan)
    "B01451": "INSTITUTION",  # 高盛 (Goldman Sachs)
    "B01161": "INSTITUTION",  # 瑞銀 (UBS)
    "B01424": "INSTITUTION",  # 美林 (Merrill Lynch)
    # 北水席位（港股通）
    "A00003": "NORTHBOUND",   # 中國證券登記結算（滬港通）
    "A00004": "NORTHBOUND",   # 中國證券登記結算（深港通）
    # 散戶 / 互聯網券商
    "B01955": "RETAIL",       # 富途證券 (Futu)
    "B01491": "RETAIL",       # 耀才證券 (Bright Smart)
    "C00033": "RETAIL",       # 中銀香港 (BOCHK)
    "B01590": "RETAIL",       # 盈透證券 (IB)
}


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
# 3. 股價與成交量獲取
# ==========================================
def fetch_price_history(stock_code: str, days: int = 45) -> pd.DataFrame:
    ticker = f"{int(stock_code):04d}.HK"
    df = yf.download(ticker, period=f"{days}d", interval="1d", progress=False, auto_adjust=True)
    if df.empty:
        return pd.DataFrame()

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df = df.reset_index()
    df["trade_date"] = pd.to_datetime(df["Date"]).dt.strftime("%Y-%m-%d")
    df = df[["trade_date", "Close", "Volume"]].rename(columns={"Close": "close", "Volume": "volume"})
    df = df[df["volume"] > 0].sort_values("trade_date").reset_index(drop=True)
    return df


# ==========================================
# 4. T+2 對齊、射倉過濾、CR10 集中度與吸籌訊號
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

    # 計算每日 CCASS 前十大券商集中度 (CR10)
    cr10_records = []
    for c_date, grp in ccass_df.groupby("ccass_date"):
        total_sh = grp["shares"].sum()
        if total_sh <= 0:
            continue
        top10_sh = grp.nlargest(10, "shares")["shares"].sum()
        cr10_records.append({
            "ccass_date": c_date,
            "cr10": (top10_sh / total_sh) * 100.0,
        })
    cr10_df = pd.DataFrame(cr10_records)
    if not cr10_df.empty:
        cr10_df["trade_date"] = cr10_df["ccass_date"].map(date_map)
        cr10_df = cr10_df.dropna(subset=["trade_date"]).sort_values("trade_date")

    # 計算各券商單日持倉變動並對齊 T+2
    df = ccass_df.copy().sort_values(["broker_id", "ccass_date"])
    df["net_change"] = df.groupby("broker_id")["shares"].diff()
    df = df.dropna(subset=["net_change"])
    df["trade_date"] = df["ccass_date"].map(date_map)
    df = df.dropna(subset=["trade_date"])

    merged = df.merge(price_df[["trade_date", "close", "volume"]], on="trade_date", how="inner")
    if merged.empty:
        return None

    merged["group"] = merged["broker_id"].map(BROKER_MAP).fillna("OTHER")

    # 射倉與非二級市場轉倉過濾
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

    # CR10 最新值與區間變化
    cr10_latest = 0.0
    cr10_chg = 0.0
    if not cr10_df.empty:
        cr10_latest = float(cr10_df.iloc[-1]["cr10"])
        ref_idx = max(0, len(cr10_df) - 1 - window)
        cr10_chg = cr10_latest - float(cr10_df.iloc[ref_idx]["cr10"])

    is_signal = bool(
        (latest["smart_ratio"] > 0.15)
        and (latest["retail_cum"] < 0)
        and (latest["price_chg"] < 0.08)
    )

    return {
        "stock_code": stock_code,
        "name": meta["name"],
        "sector": meta["sector"],
        "latest_trade_date": latest["trade_date"],
        "close": float(latest["close"]),
        "price_chg_pct": float(latest["price_chg"] * 100) if pd.notna(latest["price_chg"]) else 0.0,
        "smart_ratio_pct": float(latest["smart_ratio"] * 100) if pd.notna(latest["smart_ratio"]) else 0.0,
        "cr10_pct": cr10_latest,
        "cr10_chg_pct": cr10_chg,
        "inst_net": int(latest["inst_cum"]),
        "north_net": int(latest["north_cum"]),
        "retail_net": int(latest["retail_cum"]),
        "signal": is_signal,
    }


# ==========================================
# 5. 生成互動式 HTML 儀表板（綠升紅跌配色）
# ==========================================
def generate_html(results: list[dict], updated_at: str) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    results_sorted = sorted(results, key=lambda x: (not x["signal"], -x["smart_ratio_pct"]))

    total_count = len(results_sorted)
    signal_count = sum(1 for r in results_sorted if r["signal"])
    cr10_up_count = sum(1 for r in results_sorted if r["cr10_chg_pct"] > 0)

    rows_html = []
    for r in results_sorted:
        chg_cls = "up" if r["price_chg_pct"] >= 0 else "down"
        smart_cls = "up" if r["smart_ratio_pct"] >= 0 else "down"
        cr10_cls = "up" if r["cr10_chg_pct"] >= 0 else "down"
        retail_cls = "up" if r["retail_net"] >= 0 else "down"

        badge = (
            '<span class="badge signal">隱蔽吸籌</span>'
            if r["signal"]
            else '<span class="badge neutral">觀察中</span>'
        )
        sig_attr = "1" if r["signal"] else "0"
        cr10_attr = "1" if r["cr10_chg_pct"] > 0 else "0"

        rows_html.append(f"""
        <tr data-signal="{sig_attr}" data-cr10="{cr10_attr}" data-search="{r['stock_code']} {r['name']} {r['sector']}">
            <td class="text-left">
                <strong>{r['stock_code']}.HK</strong> {r['name']}
                <span class="sector-tag">{r['sector']}</span>
            </td>
            <td class="text-left">{r['latest_trade_date']}</td>
            <td data-val="{r['close']:.4f}">{r['close']:.2f}</td>
            <td class="{chg_cls}" data-val="{r['price_chg_pct']:.4f}">{r['price_chg_pct']:+.2f}%</td>
            <td class="{smart_cls}" data-val="{r['smart_ratio_pct']:.4f}">{r['smart_ratio_pct']:+.2f}%</td>
            <td data-val="{r['cr10_pct']:.4f}">{r['cr10_pct']:.2f}%</td>
            <td class="{cr10_cls}" data-val="{r['cr10_chg_pct']:.4f}">{r['cr10_chg_pct']:+.2f}%</td>
            <td data-val="{r['inst_net']}">{r['inst_net']:+,}</td>
            <td data-val="{r['north_net']}">{r['north_net']:+,}</td>
            <td class="{retail_cls}" data-val="{r['retail_net']}">{r['retail_net']:+,}</td>
            <td class="text-left">{badge}</td>
        </tr>
        """)

    table_body = (
        "".join(rows_html)
        if rows_html
        else '<tr><td colspan="11" style="text-align:center; padding:24px;">暫無數據（請確認港交所盤後數據已更新或檢查執行日誌）。</td></tr>'
    )

    template = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>港股通 CCASS 隱蔽吸籌與集中度監控</title>
  <style>
    :root {
      --bg: #0d1117;
      --card: #161b22;
      --border: #30363d;
      --text: #e6edf3;
      --muted: #8b949e;
      --up: #3fb950;
      --down: #f85149;
    }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang HK", "Microsoft JhengHei", sans-serif;
      background: var(--bg); color: var(--text); margin: 0; padding: 20px;
    }
    .container { max-width: 1320px; margin: 0 auto; }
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
    th, td { padding: 11px 12px; text-align: right; border-bottom: 1px solid var(--border); font-size: 0.88rem; }
    th.text-left, td.text-left { text-align: left; }
    th {
      background: #21262d; color: var(--muted); font-weight: 600;
      cursor: pointer; user-select: none;
    }
    th:hover { color: var(--text); }
    tr:hover { background: #1f242c; }
    .up { color: var(--up); font-weight: 600; }
    .down { color: var(--down); font-weight: 600; }
    .sector-tag {
      display: inline-block; margin-left: 6px; padding: 2px 6px;
      font-size: 0.74rem; border-radius: 4px; background: #21262d; color: var(--muted);
    }
    .badge { padding: 3px 8px; border-radius: 4px; font-size: 0.78rem; font-weight: 700; }
    .badge.signal { background: rgba(63, 185, 80, 0.2); color: var(--up); border: 1px solid var(--up); }
    .badge.neutral { background: #21262d; color: var(--muted); }
  </style>
</head>
<body>
  <div class="container">
    <h1>港股通 CCASS 隱蔽吸籌與集中度監控儀表板</h1>
    <div class="meta">最後更新：__UPDATED_AT__ HKT ｜ 滾動窗口：__WINDOW__ 個交易日（已對齊 T+2 交收並過濾射倉轉倉雜訊）</div>

    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">監控標的總數</div>
        <div class="kpi-val">__TOTAL_COUNT__ 隻</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">觸發「隱蔽吸籌」訊號</div>
        <div class="kpi-val up">__SIGNAL_COUNT__ 隻</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">CR10 集中度上升</div>
        <div class="kpi-val up">__CR10_UP_COUNT__ 隻</div>
      </div>
    </div>

    <div class="controls">
      <button class="btn active" onclick="filterRows('all', this)">全部標的</button>
      <button class="btn" onclick="filterRows('signal', this)">僅看隱蔽吸籌</button>
      <button class="btn" onclick="filterRows('cr10', this)">CR10 集中度上升</button>
      <input type="text" class="search-box" id="searchInput" placeholder="搜尋代號、名稱或板塊..." onkeyup="applySearch()" />
    </div>

    <div class="table-wrap">
      <table id="ccassTable">
        <thead>
          <tr>
            <th class="text-left" onclick="sortTable(0, false)">股票 / 板塊 ⇅</th>
            <th class="text-left" onclick="sortTable(1, false)">T 交易日 ⇅</th>
            <th onclick="sortTable(2, true)">收市價 ⇅</th>
            <th onclick="sortTable(3, true)">__WINDOW__日漲跌 ⇅</th>
            <th onclick="sortTable(4, true)">主力淨買/成交 ⇅</th>
            <th onclick="sortTable(5, true)">CR10 集中度 ⇅</th>
            <th onclick="sortTable(6, true)">CR10 __WINDOW__日變化 ⇅</th>
            <th onclick="sortTable(7, true)">外資淨變動(股) ⇅</th>
            <th onclick="sortTable(8, true)">北水淨變動(股) ⇅</th>
            <th onclick="sortTable(9, true)">散戶淨變動(股) ⇅</th>
            <th class="text-left">狀態</th>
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
          (currentFilter === 'signal' && tr.dataset.signal === '1') ||
          (currentFilter === 'cr10' && tr.dataset.cr10 === '1');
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
        .replace("__SIGNAL_COUNT__", str(signal_count))
        .replace("__CR10_UP_COUNT__", str(cr10_up_count))
        .replace("__TABLE_BODY__", table_body)
    )
    OUTPUT_HTML.write_text(html, encoding="utf-8")
    print(f"[INFO] Report written to {OUTPUT_HTML}", flush=True)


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
