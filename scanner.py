import os
import json
from datetime import datetime, timezone, timedelta

def calculate_ccass_breakout_score(metrics: dict) -> dict:
    """
    計算港股 CCASS + 動量突破綜合評分 (滿分 100)
    注：以下門檻數值為經驗參考標準，可按整體港股市況成交活躍度微調
    """
    # 0. 一票否決紅線：非交易性轉倉 (單日席位增幅 > 對應T-2交易日總成交量) 或 成交額過低 (< 1000萬港元)
    transfer_ratio = metrics.get("transfer_ratio_t2", 0)
    avg_turnover = metrics.get("avg_turnover_20d", 0)
    is_non_market = transfer_ratio > 1.0

    if is_non_market or avg_turnover < 1e7:
        return {
            "total": 0,
            "grade": "FILTERED",
            "ccass": 0,
            "smart_money": 0,
            "technical": 0,
            "is_resonance_breakout": False,
            "is_non_market_transfer": is_non_market,
            "tags": ["疑似非交易轉倉"] if is_non_market else ["流動性不足"]
        }

    score_ccass = 0
    score_smart_money = 0
    score_technical = 0
    tags = []

    # 1. 籌碼集中度變化 (滿分 40 分)
    delta_cr5 = metrics.get("delta_cr5_5d", 0)  # 近5日頭5大券商集中度變化 (%)
    if delta_cr5 >= 2.0:
        score_ccass += 25
        tags.append(f"CR5急升+{delta_cr5:.1f}%")
    elif delta_cr5 >= 1.0:
        score_ccass += 15
        tags.append(f"CR5增+{delta_cr5:.1f}%")
    elif delta_cr5 >= 0.3:
        score_ccass += 8

    part_change_pct = metrics.get("participants_change_10d_pct", 0)  # 近10日參與者數量變化 (%)
    if part_change_pct <= -3.0:
        score_ccass += 15
        tags.append("貨源明顯歸邊")
    elif part_change_pct < 0:
        score_ccass += 5

    # 2. 北水與散戶席位流向 (滿分 30 分)
    sb_streak = metrics.get("southbound_net_buy_days", 0)  # 北水連續淨買入天數
    sb_vol_ratio = metrics.get("southbound_turnover_ratio", 0)  # 北水淨買入佔成交額比例 (%)
    if sb_streak >= 3 and sb_vol_ratio >= 10.0:
        score_smart_money += 20
        tags.append(f"北水連買{sb_streak}日")
    elif sb_vol_ratio >= 15.0:
        score_smart_money += 12
        tags.append("北水單日掃貨")

    retail_delta = metrics.get("retail_brokers_delta_5d", 0)  # 散戶券商近5日持倉變化 (%)
    if retail_delta <= -0.5:
        score_smart_money += 10
        tags.append("散戶減持離場")

    # 3. 技術形態與突破條件 (滿分 30 分)
    atr_ratio = metrics.get("atr10_to_atr60_ratio", 1.0)  # 波動率收縮比率
    if atr_ratio <= 0.75:
        score_technical += 10
        tags.append("VCP波動收縮")

    is_breakout = metrics.get("close_gt_high20", False)  # 收市突破20日新高
    vol_surge = metrics.get("vol_to_ma20_ratio", 0)  # 成交量倍數
    close_pos = metrics.get("close_range_position", 0)  # 收市價在當日高低位的位置 (0~1)
    if is_breakout and vol_surge >= 1.8 and close_pos >= 0.6:
        score_technical += 20
        tags.append(f"放量{vol_surge:.1f}倍突破")
    elif is_breakout and vol_surge >= 1.3:
        score_technical += 10
        tags.append("初現突破")

    total = score_ccass + score_smart_money + score_technical
    grade = "S" if total >= 80 else ("A" if total >= 65 else "B")
    
    # 共振條件：籌碼高度集中 (>=25分) 且 當日啟動技術突破 (>=20分)
    is_resonance = (score_ccass >= 25) and (score_technical >= 20)

    return {
        "total": total,
        "grade": grade,
        "ccass": score_ccass,
        "smart_money": score_smart_money,
        "technical": score_technical,
        "is_resonance_breakout": is_resonance,
        "is_non_market_transfer": False,
        "tags": tags
    }


def export_scores_to_github_pages(stock_metrics_list: list, ccass_date: str, trade_date: str, output_path: str = "docs/data/ccass_scores.json"):
    """
    將所有股票評分排序後，輸出為 GitHub Pages 前端專用 JSON 檔案
    """
    hkt = timezone(timedelta(hours=8))
    now_str = datetime.now(hkt).strftime("%Y-%m-%d %H:%M:%S")
    
    scored_stocks = []
    s_grade_count = 0

    for item in stock_metrics_list:
        res = calculate_ccass_breakout_score(item)
        if res["grade"] == "FILTERED" and not res["is_non_market_transfer"]:
            continue  # 過濾掉成交額不足的冷門股，保留轉倉警示股供前端篩選器查閱
            
        if res["grade"] == "S":
            s_grade_count += 1

        scored_stocks.append({
            "code": item.get("code", ""),
            "name": item.get("name", ""),
            "price": round(float(item.get("price", 0)), 2),
            "pct_change": round(float(item.get("pct_change", 0)), 2),
            "turnover_hkd": int(item.get("avg_turnover_20d", 0)),
            "score": {
                "total": res["total"],
                "grade": res["grade"],
                "ccass": res["ccass"],
                "smart_money": res["smart_money"],
                "technical": res["technical"]
            },
            "signals": {
                "is_resonance_breakout": res["is_resonance_breakout"],
                "is_non_market_transfer": res["is_non_market_transfer"],
                "tags": res["tags"]
            },
            "ccass_detail": {
                "top5_cr": round(float(item.get("top5_cr", 0)), 2),
                "delta_cr5_5d": round(float(item.get("delta_cr5_5d", 0)), 2),
                "participants_delta_10d": int(item.get("participants_delta_10d", 0)),
                "southbound_net_buy_days": int(item.get("southbound_net_buy_days", 0)),
                "retail_delta_5d": round(float(item.get("retail_brokers_delta_5d", 0)), 2)
            },
            "tech_detail": {
                "atr_contraction_ratio": round(float(item.get("atr10_to_atr60_ratio", 1.0)), 2),
                "vol_surge_ratio": round(float(item.get("vol_to_ma20_ratio", 0)), 2),
                "close_gt_high20": bool(item.get("close_gt_high20", False))
            }
        })

    # 依總分由高至低排序
    scored_stocks.sort(key=lambda x: x["score"]["total"], reverse=True)

    payload = {
        "metadata": {
            "updated_at_hkt": now_str,
            "ccass_settlement_date": ccass_date,
            "corresponding_trade_date": trade_date,
            "total_scanned": len(stock_metrics_list),
            "s_grade_count": s_grade_count
        },
        "stocks": scored_stocks
    }

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"[完成] 已輸出 {len(scored_stocks)} 隻股票評分至 {output_path}")
