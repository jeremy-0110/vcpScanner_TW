import json
import os
import time
from datetime import datetime, timezone, timedelta
import pandas as pd
import requests
import yfinance as yf

from mailer import send_gmail, tv_url, goodinfo_url

TW_TZ = timezone(timedelta(hours=8))
WATCHLIST_PATH = "data/watchlist.json"


def fetch_tw_stock_list() -> list[dict]:
    """從證交所與櫃買中心 OpenAPI 取得全體上市櫃普通股 (4位數代號，排除00開頭ETF)"""
    stocks = []
    headers = {"User-Agent": "Mozilla/5.0"}

    r_twse = requests.get(
        "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
        headers=headers,
        timeout=30,
    )
    r_twse.raise_for_status()
    for row in r_twse.json():
        code = str(row.get("Code", "")).strip()
        name = str(row.get("Name", "")).strip()
        if len(code) == 4 and code.isdigit() and not code.startswith("00"):
            stocks.append({"code": code, "name": name, "market": "TWSE", "yf": f"{code}.TW"})

    r_tpex = requests.get(
        "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes",
        headers=headers,
        timeout=30,
    )
    r_tpex.raise_for_status()
    for row in r_tpex.json():
        code = str(row.get("SecuritiesCompanyCode", "")).strip()
        name = str(row.get("CompanyName", "")).strip()
        if len(code) == 4 and code.isdigit() and not code.startswith("00"):
            stocks.append({"code": code, "name": name, "market": "TPEX", "yf": f"{code}.TWO"})

    return stocks


def screen_post_market(stocks: list[dict]) -> list[dict]:
    """
    盤後初篩條件（符合就全收，不設上限）：
    1. 收盤價 > 60MA > 120MA > 150MA > 200MA
    2. 200MA 上彎 (今日 200MA > 20 個交易日前 200MA)
    3. 50日均量 >= 300 張 (300,000 股)
    同時記錄近 30 日最高收盤價與 50 日均量(張)，供隔日 13:00 盤中比對。
    """
    passed = []
    chunk_size = 100
    meta_map = {s["yf"]: s for s in stocks}
    all_tickers = [s["yf"] for s in stocks]

    for i in range(0, len(all_tickers), chunk_size):
        chunk = all_tickers[i : i + chunk_size]
        try:
            df = yf.download(
                chunk,
                period="15mo",
                interval="1d",
                group_by="ticker",
                auto_adjust=False,
                progress=False,
                threads=True,
            )
        except Exception as e:
            print(f"Batch {i} download error: {e}")
            continue

        for ticker in chunk:
            try:
                sub = df[ticker] if len(chunk) > 1 else df
                sub = sub[["Close", "Volume"]].dropna()
                if len(sub) < 225:
                    continue

                close = sub["Close"].astype(float)
                vol = sub["Volume"].astype(float)

                ma60 = close.rolling(60).mean()
                ma120 = close.rolling(120).mean()
                ma150 = close.rolling(150).mean()
                ma200 = close.rolling(200).mean()
                vol_ma50 = vol.rolling(50).mean()

                c_now = float(close.iloc[-1])
                m60 = float(ma60.iloc[-1])
                m120 = float(ma120.iloc[-1])
                m150 = float(ma150.iloc[-1])
                m200_now = float(ma200.iloc[-1])
                m200_20d_ago = float(ma200.iloc[-21])
                v50_shares = float(vol_ma50.iloc[-1])

                if not (c_now > m60 > m120 > m150 > m200_now):
                    continue
                if not (m200_now > m200_20d_ago):
                    continue
                if v50_shares < 300_000:
                    continue

                max_30d_close = float(close.iloc[-30:].max())
                info = meta_map[ticker]
                passed.append(
                    {
                        "code": info["code"],
                        "name": info["name"],
                        "market": info["market"],
                        "yf": ticker,
                        "last_close": round(c_now, 2),
                        "max_30d_close": round(max_30d_close, 2),
                        "vol_50ma_lots": round(v50_shares / 1000.0, 1),
                        "dist_to_30d_high_pct": round((c_now / max_30d_close - 1) * 100, 2),
                    }
                )
            except Exception:
                continue
        time.sleep(0.5)

    passed.sort(key=lambda x: x["dist_to_30d_high_pct"], reverse=True)
    return passed


def build_post_market_html(date_str: str, items: list[dict]) -> str:
    rows = []
    for s in items:
        rows.append(
            f"<tr>"
            f"<td><b>{s['code']}</b></td>"
            f"<td>{s['name']}</td>"
            f"<td>{s['market']}</td>"
            f"<td>{s['last_close']:.2f}</td>"
            f"<td>{s['max_30d_close']:.2f} ({s['dist_to_30d_high_pct']:+.1f}%)</td>"
            f"<td>{s['vol_50ma_lots']:.0f} 張</td>"
            f"<td><a href='{tv_url(s['code'], s['market'])}'>TradingView</a> | "
            f"<a href='{goodinfo_url(s['code'])}'>Goodinfo</a></td>"
            f"</tr>"
        )
    table_rows = "".join(rows) if rows else "<tr><td colspan='7'>今日無符合初篩條件之標的</td></tr>"
    return f"""
    <html><body style="font-family: -apple-system, BlinkMacSystemFont, sans-serif; color: #222;">
      <h3>📋 台股盤後 VCP 觀察名單 ({date_str}) — 共 {len(items)} 檔</h3>
      <p style="font-size: 13px; color: #555;">
        條件：價 &gt; 60MA &gt; 120MA &gt; 150MA &gt; 200MA ｜ 200MA 上彎 ｜ 50日均量 ≥ 300 張<br>
        隔日 13:00 將自動針對此名單檢查即時突破與預估全日量。
      </p>
      <table border="1" cellpadding="6" cellspacing="0" style="border-collapse: collapse; font-size: 13px; width: 100%;">
        <thead style="background: #f2f4f7;">
          <tr>
            <th>代號</th><th>名稱</th><th>市場</th><th>收盤價</th>
            <th>30日高收(距高%)</th><th>50日均量</th><th>圖表／財報</th>
          </tr>
        </thead>
        <tbody>{table_rows}</tbody>
      </table>
    </body></html>
    """


def main():
    now_tw = datetime.now(TW_TZ)
    date_str = now_tw.strftime("%Y-%m-%d")

    print("Fetching TWSE/TPEX stock list...")
    stocks = fetch_tw_stock_list()
    print(f"Total stocks to scan: {len(stocks)}")

    passed = screen_post_market(stocks)
    print(f"Passed post-market screen: {len(passed)}")

    os.makedirs(os.path.dirname(WATCHLIST_PATH), exist_ok=True)
    payload = {
        "updated_at": now_tw.isoformat(),
        "date": date_str,
        "count": len(passed),
        "stocks": passed,
    }
    with open(WATCHLIST_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    html = build_post_market_html(date_str, passed)
    send_gmail(f"[台股盤後觀察] {date_str} 共 {len(passed)} 檔多頭候選", html)
    print("Post-market email sent successfully.")


if __name__ == "__main__":
    main()
