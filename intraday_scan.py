import json
import os
import time
from datetime import datetime, timezone, timedelta
import requests
import yfinance as yf

from fundamentals import get_stock_fundamentals, fmt_pct
from mailer import send_gmail, tv_url, goodinfo_url

TW_TZ = timezone(timedelta(hours=8))
WATCHLIST_PATH = "data/watchlist.json"


def calc_intraday_vol_weight(now_tw: datetime) -> float:
    """
    計算台股盤中累計成交量佔全日權重：
    09:00 開盤 ~ 13:30 收盤 (270 分鐘)，考量最後 30 分鐘與尾盤撮合約佔全日 15%~18% 量能，
    於 13:00 (經過 240 分鐘) 權重約為 0.82。
    """
    market_open = now_tw.replace(hour=9, minute=0, second=0, microsecond=0)
    elapsed_min = (now_tw - market_open).total_seconds() / 60.0
    if elapsed_min >= 270:
        return 1.0
    elapsed_min = max(30.0, elapsed_min)
    return min(0.95, (elapsed_min / 270.0) * 0.92)


def fetch_mis_quotes(stocks: list[dict]) -> dict[str, dict]:
    """優先從證交所官方 MIS API 抓取即時零延遲報價與累計成交量(張)"""
    quotes = {}
    session = requests.Session()
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://mis.twse.com.tw/stock/fibest.jsp",
    }
    try:
        session.get("https://mis.twse.com.tw/stock/index.jsp", headers=headers, timeout=10)
    except Exception:
        return quotes

    batch_size = 30
    for i in range(0, len(stocks), batch_size):
        batch = stocks[i : i + batch_size]
        ex_ch = "|".join(
            f"{'tse' if s['market'] == 'TWSE' else 'otc'}_{s['code']}.tw" for s in batch
        )
        url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={ex_ch}&json=1&delay=0"
        try:
            resp = session.get(url, headers=headers, timeout=15)
            data = resp.json()
            for item in data.get("msgArray", []):
                code = item.get("c", "").strip()
                z_val = item.get("z", "-")
                v_val = item.get("v", "0")
                if z_val == "-" or not z_val:
                    bids = item.get("b", "").split("_")
                    z_val = bids[0] if bids and bids[0] not in ("", "-") else item.get("y", "0")
                price = float(z_val)
                vol_lots = float(v_val) if v_val not in ("", "-") else 0.0
                if price > 0:
                    quotes[code] = {"price": price, "vol_lots": vol_lots, "source": "MIS"}
        except Exception as e:
            print(f"MIS batch {i} error: {e}")
        time.sleep(1.0)
    return quotes


def fetch_yf_fallback(missing_stocks: list[dict]) -> dict[str, dict]:
    """若 MIS 漏抓或遭雲端 IP 擋下，自動以 yfinance 補抓當日最新價量"""
    quotes = {}
    if not missing_stocks:
        return quotes
    tickers = [s["yf"] for s in missing_stocks]
    yf_to_code = {s["yf"]: s["code"] for s in missing_stocks}
    try:
        df = yf.download(
            tickers,
            period="1d",
            interval="5m",
            group_by="ticker",
            progress=False,
            threads=True,
        )
        for t in tickers:
            try:
                sub = df[t] if len(tickers) > 1 else df
                sub = sub[["Close", "Volume"]].dropna()
                if sub.empty:
                    continue
                price = float(sub["Close"].iloc[-1])
                vol_lots = float(sub["Volume"].sum()) / 1000.0
                if price > 0:
                    quotes[yf_to_code[t]] = {"price": price, "vol_lots": vol_lots, "source": "YF"}
            except Exception:
                continue
    except Exception as e:
        print(f"YF fallback error: {e}")
    return quotes


def build_section_html(title: str, items: list[dict]) -> str:
    if not items:
        return f"<h4>{title} (0 檔)</h4><p style='font-size:13px; color:#666;'>無符合標的</p>"
    rows = []
    for s in items:
        f = s["fund"]
        rows.append(
            f"<tr>"
            f"<td><b>{s['code']}</b><br>{s['name']}</td>"
            f"<td>{s['price']:.2f}<br><span style='color:#d93025;'>+{s['breakout_pct']:.2f}%</span></td>"
            f"<td>{s['est_vol_ratio']:.2f}x<br><span style='font-size:11px;color:#666;'>({s['vol_lots']:.0f}張)</span></td>"
            f"<td>{fmt_pct(f['latest_rev_yoy'])}</td>"
            f"<td>短 {fmt_pct(f['short_rev_yoy'])}<br>長 {fmt_pct(f['long_rev_yoy'])}</td>"
            f"<td>{fmt_pct(f['gm_yoy'])}</td>"
            f"<td>{f['cycle_light']}</td>"
            f"<td>OCF: {f['ocf_warn']}<br>FCF: {f['fcf_warn']}</td>"
            f"<td><a href='{tv_url(s['code'], s['market'])}'>TV大圖</a><br>"
            f"<a href='{goodinfo_url(s['code'])}'>Goodinfo</a></td>"
            f"</tr>"
        )
    return f"""
    <h4>{title} ({len(items)} 檔)</h4>
    <table border="1" cellpadding="6" cellspacing="0" style="border-collapse: collapse; font-size: 12.5px; width: 100%;">
      <thead style="background: #f2f4f7;">
        <tr>
          <th>標的</th><th>現價／破前高</th><th>預估量比</th>
          <th>月營收YoY</th><th>短／長營收動能</th><th>毛利率YoY</th>
          <th>景氣燈號</th><th>現金流警示</th><th>連結</th>
        </tr>
      </thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
    """


def main():
    now_tw = datetime.now(TW_TZ)
    date_str = now_tw.strftime("%Y-%m-%d")
    time_str = now_tw.strftime("%H:%M")

    if not os.path.exists(WATCHLIST_PATH):
        raise FileNotFoundError("找不到 data/watchlist.json，請先執行盤後初篩。")

    with open(WATCHLIST_PATH, "r", encoding="utf-8") as f:
        wl = json.load(f)

    stocks = wl.get("stocks", [])
    if not stocks:
        send_gmail(f"[台股 13:00 突破通知] {date_str} 觀察名單為空", "<p>前一日無盤後候選標的。</p>")
        return

    vol_weight = calc_intraday_vol_weight(now_tw)
    print(f"Scanning {len(stocks)} watchlist stocks at {time_str} (vol_weight={vol_weight:.2f})...")

    quotes = fetch_mis_quotes(stocks)
    missing = [s for s in stocks if s["code"] not in quotes]
    if missing:
        print(f"MIS missing {len(missing)} stocks, running yfinance fallback...")
        quotes.update(fetch_yf_fallback(missing))

    tier1_breakout = []
    tier2_watch = []

    for s in stocks:
        q = quotes.get(s["code"])
        if not q:
            continue
        price = q["price"]
        vol_lots = q["vol_lots"]
        max_30d = s["max_30d_close"]
        vol_50ma = s["vol_50ma_lots"]
        if max_30d <= 0 or vol_50ma <= 0:
            continue

        breakout_pct = (price / max_30d - 1.0) * 100.0
        est_full_vol = vol_lots / vol_weight
        est_vol_ratio = est_full_vol / vol_50ma

        if 0.0 < breakout_pct <= 10.0:
            item = {
                **s,
                "price": price,
                "vol_lots": vol_lots,
                "breakout_pct": breakout_pct,
                "est_vol_ratio": est_vol_ratio,
                "source": q["source"],
            }
            if est_vol_ratio >= 1.25:
                tier1_breakout.append(item)
            elif est_vol_ratio >= 1.00:
                tier2_watch.append(item)

    tier1_breakout.sort(key=lambda x: x["est_vol_ratio"], reverse=True)
    tier2_watch.sort(key=lambda x: x["est_vol_ratio"], reverse=True)

    for item in tier1_breakout + tier2_watch:
        print(f"Fetching fundamentals for {item['code']} {item['name']}...")
        item["fund"] = get_stock_fundamentals(item["code"])

    html = f"""
    <html><body style="font-family: -apple-system, BlinkMacSystemFont, sans-serif; color: #222;">
      <h3>⚡ 台股盤中 VCP 突破快報 ({date_str} {time_str})</h3>
      <p style="font-size: 13px; color: #555;">
        來源觀察名單：{wl.get('date')}（共 {len(stocks)} 檔）｜量能權重換算係數：{vol_weight:.2f}<br>
        觸發門檻：突破近 30 日最高收盤價 0%～10%
      </p>
      {build_section_html("🔥 已達標突破區（預估全日量 ≥ 1.25 倍 50MA）", tier1_breakout)}
      <br>
      {build_section_html("👀 尾盤留意區（預估全日量 1.00～1.24 倍 50MA）", tier2_watch)}
    </body></html>
    """

    subject = f"[台股 13:00 快報] {date_str} 🔥達標 {len(tier1_breakout)} 檔 / 👀留意 {len(tier2_watch)} 檔"
    send_gmail(subject, html)
    print("Intraday email sent successfully.")


if __name__ == "__main__":
    main()
