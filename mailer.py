import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText


def send_gmail(subject: str, html_body: str) -> None:
    gmail_user = os.getenv("GMAIL_USER", "").strip()
    gmail_password = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    recipient = os.getenv("GMAIL_TO", gmail_user).strip()

    if not gmail_user or not gmail_password:
        raise RuntimeError("缺少 GMAIL_USER 或 GMAIL_APP_PASSWORD 環境變數")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = gmail_user
    msg["To"] = recipient
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
        server.login(gmail_user, gmail_password)
        server.sendmail(gmail_user, [recipient], msg.as_string())


def tv_url(code: str, market: str) -> str:
    prefix = "TWSE" if market == "TWSE" else "TPEX"
    return f"https://tw.tradingview.com/chart/?symbol={prefix}:{code}"


def goodinfo_url(code: str) -> str:
    return f"https://goodinfo.tw/tw/StockDetail.asp?STOCK_ID={code}"
