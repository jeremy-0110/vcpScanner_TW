import os
import time
from datetime import datetime, timedelta
import pandas as pd
import requests

FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"
FINMIND_TOKEN = os.getenv("FINMIND_TOKEN", "").strip()


def _finmind_get(dataset: str, stock_id: str, start_date: str) -> pd.DataFrame:
    params = {
        "dataset": dataset,
        "data_id": stock_id,
        "start_date": start_date,
    }
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    try:
        resp = requests.get(FINMIND_URL, params=params, timeout=15)
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("msg") == "success" and payload.get("data"):
            return pd.DataFrame(payload["data"])
    except Exception:
        pass
    return pd.DataFrame()


def _pick_metric(df: pd.DataFrame, candidates: list[str]) -> pd.Series:
    if df.empty or "type" not in df.columns:
        return pd.Series(dtype=float)
    sub = df[df["type"].isin(candidates)].copy()
    if sub.empty:
        return pd.Series(dtype=float)
    for c in candidates:
        matched = sub[sub["type"] == c]
        if not matched.empty:
            s = matched.groupby("date")["value"].sum().sort_index()
            return s.astype(float)
    return pd.Series(dtype=float)


def get_stock_fundamentals(stock_id: str) -> dict:
    """
    從 FinMind 取得單一股票精簡基本面數據：
    - latest_rev_yoy: 最新單月營收 YoY (%)
    - short_rev_yoy: 短期營收動能 - 近 3 個月營收總和 YoY (%)
    - long_rev_yoy: 長期營收動能 - 近 12 個月營收總和 YoY (%)
    - gm_yoy: 毛利率 YoY (百分點變化)
    - cycle_light: 景氣燈號 (復甦 / 擴張 / 衰退 / 谷底 / N/A)
    - ocf_warn: OCF 警示 (近四季 OCF < 0 或 獲利含金量 < 0.5)
    - fcf_warn: FCF 警示 (近四季 FCF < 0)
    """
    result = {
        "latest_rev_yoy": None,
        "short_rev_yoy": None,
        "long_rev_yoy": None,
        "gm_yoy": None,
        "cycle_light": "N/A",
        "ocf_warn": "N/A",
        "fcf_warn": "N/A",
    }

    start_2y = (datetime.now() - timedelta(days=800)).strftime("%Y-%m-%d")

    # 1. 月營收動能
    rev_df = _finmind_get("TaiwanStockMonthRevenue", stock_id, start_2y)
    if not rev_df.empty and "revenue" in rev_df.columns:
        rev_df = rev_df.sort_values(["revenue_year", "revenue_month"]).drop_duplicates(
            subset=["revenue_year", "revenue_month"], keep="last"
        )
        revs = rev_df["revenue"].astype(float).values
        if len(revs) >= 13 and revs[-13] > 0:
            result["latest_rev_yoy"] = round((revs[-1] / revs[-13] - 1) * 100, 1)
        if len(revs) >= 15 and revs[-15:-12].sum() > 0:
            cur_3m = revs[-3:].sum()
            prev_3m = revs[-15:-12].sum()
            result["short_rev_yoy"] = round((cur_3m / prev_3m - 1) * 100, 1)
        if len(revs) >= 24 and revs[-24:-12].sum() > 0:
            cur_12m = revs[-12:].sum()
            prev_12m = revs[-24:-12].sum()
            result["long_rev_yoy"] = round((cur_12m / prev_12m - 1) * 100, 1)

    # 2. 損益表：毛利率 YoY、當季稅後淨利
    fs_df = _finmind_get("TaiwanStockFinancialStatements", stock_id, start_2y)
    net_income_s = pd.Series(dtype=float)
    if not fs_df.empty:
        rev_q = _pick_metric(fs_df, ["Revenue"])
        gp_q = _pick_metric(fs_df, ["GrossProfit"])
        net_income_s = _pick_metric(
            fs_df,
            [
                "IncomeAfterTaxes",
                "IncomeAfterTax",
                "NetIncome",
                "EquityAttributableToOwnersOfParent",
            ],
        )
        common_dates = rev_q.index.intersection(gp_q.index)
        if len(common_dates) >= 5:
            gm_s = (gp_q.loc[common_dates] / rev_q.loc[common_dates].replace(0, pd.NA)) * 100
            gm_s = gm_s.dropna()
            if len(gm_s) >= 5:
                result["gm_yoy"] = round(float(gm_s.iloc[-1] - gm_s.iloc[-5]), 2)

    # 3. 資產負債表：存貨佔資產比例季增減 -> 景氣燈號
    bs_df = _finmind_get("TaiwanStockBalanceSheet", stock_id, start_2y)
    inv_trend = None
    if not bs_df.empty:
        inv_s = _pick_metric(bs_df, ["Inventories", "Inventory"])
        assets_s = _pick_metric(bs_df, ["TotalAssets"])
        common_bs = inv_s.index.intersection(assets_s.index)
        if len(common_bs) >= 2:
            ratio_s = (inv_s.loc[common_bs] / assets_s.loc[common_bs].replace(0, pd.NA)) * 100
            ratio_s = ratio_s.dropna()
            if len(ratio_s) >= 2:
                inv_trend = float(ratio_s.iloc[-1] - ratio_s.iloc[-2])

    short_rev = result["short_rev_yoy"]
    if short_rev is not None and inv_trend is not None:
        if short_rev > 0 and inv_trend <= 0:
            result["cycle_light"] = "🟢 復甦"
        elif short_rev > 0 and inv_trend > 0:
            result["cycle_light"] = "🟡 擴張"
        elif short_rev < 0 and inv_trend > 0:
            result["cycle_light"] = "🔴 衰退"
        else:
            result["cycle_light"] = "🔵 谷底"

    # 4. 現金流量表：OCF 警示 & FCF 警示
    cf_df = _finmind_get("TaiwanStockCashFlowsStatement", stock_id, start_2y)
    if not cf_df.empty:
        ocf_s = _pick_metric(
            cf_df,
            [
                "CashFlowsFromOperatingActivities",
                "NetCashInflowFromOperatingActivities",
            ],
        )
        capex_s = _pick_metric(
            cf_df,
            [
                "PropertyAndPlantAndEquipment",
                "AcquisitionOfPropertyPlantAndEquipment",
            ],
        )
        if len(ocf_s) >= 4:
            ocf_ttm = float(ocf_s.iloc[-4:].sum())
            latest_ocf = float(ocf_s.iloc[-1])
            latest_ni = float(net_income_s.iloc[-1]) if not net_income_s.empty else None

            cash_quality_bad = False
            if latest_ni is not None and latest_ni > 0:
                if (latest_ocf / latest_ni) < 0.5:
                    cash_quality_bad = True
            elif latest_ni is not None and latest_ni <= 0 and latest_ocf < 0:
                cash_quality_bad = True

            result["ocf_warn"] = "⚠️ 警示" if (ocf_ttm < 0 or cash_quality_bad) else "✅ 正常"

            if len(capex_s) >= 4:
                capex_ttm = float(capex_s.iloc[-4:].abs().sum())
                fcf_ttm = ocf_ttm - capex_ttm
                result["fcf_warn"] = "⚠️ 警示" if fcf_ttm < 0 else "✅ 正常"

    time.sleep(0.25 if FINMIND_TOKEN else 0.8)
    return result


def fmt_pct(val) -> str:
    if val is None:
        return "N/A"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.1f}%"
