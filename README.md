# 育兒書專區（公開版）

Pang 育兒書專區的公開靜態網站，以 GitHub Pages 發佈（repo：`KennethEnglun/babybook`）。
內容為精選高評價育兒書：書目資料、公開評分及來源、類型標籤、適合年齡、內容簡介、
章節大綱，以及詳盡解說——核心主張、適合家長、閱讀指南、逐章導讀、每個實用理論的
原理／實踐步驟／完整情境例子／示範對白／常見誤用／年齡調整／小練習／見效跡象、
實踐計劃、常見疑問與注意事項。網站支援搜尋、按類型篩選及按評分排序，
點按書籍可看詳情，有「詳盡解說」標記的書已備完整深化內容。
純靜態頁面，無登入、無外部 CDN 依賴。

## 私隱排除

公開資料只包含書籍本身的公開資料。以下私人資料一律不會出現在本 repo：

- 個人閱讀狀態
- 個人評分
- 個人筆記

`scripts/sanitize_books.py` 以白名單方式只保留公開書目欄位，其餘欄位全部丟棄；
封面連結只保留一般公開的 http(s) 圖片網址，私人或需登入的連結會改為空值，
頁面會以書名封面代替。

## 封面來源

私人空間匯出的封面是內部路徑，不能公開。清理腳本會在封面缺失／內部時，
按以下次序尋找並驗證公開封面（必須成功載入為圖片才會採用）：

1. Open Library，以 ISBN 查詢（`?default=false`，無封面時回傳 404，
   不會誤用佔位圖）。
2. Google Books，以 ISBN 查詢縮圖（只接受 ISBN 相符的版本；
   被限流（429）時該次同步會停止再查詢 Google Books）。
3. 由 `sourceUrl` 的博客來（books.com.tw）／金石堂（kingstone.com.tw）
   商品編號推導的封面圖。

已驗證並寫入 `data/books.json` 的封面會在下次同步時保留（以 ISBN、
其次書名配對），所以人手驗證的封面不會被每日同步洗走。找不到公開
封面的書 `coverUrl` 維持空值，頁面以書名封面代替，絕不虛構封面網址。
離線測試可用 `--no-cover-lookup` 跳過所有網絡查詢（保留邏輯仍會執行）：
`python3 scripts/sanitize_books.py /tmp/raw_listbooks.json --no-cover-lookup`

## 檔案

- `index.html` — 公開頁面（讀取 `data/books.json`）
- `data/books.json` — 已清理的公開書目資料，含 `generated_at`（香港時間）
- `scripts/sanitize_books.py` — 將私人空間匯出的原始資料清理成公開資料

## 每日同步計劃

1. 從私人育兒書專區讀取書目（`listBooks` action）。
2. 原始輸出只存放在暫存位置（例如 `/tmp/raw_listbooks.json`），切勿提交到 repo。
3. 執行清理腳本產生公開資料（會自動補上可驗證的公開封面，見「封面來源」）：
   `python3 scripts/sanitize_books.py /tmp/raw_listbooks.json`
4. 檢查腳本輸出的書本數目與封面數目，並刪除暫存的原始檔。
5. 將更新後的 `data/books.json`（以及有需要時的 `index.html`）提交並推送到
   GitHub Pages repo `KennethEnglun/babybook`。

## 本地預覽

在 repo 根目錄執行：

```bash
python3 -m http.server 8000
```

然後開啟 <http://localhost:8000/>。由於頁面以 `fetch` 讀取 `data/books.json`，
請用 HTTP 伺服器預覽，不要直接以 `file://` 開啟。
