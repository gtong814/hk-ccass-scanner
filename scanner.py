import numpy as np
import pandas as pd
import yfinance as yf

# 大型外資託管行與結算所關鍵字（轉倉視為雜訊並剔除，不當高危雷）
CUSTODIAN_KEYWORDS = [
    "HSBC", "香港上海滙豐", "CITIBANK", "花旗", "JPMORGAN", "摩根大通",
    "STANDARD CHARTERED", "渣打", "BNP", "法巴", "UBS", "瑞銀",
    "GOLDMAN", "高盛", "MORGAN STANLEY", "摩根士丹利",
    "CHINA SECURITIES", "中國證券登記", "BANK OF CHINA", "中國銀行"
]

def is_custodian(broker_name: str) -> bool:
    name_upper = str(broker_name).upper()
    return any(k in name_upper for k in CUSTODIAN_KEYWORDS)

def calc_tech_and_rs(stock_df: pd.DataFrame, bench_df: pd.DataFrame) -> dict:
    """
    計算個股相對 2800.HK 的強度、Stage 2 趨勢、VCP 蓄勢及 T+2 對齊成交量。
    stock_df, bench_df 均為 yfinance 下載的日線 DataFrame (需至少 250 個交易日)。
    """
    # 對齊個股與 2800.HK 的交易日
    df = pd.DataFrame({
        "close": stock_df["Close"],
        "high": stock_df["High"],
        "low": stock_df["Low"],
        "vol": stock_df["Volume"],
        "bench": bench_df["Close"]
    }).dropna()

    if len(df) < 200:
        return {"valid": False}

    # 1. T+2 交收對齊的 5 日累計成交量 (倒數第 7 至第 3 個交易日)
    vol_5d_t2 = float(df["vol"].iloc[-7:-2].sum())
    avg_turnover_20d = float((df["close"] * df["vol"]).tail(20).mean())

    # 2. 相對強度 RS vs 2800.HK (Mansfield RS 使用 100 日均線作基準，對港股更靈敏)
    df["rs_ratio"] = df["close"] / df["bench"]
    df["rs_ma100"] = df["rs_ratio"].rolling(100).mean()
    df["mrs"] = ((df["rs_ratio"] / df["rs_ma100"]) - 1) * 100

    mrs_now = float(df["mrs"].iloc[-1])
    mrs_10d_ago = float(df["mrs"].iloc[-11])
    mrs_rising = mrs_now > mrs_10d_ago

    # 63日(約一季)超額回報
    ret_63_stock = (df["close"].iloc[-1] / df["close"].iloc[-64] - 1) * 100
    ret_63_bench = (df["bench"].iloc[-1] / df["bench"].iloc[-64] - 1) * 100
    excess_ret_63d = float(ret_63_stock - ret_63_bench)

    # 3. Stage 2 均線趨勢與 52 週高位距離
    ma50 = df["close"].rolling(50).mean()
    ma150 = df["close"].rolling(150).mean()
    ma200 = df["close"].rolling(200).mean()

    close_now = float(df["close"].iloc[-1])
    is_stage2 = bool(
        close_now > ma50.iloc[-1] and
        ma50.iloc[-1] > ma200.iloc[-1] and
        ma200.iloc[-1] > ma200.iloc[-20]  # 200天線向上
    )

    high_52w = float(df["high"].tail(250).max())
    dist_52w_high = (close_now / high_52w - 1) * 100  # 負數，例如 -8.5 代表距高位 8.5%

    # 4. VCP 波幅收縮 + 縮量蓄勢
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - df["close"].shift(1)).abs(),
        (df["low"] - df["close"].shift(1)).abs()
    ], axis=1).max(axis=1)
    atr10 = float(tr.tail(10).mean())
    atr30 = float(tr.tail(30).mean())
    vol5_avg = float(df["vol"].tail(5).mean())
    vol20_avg = float(df["vol"].tail(20).mean())

    is_vcp = bool(atr10 < atr30 * 0.90)
    is_vol_dry = bool(vol5_avg < vol20_avg * 0.85)
    near_high = bool(dist_52w_high >= -20.0)

    return {
        "valid": True,
        "close": round(close_now, 2),
        "vol_5d_t2": vol_5d_t2,
        "avg_turnover_20d": avg_turnover_20d,
        "mrs": round(mrs_now, 2),
        "mrs_rising": mrs_rising,
        "excess_ret_63d": round(excess_ret_63d, 2),
        "is_stage2": is_stage2,
        "dist_52w_high": round(dist_52w_high, 1),
        "is_vcp": is_vcp,
        "is_vol_dry": is_vol_dry,
        "near_high": near_high
    }

def evaluate_stock(
    broker_df: pd.DataFrame,
    total_shares: float,
    cr10_chg_5d: float,
    retail_net_5d: float,
    tech: dict
) -> dict:
    """
    綜合計算：射倉分級排雷 + 淨化主力淨買 + 100分制總分 + 異動標籤
    broker_df 需包含欄位: ['broker_name', 'net_change_5d', 'is_main_force']
    """
    vol_5d = tech["vol_5d_t2"]
    flags = []
    clean_df = broker_df.copy()
    is_high_risk = False
    strip_indices = []

    # --- A. 射倉排雷與託管雜訊剔除 ---
    if vol_5d > 0 and total_shares > 0:
        abnormal = clean_df[
            (clean_df["net_change_5d"].abs() > vol_5d * 1.0) &
            (clean_df["net_change_5d"].abs() / total_shares >= 0.003)
        ]
        for idx, row in abnormal.iterrows():
            chg = row["net_change_5d"]
            pct_shares = abs(chg) / total_shares
            custodian = is_custodian(row["broker_name"])

            counterparts = clean_df[
                (clean_df.index != idx) &
                (clean_df["net_change_5d"] * chg < 0) &
                ((clean_df["net_change_5d"] + chg).abs() <= abs(chg) * 0.05)
            ]
            has_pair = not counterparts.empty

            if not custodian and (abs(chg) > vol_5d * 1.2 or pct_shares >= 0.005):
                is_high_risk = True
                flags.append("🔴高危射倉" if not has_pair else "🔴一對一射倉")
                strip_indices.append(idx)
            else:
                flags.append("🔄託管調倉")
                strip_indices.append(idx)
                if has_pair:
                    strip_indices.extend(counterparts.index.tolist())

    clean_df = clean_df.drop(index=list(set(strip_indices)))

    # 用淨化後的數據計算真實主力淨買比例 (%)
    main_net = clean_df[clean_df["is_main_force"]]["net_change_5d"].sum()
    main_buy_ratio = (main_net / vol_5d * 100) if vol_5d > 0 else 0.0

    # --- B. 100 分制評分 ---
    # 1. 籌碼分 (25分)
    score_chip = 0
    if cr10_chg_5d > 0:
        score_chip += min(15, round(cr10_chg_5d * 25))  # CR10 升 0.6% 即拿滿 15 分
    if retail_net_5d < 0:
        score_chip += 10
        flags.append("散戶減持")

    # 2. 主力分 (25分)
    score_main = 0
    if main_buy_ratio > 0:
        score_main = min(25, round(main_buy_ratio * 2.5))  # 淨買佔成交 10% 即拿滿 25 分
        if main_buy_ratio >= 8:
            flags.append(f"主力吸籌{main_buy_ratio:.0f}%")
    if is_high_risk:
        score_main = max(0, score_main - 20)

    # 3. 相對強度 RS 分 (25分)
    score_rs = 0
    if tech["mrs"] > 0:
        score_rs += 10
        flags.append("🚀RS跑贏2800")
    if tech["mrs_rising"]:
        score_rs += 5
    if tech["excess_ret_63d"] > 5:
        score_rs += 10
    elif tech["excess_ret_63d"] > 0:
        score_rs += 5

    # 4. 趨勢與蓄勢分 (25分)
    score_tech = 0
    if tech["is_stage2"]:
        score_tech += 10
        flags.append("📈多頭排列")
    if tech["near_high"]:
        score_tech += 5
    if tech["is_vcp"]:
        score_tech += 5
        flags.append("VCP波動收縮")
    if tech["is_vol_dry"]:
        score_tech += 5
        flags.append("🔇縮量蓄勢")

    total_score = score_chip + score_main + score_rs + score_tech
    grade = "S" if total_score >= 80 else "A" if total_score >= 65 else "B" if total_score >= 50 else "C"

    # 共振判斷：跑贏 2800 + 多頭蓄勢 + 籌碼配合 + 非高危射倉
    is_resonance = bool(
        total_score >= 65 and
        tech["mrs"] > 0 and
        tech["is_stage2"] and
        (tech["is_vcp"] or tech["near_high"]) and
        not is_high_risk
    )

    return {
        "total_score": total_score,
        "grade": grade,
        "breakdown": f"{score_chip} / {score_main} / {score_rs + score_tech}",
        "main_buy_ratio": round(main_buy_ratio, 2),
        "mrs": tech["mrs"],
        "excess_ret_63d": tech["excess_ret_63d"],
        "dist_52w_high": tech["dist_52w_high"],
        "is_stage2": tech["is_stage2"],
        "is_high_risk": is_high_risk,
        "is_resonance": is_resonance,
        "flags": list(dict.fromkeys(flags))
    }
