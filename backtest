import pandas as pd
import numpy as np
from pathlib import Path

# 直接復用 scanner.py 中的名單、抓股價與評分函數
from scanner import (
    WATCHLIST,
    BROKER_MAP,
    LOOKBACK_WINDOW,
    HISTORY_FILE,
    fetch_price_history,
    calculate_breakout_score,
)

# ==========================================
# 回測參數設定
# ==========================================
HOLDING_PERIODS = [5, 10, 20]  # 統計買入後持有 5日、10日、20日 的表現
MIN_TOTAL_SCORE = 55           # 最低買入總分門檻（可調整，例如 55 或 65）
REQUIRE_RESONANCE = False      # 設為 True 僅回測「籌碼+突破共振」；設為 False 回測所有達標股


def run_stock_backtest(stock_code: str, meta: dict, price_df: pd.DataFrame, ccass_df: pd.DataFrame) -> list[dict]:
    """
    對單一股票進行滾動歷史回測（嚴格避免未來函數，僅使用當日及之前已公佈數據）
    """
    if price_df.empty or ccass_df.empty or len(price_df) < 30:
        return []

    ccass_df = ccass_df.copy()
    ccass_df["shares"] = pd.to_numeric(ccass_df["shares"], errors="coerce").fillna(0).astype("int64")

    trading_dates = price_df["trade_date"].sort_values().unique()
    # T+2 交收映射：ccass_date 對應兩個交易日前的 trade_date
    date_map = {trading_dates[i]: trading_dates[i - 2] for i in range(2, len(trading_dates))}

    # 計算每日 CR10 與參與者數量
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

    # 計算各券商每日淨變動
    df = ccass_df.sort_values(["broker_id", "ccass_date"]).copy()
    df["net_change"] = df.groupby("broker_id")["shares"].diff()
    df = df.dropna(subset=["net_change"])
    df["trade_date"] = df["ccass_date"].map(date_map)
    df = df.dropna(subset=["trade_date"])

    merged = df.merge(price_df[["trade_date", "close", "volume"]], on="trade_date", how="inner")
    if merged.empty:
        return []

    merged["group"] = merged["broker_id"].map(BROKER_MAP).fillna("OTHER")
    # 簡單射倉雜訊過濾
    merged["is_noise"] = merged["net_change"].abs() > (merged["volume"] * 0.85)
    clean = merged[~merged["is_noise"]].copy()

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
    daily["smart_ratio"] = (daily["inst_cum"] + daily["north_cum"]) / daily["vol_cum"]

    # 逐日模擬歷史時間點（注意：CCASS 數據在 T+2 日收市後才公佈，因此信號最早在 T+2 收市產生，於 T+3 開市/收市買入）
    trades = []
    price_indexed = price_df.set_index("trade_date")

    for i in range(LOOKBACK_WINDOW, len(daily)):
        row = daily.iloc[i]
        t_date = row["trade_date"]

        # 找到 t_date 在完整股價表中的位置，往後推 2 個交易日才是實際看到 CCASS 報告的日期 (signal_date)
        if t_date not in price_indexed.index:
            continue
        p_idx = price_df.index[price_df["trade_date"] == t_date][0]
        signal_idx = p_idx + 2  # T+2 晚間看到數據
        entry_idx = p_idx + 3   # T+3 實際進場買入日

        if entry_idx >= len(price_df):
            continue

        signal_row = price_df.iloc[signal_idx]
        entry_price = float(price_df.iloc[entry_idx]["close"])
        entry_date = price_df.iloc[entry_idx]["trade_date"]

        # 取得截至 t_date 的 CR10 與參與者變化
        cr10_sub = cr10_df[cr10_df["trade_date"] <= t_date]
        if cr10_sub.empty:
            continue
        cr10_now = float(cr10_sub.iloc[-1]["cr10"])
        ref_i = max(0, len(cr10_sub) - 1 - LOOKBACK_WINDOW)
        cr10_chg = cr10_now - float(cr10_sub.iloc[ref_i]["cr10"])
        p_now = float(cr10_sub.iloc[-1]["participants"])
        p_ref = float(cr10_sub.iloc[ref_i]["participants"])
        part_chg_pct = ((p_now - p_ref) / p_ref * 100.0) if p_ref > 0 else 0.0

        score_info = calculate_breakout_score(
            cr10_chg=cr10_chg,
            part_chg_pct=part_chg_pct,
            smart_ratio=float(row["smart_ratio"] or 0),
            north_net=int(row["north_cum"]),
            retail_net=int(row["retail_cum"]),
            atr_ratio=float(signal_row["atr_ratio"]),
            close_price=float(signal_row["close"]),
            high20_prev=signal_row["high20_prev"],
            vol_ratio=float(signal_row["vol_ratio"]),
            close_pos=float(signal_row["close_pos"]),
        )

        # 檢查是否符合買入條件
        if score_info["total"] < MIN_TOTAL_SCORE:
            continue
        if REQUIRE_RESONANCE and not score_info["is_resonance"]:
            continue

        # 計算買入後各持有期回報率 (%)
        trade_record = {
            "stock_code": stock_code,
            "name": meta["name"],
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
                ret_pct = ((exit_price - entry_price) / entry_price) * 100.0
                trade_record[f"ret_{h}d"] = round(ret_pct, 2)
            else:
                trade_record[f"ret_{h}d"] = np.nan

        trades.append(trade_record)

    return trades


def main():
    if not HISTORY_FILE.exists():
        print(f"[錯誤] 找不到歷史數據檔案 {HISTORY_FILE}，請先執行一次 scanner.py。")
        return

    history_df = pd.read_csv(HISTORY_FILE, dtype={"stock_code": str, "broker_id": str})
    all_trades = []

    print(f"開始回測（門檻：總分 >= {MIN_TOTAL_SCORE}，僅限共振：{REQUIRE_RESONANCE}）...\n")

    for code, meta in WATCHLIST.items():
        price_df = fetch_price_history(code, days=180)
        stock_ccass = history_df[history_df["stock_code"] == code]
        trades = run_stock_backtest(code, meta, price_df, stock_ccass)
        all_trades.extend(trades)

    if not all_trades:
        print("在目前快取的歷史天數內，暫無觸發該條件的交易紀錄。隨著每日累積更多 CCASS 數據，回測樣本會自動增加。")
        return

    res_df = pd.DataFrame(all_trades)
    print(f"=== 歷史回測總結（共觸發 {len(res_df)} 次訊號）===")
    for h in HOLDING_PERIODS:
        col = f"ret_{h}d"
        valid = res_df[col].dropna()
        if valid.empty:
            continue
        win_rate = (valid > 0).mean() * 100.0
        avg_ret = valid.mean()
        max_gain = valid.max()
        max_loss = valid.min()
        print(f"持有 {h:2d} 個交易日 | 樣本數: {len(valid):2d} | 勝率: {win_rate:5.1f}% | 平均回報: {avg_ret:+6.2f}% | 最佳: {max_gain:+6.2f}% | 最差: {max_loss:+6.2f}%")

    print("\n=== 最近 10 筆觸發明細 ===")
    print(res_df.sort_values("entry_date", ascending=False).head(10).to_string(index=False))


if __name__ == "__main__":
    main()

