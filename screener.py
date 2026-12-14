"""台股選股機器人：抓全市場成交值前 N 檔 -> 技術面評分 -> 推播前 PICK_N 檔。"""
import os
import sys
import smtplib
import datetime as dt
from email.mime.text import MIMEText

import numpy as np
import pandas as pd
import requests
import yfinance as yf

UNIVERSE_SIZE = int(os.getenv("UNIVERSE_SIZE", "200"))   # 取成交值前幾名當候選池
PICK_N = int(os.getenv("PICK_N", "10"))                  # 最後推播幾檔
MIN_PRICE = float(os.getenv("MIN_PRICE", "10"))          # 股價下限
MIN_AVG_VOL = float(os.getenv("MIN_AVG_VOL", "1000000")) # 20日均量下限（股）= 1000張


def get_universe() -> pd.DataFrame:
    """TWSE OpenAPI：當日全部上市個股，依成交值排序取前 N。"""
    r = requests.get(
        "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=30
    )
    r.raise_for_status()
    df = pd.DataFrame(r.json())
    df = df[df["Code"].str.fullmatch(r"[1-9]\d{3}")].copy()  # 4碼個股，排除 ETF(00xx)
    df["TradeValue"] = pd.to_numeric(
        df["TradeValue"].astype(str).str.replace(",", ""), errors="coerce"
    )
    df = df.dropna(subset=["TradeValue"]).sort_values("TradeValue", ascending=False)
    return df.head(UNIVERSE_SIZE)[["Code", "Name"]].reset_index(drop=True)


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def score(df: pd.DataFrame):
    """df 需含 Close, High, Volume。回傳 dict 或 None（不符合基本條件）。"""
    df = df.dropna(subset=["Close", "Volume"])
    if len(df) < 70:
        return None
    c, v = df["Close"], df["Volume"]
    ma20, ma60 = c.rolling(20).mean(), c.rolling(60).mean()
    last = c.iloc[-1]
    avg_vol20 = v.rolling(20).mean().iloc[-1]

    # 基本過濾：價格、流動性、站上季線
    if last < MIN_PRICE or avg_vol20 < MIN_AVG_VOL or last < ma60.iloc[-1]:
        return None

    s = 0.0
    # 趨勢 30
    s += 10 * (last > ma20.iloc[-1])
    s += 10 * (ma20.iloc[-1] > ma60.iloc[-1])
    s += 10 * (ma60.iloc[-1] > ma60.iloc[-6])
    # 動能 20：20日報酬 0~15%
    ret20 = last / c.iloc[-21] - 1
    s += 20 * min(max(ret20, 0) / 0.15, 1)
    # RSI 15：50~70 滿分，70~80 半分
    r = rsi(c).iloc[-1]
    s += 15 if 50 <= r <= 70 else (7.5 if 70 < r <= 80 else 0)
    # 量能 15：近5日均量 / 20日均量，1.0~1.5 線性
    vr = v.iloc[-5:].mean() / avg_vol20
    s += 15 * min(max(vr - 1, 0) / 0.5, 1)
    # 突破 20：離60日高點 3% 內
    h60 = df["High"].rolling(60).max().iloc[-1]
    near = last / h60
    s += 20 * min(max(near - 0.90, 0) / 0.07, 1)

    return dict(score=round(s, 1), close=round(float(last), 2),
                ret20=round(ret20 * 100, 1), rsi=round(float(r), 1),
                vol_ratio=round(float(vr), 2), near_high=round(near * 100, 1))


def run() -> pd.DataFrame:
    uni = get_universe()
    tickers = [f"{c}.TW" for c in uni["Code"]]
    data = yf.download(tickers, period="9mo", group_by="ticker",
                       auto_adjust=True, threads=True, progress=False)
    rows = []
    for code, name in zip(uni["Code"], uni["Name"]):
        try:
            hist = data[f"{code}.TW"].dropna(subset=["Close"])
            if hist.empty:  # 多執行緒下載偶發失敗（如 database is locked），逐檔重試
                hist = yf.Ticker(f"{code}.TW").history(period="9mo", auto_adjust=True)
            res = score(hist)
        except Exception as e:
            print(f"skip {code}: {e}")
            continue
        if res:
            rows.append(dict(code=code, name=name, **res))
    out = pd.DataFrame(rows).sort_values("score", ascending=False).head(PICK_N)
    return out.reset_index(drop=True)


def to_text(df: pd.DataFrame) -> str:
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    lines = [f"📈 台股選股 {today}（技術面評分，非投資建議）", ""]
    if df.empty:
        lines.append("今日無符合條件標的。")
    for i, r in df.iterrows():
        lines.append(
            f"{i+1}. {r.code} {r['name']}  分數{r.score}\n"
            f"   收{r.close} 月漲{r.ret20}% RSI{r.rsi} 量比{r.vol_ratio} 距高{r.near_high}%"
        )
    lines += ["", "評分：趨勢30+動能20+RSI15+量能15+突破20，需站上季線。"]
    return "\n".join(lines)


def llm_comment(text: str) -> str:
    key = os.getenv("GROQ_API_KEY")
    if not key:
        print("GROQ_API_KEY not set -> skip AI comment")
        return ""
    prompt = (
        "你是台股技術面分析助理。以下是今日技術面評分前幾名，請用繁體中文、"
        "條列式簡短點評：各檔看點、短線過熱風險（如月漲幅過大、RSI偏高）、"
        "整體盤勢特徵。不要給買賣建議，總長度300字內。\n\n" + text
    )
    model = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.3,
        "max_completion_tokens": 2000,
    }
    if model.startswith("openai/gpt-oss"):
        body["reasoning_effort"] = "low"
    try:
        r = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json=body,
            timeout=60,
        )
        if not r.ok:
            print("Groq error:", r.status_code, r.text[:300])
            return ""
        out = r.json()["choices"][0]["message"]["content"].strip()
        print("Groq OK, chars:", len(out))
        return out
    except Exception as e:
        print("Groq failed:", e)
        return ""


def write_summary(text: str):
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("```\n" + text + "\n```\n")


def push_line(text: str):
    token, uid = os.getenv("LINE_CHANNEL_TOKEN"), os.getenv("LINE_USER_ID")
    if not (token and uid):
        return
    r = requests.post(
        "https://api.line.me/v2/bot/message/push",
        headers={"Authorization": f"Bearer {token}"},
        json={"to": uid, "messages": [{"type": "text", "text": text[:4800]}]},
        timeout=30,
    )
    print("LINE:", r.status_code, r.text[:200])


def push_email(text: str):
    user, pw, to = os.getenv("SMTP_USER"), os.getenv("SMTP_PASS"), os.getenv("MAIL_TO")
    if not (user and pw and to):
        return
    msg = MIMEText(text, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = "台股選股日報", user, to
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(user, pw)
        s.send_message(msg)
    print("Email sent")


if __name__ == "__main__":
    picks = run()
    text = to_text(picks)
    comment = llm_comment(text)
    if comment:
        text += "\n\n🤖 AI點評\n" + comment
    print(text)
    write_summary(text)
    push_line(text)
    push_email(text)
    try:
        os.makedirs("output", exist_ok=True)
        picks.to_csv(f"output/{dt.date.today().isoformat()}.csv",
                     index=False, encoding="utf-8-sig")
    except Exception as e:
        print("save csv failed:", e)
    sys.exit(0)
