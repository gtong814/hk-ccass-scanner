from __future__ import annotations

import html as _html
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from scanner import (
    BROKER_MAP,
    DOCS_DIR,
    HISTORY_FILE,
    LOOKBACK_WINDOW,
    WATCHLIST,
    calculate_breakout_score,
    fetch_benchmark_2800,
    fetch_price_history,
)

# ==========================================
# 回測參數設定
# ==========================================
HOLDING_PERIODS = [5, 10, 20]  # 統計買入後持有 5日、10日、20日 的表現
MIN_TOTAL_SCORE = 55           # 最低買入總分門檻
REQUIRE_RESONANCE = False      # False = 回測所有達標股；True = 僅限共振突破股
OUTPUT_BACKTEST_HTML = DOCS_DIR / "backtest.html"


def run_stock_backtest(stock_code: str, meta: dict, price_df: pd.DataFrame, ccass_df: pd.DataFrame) -> list[dict]:
    if price_df.empty or ccass_df.empty or len(price_df) < 30:
        return []

    code5 = str(stock_code).zfill(5)
    ccass_df = ccass_df.copy()
    ccass_df["shares"] = pd.to_numeric(ccass_df["shares"], errors="coerce").fillna(0).astype("int64")

    trading_dates = price_df["trade_date"].sort_values().unique()
    if len(trading_dates) < 3:
        return []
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
            "cr10": (top10_sh / total_sh) * 100.0,
            "participants": part_cnt,
        })
    cr10_df = pd.DataFrame(cr10_records)
    if cr10_df.empty:
        return []

    cr10_df["trade_date"] = cr10_df["ccass_date"].map(date_map)
    cr10_df = cr10_df.dropna(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)

    df = ccass_df.sort_values(["broker_id", "ccass_date"]).copy()
    df["net_change"] = df.groupby("broker_id")["shares"].diff()
    df = df.dropna(subset=["net_change"])
    df["trade_date"] = df["ccass_date"].map(date_map)
    df = df.dropna(subset=["trade_date"])

    merged = df.merge(price_df[["trade_date", "close", "volume"]], on="trade_date", how="inner")
    if merged.empty:
        return []

    merged["group"] = merged["broker_id"].map(BROKER_MAP).fillna("OTHER")
    merged["is_noise"] = merged["net_change"].abs() > (merged["volume"] * 0.85)
    clean = merged[~merged["is_noise"]].copy()
    if clean.empty:
        return []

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
    if len(daily) < LOOKBACK_WINDOW + 1:
        return []

    daily["inst_cum"] = daily["INSTITUTION"].rolling(LOOKBACK_WINDOW).sum()
    daily["north_cum"] = daily["NORTHBOUND"].rolling(LOOKBACK_WINDOW).sum()
    daily["retail_cum"] = daily["RETAIL"].rolling(LOOKBACK_WINDOW).sum()
    daily["vol_cum"] = daily["volume"].rolling(LOOKBACK_WINDOW).sum()
    daily["smart_ratio"] = (daily["inst_cum"] + daily["north_cum"]) / daily["vol_cum"].replace(0, np.nan)

    trades = []
    date_to_pos = {d: idx for idx, d in enumerate(price_df["trade_date"])}

    for i in range(LOOKBACK_WINDOW, len(daily)):
        row = daily.iloc[i]
        t_date = row["trade_date"]
        if t_date not in date_to_pos:
            continue

        p_idx = date_to_pos[t_date]
        signal_idx = p_idx + 2
        entry_idx = p_idx + 3
        if entry_idx >= len(price_df):
            continue

        signal_row = price_df.iloc[signal_idx]
        entry_price = float(price_df.iloc[entry_idx]["close"])
        entry_date = price_df.iloc[entry_idx]["trade_date"]

        cr10_sub = cr10_df[cr10_df["trade_date"] <= t_date]
        if cr10_sub.empty:
            continue
        cr10_now = float(cr10_sub.iloc[-1]["cr10"])
        ref_i = max(0, len(cr10_sub) - 1 - LOOKBACK_WINDOW)
        cr10_chg = cr10_now - float(cr10_sub.iloc[ref_i]["cr10"])
        p_now = float(cr10_sub.iloc[-1]["participants"])
        p_ref = float(cr10_sub.iloc[ref_i]["participants"])
        part_chg_pct = ((p_now - p_ref) / p_ref * 100.0) if p_ref > 0 else 0.0

        sig_close = float(signal_row["close"])
        sig_ma50 = signal_row.get("ma50", np.nan)
        sig_ma200 = signal_row.get("ma200", np.nan)
        is_stage2 = bool(pd.notna(sig_ma50) and pd.notna(sig_ma200) and sig_close > sig_ma50 > sig_ma200)
        mrs_val = float(signal_row.get("mrs", 0.0)) if pd.notna(signal_row.get("mrs", 0.0)) else 0.0

        score_info = calculate_breakout_score(
            cr10_chg=cr10_chg,
            part_chg_pct=part_chg_pct,
            smart_ratio=float(row["smart_ratio"] or 0.0) if pd.notna(row["smart_ratio"]) else 0.0,
            north_net=int(row["north_cum"]),
            retail_net=int(row["retail_cum"]),
            atr_ratio=float(signal_row.get("atr_ratio", 1.0)),
            close_price=sig_close,
            high20_prev=signal_row.get("high20_prev", np.nan),
            vol_ratio=float(signal_row.get("vol_ratio", 1.0)),
            close_pos=float(signal_row.get("close_pos", 0.5)),
            mrs=mrs_val,
            is_stage2=is_stage2,
            dist_52w_high=float(signal_row.get("dist_52w_high", -99.0)) if pd.notna(signal_row.get("dist_52w_high", np.nan)) else -99.0,
            vol_dry_ratio=float(signal_row.get("vol_dry_ratio", 1.0)),
        )

        if score_info["total"] < MIN_TOTAL_SCORE:
            continue
        if REQUIRE_RESONANCE and not score_info["is_resonance"]:
            continue

        trade_record = {
            "stock_code": code5,
            "name": meta["name"],
            "sector": meta["sector"],
            "signal_date": signal_row["trade_date"],
            "entry_date": entry_date,
            "entry_price": entry_price,
            "score": score_info["total"],
            "is_resonance": score_info["is_resonance"],
        }

        for h in HOLDING_PERIODS:
            exit_idx = entry_idx + h
            if exit_idx < len(price_df):
                exit_price = float(price_df.iloc[exit_idx]["close"])
                trade_record[f"ret_{h}d"] = round(((exit_price - entry_price) / entry_price) * 100.0, 2)
            else:
                trade_record[f"ret_{h}d"] = np.nan

        trades.append(trade_record)

    return trades


def generate_backtest_html(all_trades: list[dict], updated_at: str) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    res_df = pd.DataFrame(all_trades) if all_trades else pd.DataFrame()

    summary_cards = []
    for h in HOLDING_PERIODS:
        col = f"ret_{h}d"
        valid = res_df[col].dropna() if (not res_df.empty and col in res_df.columns) else pd.Series(dtype=float)

        if not valid.empty:
            win_rate = (valid > 0).mean() * 100.0
            avg_ret = valid.mean()
            max_gain = valid.max()
            max_loss = valid.min()
            ret_cls = "up" if avg_ret >= 0 else "down"
            summary_cards.append(f"""
            <div class="kpi-card">
              <div class="kpi-label">持有 {h} 個交易日表現（樣本 {len(valid)} 筆）</div>
              <div class="kpi-val {ret_cls}">勝率 {win_rate:.1f}% ｜ 均回報 {avg_ret:+.2f}%</div>
              <div class="sub-info">最佳 <span class="up">{max_gain:+.2f}%</span> ｜ 最差 <span class="down">{max_loss:+.2f}%</span></div>
            </div>
            """)
        else:
            summary_cards.append(f"""
            <div class="kpi-card">
              <div class="kpi-label">持有 {h} 個交易日表現</div>
              <div class="kpi-val muted">累積樣本中...</div>
              <div class="sub-info">隨每日 CCASS 數據累積自動更新</div>
            </div>
            """)

    rows_html = []
    if not res_df.empty:
        res_sorted = res_df.sort_values(["entry_date", "score"], ascending=[False, False])
        for _, r in res_sorted.iterrows():
            res_badge = '<span class="badge-res">🔥 共振突破</span>' if r["is_resonance"] else '<span class="badge-norm">高分達標</span>'
            ret_cells = []
            for h in HOLDING_PERIODS:
                val = r.get(f"ret_{h}d", np.nan)
                if pd.notna(val):
                    cls = "up" if val >= 0 else "down"
                    ret_cells.append(f'<td class="{cls}">{val:+.2f}%</td>')
                else:
                    ret_cells.append('<td class="muted">未滿期</td>')

            rows_html.append(f"""
            <tr>
              <td class="text-left"><strong>{_html.escape(str(r['stock_code']))}.HK</strong> {_html.escape(str(r['name']))} <span class="sector-tag">{_html.escape(str(r['sector']))}</span></td>
              <td>{_html.escape(str(r['signal_date']))}</td>
              <td>{_html.escape(str(r['entry_date']))}</td>
              <td>${float(r['entry_price']):.2f}</td>
              <td><strong>{int(r['score'])} 分</strong></td>
              <td class="text-left">{res_badge}</td>
              {''.join(ret_cells)}
            </tr>
            """)

    table_body = "".join(rows_html) if rows_html else (
        '<tr><td colspan="9" style="text-align:center; padding:28px; color:#8b949e;">'
        '目前快取天數內尚無觸發紀錄，隨著每日 GitHub Actions 自動累積歷史籌碼數據，勝率統計將自動呈現於此。</td></tr>'
    )

    html = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>港股 CCASS 策略歷史回測勝率報告</title>
  <style>
    :root {{ --bg:#0d1117; --card:#161b22; --border:#30363d; --text:#e6edf3; --muted:#8b949e; --up:#3fb950; --down:#f85149; }}
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang HK", "Microsoft JhengHei", sans-serif; background:var(--bg); color:var(--text); margin:0; padding:20px; }}
    .container {{ max-width: 1320px; margin: 0 auto; }}
    .top-bar {{ display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:16px; }}
    .back-btn {{ background:var(--card); color:var(--up); border:1px solid var(--up); padding:8px 14px; border-radius:6px; text-decoration:none; font-size:0.88rem; font-weight:600; }}
    .meta {{ color:var(--muted); font-size:0.86rem; margin-bottom:18px; }}
    .kpi-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(260px, 1fr)); gap:12px; margin-bottom:20px; }}
    .kpi-card {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:16px; }}
    .kpi-label {{ color:var(--muted); font-size:0.84rem; margin-bottom:6px; }}
    .kpi-val {{ font-size:1.25rem; font-weight:700; margin-bottom:4px; }}
    .sub-info {{ font-size:0.8rem; color:var(--muted); }}
    .table-wrap {{ overflow-x:auto; border:1px solid var(--border); border-radius:8px; }}
    table {{ width:100%; border-collapse:collapse; background:var(--card); white-space:nowrap; }}
    th, td {{ padding:11px 14px; text-align:right; border-bottom:1px solid var(--border); font-size:0.88rem; }}
    th.text-left, td.text-left {{ text-align:left; }}
    th {{ background:#21262d; color:var(--muted); font-weight:600; }}
    .up {{ color:var(--up); font-weight:600; }}
    .down {{ color:var(--down); font-weight:600; }}
    .muted {{ color:var(--muted); }}
    .sector-tag {{ margin-left:6px; padding:2px 6px; font-size:0.74rem; border-radius:4px; background:#21262d; color:var(--muted); }}
    .badge-res {{ padding:2px 7px; border-radius:4px; font-size:0.76rem; background:rgba(63,185,80,0.16); color:var(--up); border:1px solid var(--up); }}
    .badge-norm {{ padding:2px 7px; border-radius:4px; font-size:0.76rem; background:#21262d; color:var(--muted); }}
  </style>
</head>
<body>
  <div class="container">
    <div class="top-bar">
      <h1 style="margin:0; font-size:1.5rem;">📊 CCASS 評分策略歷史回測報告</h1>
      <a href="./index.html" class="back-btn">← 返回即時掃描儀表板</a>
    </div>
    <div class="meta">最後更新：{_html.escape(updated_at)} HKT ｜ 買入條件：綜合評分 ≥ {MIN_TOTAL_SCORE} 分（嚴格按 T+2 晚間公佈後於 T+3 收市買入計算，無未來函數）</div>
    <div class="kpi-grid">{''.join(summary_cards)}</div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th class="text-left">股票 / 板塊</th>
            <th>訊號日 (T+2)</th>
            <th>進場日 (T+3)</th>
            <th>進場價</th>
            <th>當時評分</th>
            <th class="text-left">訊號類型</th>
            <th>持有 5 日回報</th>
            <th>持有 10 日回報</th>
            <th>持有 20 日回報</th>
          </tr>
        </thead>
        <tbody>{table_body}</tbody>
      </table>
    </div>
  </div>
</body>
</html>
"""
    OUTPUT_BACKTEST_HTML.write_text(html, encoding="utf-8")
    print(f"[INFO] Backtest HTML report written to {OUTPUT_BACKTEST_HTML}", flush=True)


def main() -> None:
    hkt = timezone(timedelta(hours=8))
    updated_at = datetime.now(hkt).strftime("%Y-%m-%d %H:%M")

    if not HISTORY_FILE.exists():
        generate_backtest_html([], updated_at)
        return

    history_df = pd.read_csv(HISTORY_FILE, dtype={"stock_code": str, "broker_id": str})
    history_df["stock_code"] = history_df["stock_code"].str.zfill(5)
    all_codes = sorted(history_df["stock_code"].unique())

    bench_df = fetch_benchmark_2800(days=380)
    all_trades = []

    for code in all_codes:
        meta = WATCHLIST.get(code, {"name": f"{code}.HK", "sector": "港股通"})
        price_df = fetch_price_history(code, bench_df=bench_df, days=380)
        stock_ccass = history_df[history_df["stock_code"] == code]
        trades = run_stock_backtest(code, meta, price_df, stock_ccass)
        all_trades.extend(trades)

    generate_backtest_html(all_trades, updated_at)


if __name__ == "__main__":
    main()
