# 台股選股機器人（GitHub Actions）

每個交易日 14:30（台灣時間）自動：抓 TWSE 成交值前 200 檔 → yfinance 取日K → 技術面評分 → LINE / Email 推播前 10 檔。

## 部署
1. 建立 GitHub repo，把本資料夾全部推上去（含 `.github/workflows/`）。
2. Repo → Settings → Secrets and variables → Actions，新增（用到哪個推播就設哪個）：
   - LINE：`LINE_CHANNEL_TOKEN`（Messaging API channel access token）、`LINE_USER_ID`
   - Email（Gmail 應用程式密碼）：`SMTP_USER`、`SMTP_PASS`、`MAIL_TO`
3. Actions 分頁 → stock-screener → Run workflow 手動測試。

## 調整
環境變數 `UNIVERSE_SIZE`、`PICK_N`、`MIN_PRICE`、`MIN_AVG_VOL` 可在 workflow 的 env 覆寫；策略改 `screener.py` 的 `score()`。
注意：LINE Notify 已終止服務，故用 Messaging API。cron 以 UTC 計，GitHub 排程可能延遲數分鐘。
本工具僅為技術面篩選，非投資建議。
