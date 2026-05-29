# Project Scratchpad

## [Current Focus]
- ✅ 2026-05-29/30【結案】AI Meilisearch 搜尋品質全面改善，Playwright 實機驗證通過，所有已知根因均已修正並部署。

  ### 程式碼修正（cps/search.py、cps/search_meilisearch.py、cps/tasks/meilisearch_index.py）

  **RC-1（Critical）**：`TaskReindexMeilisearch.run()` 新增冪等 settings PATCH，設 `searchableAttributes: [title, tags, series, authors, publisher, comments]` + `filterableAttributes: [tags, authors, series]`；title/tags 優先取代 Meilisearch 預設全等權重。

  **RC-2（Critical）**：`_ai_rerank_ids()` 重寫，加入 title 評分（全 query 子字串=30 / 全 token=20 / 任一 token=1）；tag group 全命中=N×4、部分=k；全 0 分時保留 Meilisearch 原始排序。評分階梯確保「全 title 命中 > 全 tag 命中 > 部分 tag 命中 > 單 token 在標題 > 引擎語意順序」。

  **RC-3（Medium）**：`_ai_rerank_ids()` title 查詢加 `common_filters(True)`，消除跨使用者排序偏移。

  **RC-4（High）**：`search()`/`hybrid_search()` 加 `showRankingScore: True`；`ai_hybrid_search()` fallback blend 改用 `_rankingScore`（無則退回 positional proxy），blend 比率依 `ai_semantic_ratio` 設定（取代硬編碼 0.6/0.4）。

  **RC-5（High）**：`external_rerank()` + `_apply_external_rerank()` 接入 `ai_rerank_url` 設定，cross-encoder reranker 從死碼變為可用路徑。

  **RC-6（High）**：`get_embedding_coverage()` 讀 stats 頂層 `numberOfEmbeddedDocuments`（修正先前錯誤讀 embedders 子 dict 的 bug）；`remove_stale_embedders()` 移除重複 embedder；`TaskReindexMeilisearch` reindex 後自動呼叫兩者。

  **RC-7（Medium）**：tag group 建立加入 CJK 子字串包含比對（token 在 tag 內 或 tag 在 token 內），多字中文書名不再全部得 0 分。

  **RC-8（Low）**：`search.py:112` 語言排除 `db.Books.series.any(...)` → `db.Books.languages.any(...)`。

  **Playwright 實機測試發現並補修的額外問題**：
  - 「語言:漢語」group 從未建立的根因：`中文`/`漢語` token 被 `continue` 跳過後，即使精確 tag 不存在也不做 substring fallback → 加 `else` 分支補 substring 搜尋，「語言:漢語」、「翻譯者:xxx中文版」等現在可正確計分。
  - 全 tag 命中被「單 token 出現在標題」覆蓋：原 `title_any=10 → 5`，最後降至 `1`，確保任何 2+ tag 部分命中（score≥2）都優先於偶然標題命中（score=1）。
  - 全 tag 命中獎勵從 `N×2` 調整為 `N×4`，與 `title_any=1` 搭配後，N≥2 全 tag 命中（≥8）永遠高於標題偶然命中（1）。

  ### Meilisearch live 設定修正（直接 PATCH，不須重新部署程式）
  - `searchableAttributes` / `filterableAttributes` 已套用 ✅
  - `ollama2` 重複 embedder 已移除（計算量減半）✅
  - `documentTemplateMaxBytes` 400 → 1000（修正 UTF-8 截斷造成 dimension=0）✅
  - 向量覆蓋度 6487/6618 → **6618/6618（100%）**：根因為 400-byte 截斷落在多位元組邊界，Ollama 收到 invalid UTF-8 回傳 dimension=0；批次刪除 131 本再重新加入解決，剩餘 2 本單獨重試後全部完成 ✅

- ⏳ 2026-05-25 20:00:32 CST：補強 comic reader 解析度規劃：最終驗證需涵蓋 5 本書，至少 2 本彩色、至少 2 本黑白／灰階；書本分類需由 probe 對代表頁面做 saturation / RGB channel-difference 統計自動判斷。
- ⏳ 2026-05-25 19:58:37 CST：補強 comic reader 解析度規劃：新增主動 render duration optimization，不只避免退步；probe 需拆 decode、canvas allocation、drawImage、post-process、layout/style、cleanup，並驗證 median 改善或中性、P95 不退步。
- ⏳ 2026-05-25 19:53:33 CST：補強 comic reader 解析度規劃：圖片渲染需避免 memory leak；新增 object URL revoke、`ImageBitmap.close()`、prefetch metadata evict、AI upscale stale state 與 Long Strip canvas backing store 的生命週期驗收。
- ⏳ 2026-05-25 19:50:49 CST：補強 comic reader 解析度規劃：Best Algorithm 縮放策略需配合既有 `settings.prefetch` window；目前頁維持同步快速 draw，下一頁／鄰近頁才可背景預先計算 target size、effective DPR clamp 與可選 pre-resize，且 stale work 必須可丟棄。
- ⏳ 2026-05-25 19:49:24 CST：補強 comic reader 解析度規劃：清晰度與最佳縮放不得明顯拖慢圖片載入；SSIM / MS-SSIM 與原圖 reference 對比只屬 verifier，不進 production render path，並新增 first visible page / page-turn latency budget。
- ⏳ 2026-05-25 19:45:38 CST：補強 comic reader 解析度規劃：縮放必須特別處理 iPadOS / Safari canvas edge、area、總 canvas memory 與 `createImageBitmap` resize 支援差異；不可假設 iOS 18 放寬限制，需 runtime 偵測並以 effective DPR clamp 保護。
- ⏳ 2026-05-25 00:06:46 CST：補強 comic reader 解析度規劃：使用者要求非 AI 縮放只保留「最佳演算法」一種、AI 放大保留手動；原圖對比採正規 full-reference IQA，規劃改以 SSIM / MS-SSIM 為主，PSNR 與邊緣保留為輔，LPIPS 僅列後續選項。
- ⏳ 2026-05-24 23:57:21 CST：補強 comic reader 解析度規劃：使用者要求必須直接打開書本內容確認，並將清晰度與原圖 decoded reference crop 做對比；book `8481` reader 短 probe 已確認可直接開啟且無 console error。
- ⏳ 2026-05-24 23:51:41 CST：進入 `$ralplan` 規劃 comic reader 解析度／銳利度修正；範圍限定 `cps/static/js/kthoom.js` 渲染尺寸、HiDPI、CSS second scaling、fit/page display 模式與自動化截圖銳利度驗證，本階段不修改實作。
- ✅ 2026-05-13 23:09:28：修正 Content Thumbnails admin task 全部失敗根因；任務改用 detached-safe 輕量資料結構，不再於關閉 Calibre DB session 後讀取 lazy relationship。
- ⏳ 2026-05-13 17:21:45：繼續評估不使用 nginx／反向代理時，Calibre-Web 本身是否還能改善瀏覽器或伺服器端快取策略；範圍包含 Flask static、封面／內容縮圖、HTML 頁面與動態 API 的 cache header。
- ⏳ 2026-05-13 16:17:47：開始評估一般介面載入效能（非 comic reader）：首頁、書本介紹頁、大量圖片列表；需核對既有封面／內容縮圖 cache 是否真的命中，並找出可繼續改善的載入瓶頸。
- ✅ 2026-05-13 00:37:53：完成最大 CBZ 實機測試與小幅 streaming reader 修正；確認 `/show/759/cbz` 全程 `206` Range，TOC 全量縮圖完成後可跳第 120／240 頁，無 console error。
- ✅ 2026-05-13 00:08:34：完成 comic reader 效能改善第三段：保留 TOC 全量貪心，但避免閱讀預取已產生縮圖的頁面被背景 TOC 再次讀取與解碼。
- ✅ 2026-05-13 00:05:42：完成 comic reader 效能改善第二段：導入 `createImageBitmap` decode path，降低 ZIP STORE AVIF bytes 轉成 object URL 後再用 DOM `Image` 解碼的主執行緒與生命週期壓力。
- ✅ 2026-05-12 23:56:37：完成 ZIP extraction flow 效能修正：先不更換 zip library，改讓 `zipstream.js` 對 ZIP STORE AVIF entries 走無 inflate streaming path，只有 deflated entries 才要求 `DecompressionStream` 或回退。
- ⏳ 2026-05-12 23:37:52：使用者已完成全書庫轉換；重新唯讀檢查 `/Volumes/GM7000/calibreNew` 的 CBZ/ZIP 格式，確認 AVIF entries 是否已改為 ZIP STORE。
- ⏳ 2026-05-12 23:05:08：建立書庫 CBZ/ZIP 轉換腳本，將 AVIF entries 改為 ZIP STORE；需支援傳入書庫根路徑遞迴處理、預設備份、原子替換、dry-run 與驗證測試。
- ⏳ 2026-05-12 22:54:14：評估 comic reader 效能改善方向：保留 TOC 全量貪心策略，釐清舊 zip library、zip stream、AVIF-only 圖片與主執行緒解碼／縮圖流程的效能上限。
- ⏳ 2026-05-12 22:45:38：依使用者補充需求修正 comic reader review 判斷：TOC 全量貪心預載與 ZIP stream 背景慢跑是刻意設計，內網流量成本低於閱讀體驗。
- ⏳ 2026-05-12 22:39:54：靜態檢查 comic reader `cps/static/js/kthoom.js` 的 zip streaming、記憶體釋放與 TOC 設計是否仍有問題；本回合預設不修改應用程式碼。
- ⏳ 2026-05-12 22:37:07：處理使用者 `/approve auto` 指令；目前介面無法由 Agent 持久切換核准模式，後續將在既有權限內自動執行低風險步驟，遇到升權或破壞性動作時依系統核准流程處理。
- ⏳ 2026-04-15 17:01:08：Meilisearch 重啟後仍出現 hybrid（semanticRatio=80%）命中缺失（預期 id：833/755/981；實際 981 於語意權重高時不在 hits）。確認為 `numberOfEmbeddedDocuments` 未達 `numberOfDocuments`（6200/6326）所致，需設計「缺向量覆蓋度檢查 + force re-embed／觸發」策略。
- ✅ 2026-04-15：核對 Meilisearch Compose 與 index 主鍵對應：
  - `meilisearch-compose.yaml` 使用 `network_mode: "host"` 與持久化 volume（`/meili_data`）。
  - Meilisearch index `books` 的 `primaryKey` 為 `id`。
  - 直接查詢 `/indexes/books/documents/833、/755、/981` 皆可取得，表示「id 對不上」假設不成立；問題更可能是語意向量覆蓋／排序行為差異。

- ✅ 修正 AI search 結果 tag match 順序（全命中優先於部分命中），並避免 Meilisearch embedder URL 過度改寫導致可達性問題。
## [Progress]
- ✅ 2026-05-24 22:58:08：完成 detail page page count request elimination：新增 Jinja filter `content_page_count`，若 `_page_count.txt` 存在且未比 archive 舊，書本介紹頁直接輸出 `data-page-count`；前端有 `cachedTotal` 時直接 render thumbnails，不再 fetch `/ajax/page_count`。live 驗證：`/book/8481` 回 `data-page-count="14"`、HTML time `0.040827s`；`/book/759` 回 `data-page-count="240"`、HTML time `0.022322s`。
- ✅ 2026-05-24 22:52:24：完成 page count cache：新增 per-book `_page_count.txt`，`/ajax/page_count` 先依 archive mtime 驗證 cache，命中即回應，不再開 CBZ；cache miss 才掃 archive 並寫入 count。已為現有 `6610` 本補齊 page count cache，耗時 `7.74s`、失敗 `0`。live 驗證：`/ajax/page_count/8481` 三次 `0.007856/0.007631/0.006739s` 回 `{"count":14}`；`/ajax/page_count/759` 三次 `0.010531/0.006650/0.006855s` 回 `{"count":240}`。
- ✅ 2026-05-24 22:48:35：完成 page thumbnail cache-hit fast path：`/ajax/page_thumb` 在完成書本權限檢查後，會先用 `book_id/page/w` 直接查新 layout 與 legacy content thumbnail cache，命中即回檔，不再先 `_open_comic_archive()` 讀 ZIP central directory；只有 cache miss 才打開 archive。live 驗證：`/ajax/page_thumb/8481/1?w=160` 三次 `0.011364/0.006558/0.005365s`；`/ajax/page_thumb/942/207?w=160` 三次 `0.009359/0.006891/0.007736s`，均回 `200`。
- ✅ 2026-05-24 22:45:15：完成 content thumbnail cache migration 後驗證：`rclone size cps/cache/content_thumbs/books` 回 `951,803` 個物件、`8.177 GiB`；`rclone size cps/cache/content_thumbs/co` 回 `0`，legacy `co` 已清空。按 Calibre ZIP central directory 逐頁對帳：預期 `951,810` 張縮圖，缺 `9` 張、分布 `7` 本，皆為先前確認的壞 JPG/PNG 來源；全量對帳耗時 `27.36s`。route 抽查 `/ajax/page_thumb/8481/1?w=160` 與 `/ajax/page_thumb/942/207?w=160` 均回新 layout 檔名 `pXXXXXX_w160.*` 與 `Cache-Control: private, max-age=2592000, immutable`。另有 `000/759/p000031.avif` 與 `000/759/p000031_w162.webp` 兩個非 `w160` 物件，來自先前手動 live 測試。
- ✅ 2026-05-24 22:32:13：完成 content thumbnail cache migration task 實作並部署：新增 `TaskMigrateContentThumbnailCache`，可從 admin 頁面新按鈕 `Migrate Thumbnail Content Cache` 觸發，將 legacy `content_b...` 檔案移動到 `content_thumbs/books/<book-id-shard>/<book_id>/pXXXXXX[_wN].ext`；任務可取消、可重跑，目標已存在時刪除舊檔以完成去重。已重啟 live Calibre-Web（PID `96396`），`8083` 正常回 `302`。
- ✅ 2026-05-24 22:25:50：完成 content thumbnail 下一階段修正並部署：新增 `cps/content_thumbs.py`，新內容縮圖 layout 改為 `content_thumbs/books/<book-id-shard>/<book_id>/pXXXXXX_w160.ext`，route 與 task 先查新 book folder，再回退舊 `content_b...` legacy cache，避免既有 `8.177 GiB` cache 失效。JPG/PNG 轉縮圖在 Pillow 失敗時改 fallback 到 ImageMagick；已把可修復缺檔補進正式新 layout，`23` 張缺檔降為 `9` 張來源壞圖。live 驗證：`/ajax/page_thumb/942/207?w=160` 命中新 layout 回 `200 image/jpeg filename=p000207_w160.jpg`；`/ajax/page_thumb/8481/1?w=160` 命中 legacy 回 `200 image/webp filename=content_b8481_p1_w160.webp`。
- ✅ 2026-05-24 22:13:22：完成 content thumbnail cache 生成結果檢查：`rclone size cps/cache/content_thumbs` 回報 `951,789` 個檔案、`8.177 GiB`；Calibre 書庫 ZIP central directory 重算預期 `951,810` 個 image entries（AVIF `951,327`、JPG `396`、GIF `82`、PNG `5`），archive errors `0`。直接檔名對帳缺 `23` 張，分布於 `17` 本書，完成率約 `99.9976%`；缺檔原因主要是 Pillow 拒絕超大像素或破損 JPG/PNG，另有 `6` 張 AVIF 單獨用 `magick` 可轉，疑似可重試補齊。另確認 `content_*` 檔名導致所有內容縮圖集中在 `content_thumbs/co`，近百萬檔單目錄會拖慢掃描與維護操作，是下一個 cache layout 效能改善點。
- ✅ 2026-05-13 23:09:28：定位並修正 Content Thumbnails admin task 全部失敗根因：`get_books_with_comic_archives()` 回傳 detached `Books` ORM 物件後關閉 session，後續讀取 lazy relationship `book.data` 造成每本都 `DetachedInstanceError`。已改為一次查出 `Books.id/path` 與 `Data.name/format` 並組成 detached-safe 輕量物件；單本 book `759` 實測可解析 archive path，全書庫查詢回 `6610` 本且首尾樣本 archive 均可定位。
- ✅ 2026-05-13 22:57:44：完成第一項內容縮圖預生成任務實作與部署：新增 `TaskGenerateContentThumbnails`，admin content cache 按鈕與 scheduled tasks 會排入真正的內容頁縮圖生成；任務只保存 `w160` 顯示縮圖，不永久保存原始 AVIF。已重啟 live Calibre-Web（PID 20625）並確認 `8083` 回應。
- ✅ 2026-05-13 17:41:11：完成 production static cache 部署與 live 驗證：重啟後 `/book/8481` HTML 已產生 `/static/...?...` 內容 hash（例如 `style.css?q=e98f20c`、`details.js?q=c71c58c`）；hashed CSS/JS 均回 `Cache-Control: public, max-age=31536000, immutable`；未帶 hash 的 `/static/css/style.css` 維持 `no-cache`；`/sw.js` 仍為 `no-cache`。
- ✅ 2026-05-13 17:25:11：完成快取策略現況確認：live `/static/css/style.css`、`/static/js/details.js`、`/static/img/loader.gif` 皆回 `Cache-Control: no-cache`；正式啟動的 `/book/8481` HTML 中 static URL 未帶 hash query；`cache_buster.init_cache_busting(app)` 目前只在 `FLASK_DEBUG` 時啟用。已修正的 `/cover/8481/sm?c=...` 與 `/ajax/page_thumb/8481/1?w=160&c=...` 則已回 `private, max-age=2592000, immutable`。
- ⏳ 2026-05-13 16:34:44：使用者補充正式啟動方式為 `/Volumes/KioxiaG2/script/run_calibre-web.sh`，使用 `conda activate calibre-web` 後執行 `python cps.py`；已授權 kill/restart 目前 Calibre-Web process 進行 live 驗證。
- ✅ 2026-05-13 17:01:30：依使用者提醒修正 AVIF 處理邊界：Pillow 只用於 Calibre `cover.jpg` 封面縮圖補洞；CBZ 內容頁 AVIF 縮圖改用 `magick` CLI 產生寬度限定的 WebP cache。live 驗證 book `8481`：封面 `sm/md/lg` 從原本 `867447` bytes 原圖改為 `14730/50946/102248` bytes；內容頁縮圖 `/ajax/page_thumb/8481/1?w=160` 從原始 AVIF `1070873` bytes 改為 WebP `18368` bytes，後續命中約 `0.007590s`。
- ✅ 2026-05-13 16:29:57：實測目前執行中的服務尚未命中首頁新書封面 cache：`/cover/8481/sm|md|lg` 都回原圖 `cover.jpg`，`Content-Length=867447`、`Cache-Control: no-cache`；`thumbnail` DB 只有 `6542` 本書的 3 種解析度，書庫最新 id 到 `8481`，首頁新書區缺縮圖 cache。
- ✅ 2026-05-13 16:26:10：完成第一輪介面載入修正：內容縮圖 cache hit 先回檔案、不再先解壓頁面；圖片快取回應加 `private, max-age=2592000, immutable`；detail page 首屏封面改載 `lg` thumbnail，hover zoom 才使用原圖；封面縮圖缺失時在既有封面快取設定開啟下補單張 cache。
- ⏳ 2026-05-13 16:17:47：開始讀取歷史 commit 與目前 route/template；已定位候選 commit `1407cea0`（封面 lazy/srcset）與 `6895abe7`（書本介紹頁內容縮圖 disk cache）。
- ✅ 2026-05-13 00:49:10：修正最大 CBZ probe 的副作用風險：預設跳頁前攔截 `setRead()`，避免測試最後一頁時送出閱讀狀態 POST；fresh probe 顯示第 240 頁 `suppressedReadStatusPosts=1`、archive `206=484`、`200=0`、failures `0`、TOC `240/240`、console error 為空。補跑 `node --check cps/static/js/compress/zipstream.js` 與 `python3 test/test_repack_cbz_store_avif.py` 通過。
- ✅ 2026-05-13 00:43:17：Ralph stop hook 要求 fresh verification；提交 `ea672c94` 後重新通過 `node --check cps/static/js/kthoom.js`、`node --check cps/static/js/compress/zipstream.js`、`python3 -m py_compile scripts/browser_cbz_perf_probe.py`、`python3 test/test_zipstream_static.py`、`python3 test/test_repack_cbz_store_avif.py`，並重新跑最大 CBZ Chrome probe：`archive_206=484`、`archive_200=0`、`archive_failures=0`、TOC `240/240`、跳第 120／240 頁正常、console error 為空、Chrome 總 RSS 約 `850,784 KiB`。
- ✅ 2026-05-13 00:37:53：最大 CBZ Chrome 回歸通過：120 秒內 TOC 縮圖完成 `240/240`，archive requests `484`、archive bytes 約 `2.016 GB`、`archive_206=484`、`archive_200=0`、`archive_failures=0`；跳第 120／240 頁正確顯示且進度文字已清空。Chrome 總 RSS 約 `726,960 KiB`，JS heap 約 `4.2 MB`。
- ✅ 2026-05-13 00:31:44：修正 streaming path：刪除重複 TOC placeholder 建立，並在全量 TOC 縮圖完成後避免後續跳頁預取把載入文字重新設為 `Decoding…`。
- ✅ 2026-05-13 00:28:31：最大 CBZ 初始 Chrome 長跑完成：TOC 縮圖 `240/240`，所有 archive request 均為 `206`，無 console error；觀察到舊版進度文字會在完成後殘留 `Decoding…`。
- ✅ 2026-05-13 00:22:03：已驗證最大 CBZ `/show/759/cbz` 支援 `Range: bytes=0-0` 與 `Range: bytes=-66000`，皆回 `206 PARTIAL CONTENT`，Content-Range 總長 `2013636026`。
- ⏳ 2026-05-13 00:21:13：重新確認 `test` 使用者角色為 `258`，已包含 Viewer bit；登入後 `/read/759/cbz` 回 `200`，可開始最大 CBZ reader 實測。
- ⏳ 2026-05-13 00:17:22：使用者已提供測試帳號 `test/123` 並表示 Calibre-Web 正在 `http://192.168.1.108:8083/`；shell 端 `curl` 連線被拒，改走 in-app Browser 進行實測。
- ⏳ 2026-05-13 00:14:01：開始瀏覽器效能驗證；先確認最大 CBZ 的 book id、Calibre-Web URL 與本機服務狀態，再收集載入時間、console error、Range requests 與可見 UI 結果。
- ✅ 2026-05-13 00:08:34：已加入 `thumbnailReady` 狀態；streaming path 的背景全量 TOC 會跳過已由閱讀預取完成縮圖的頁面，不降低 TOC 最終完整度。
- ✅ 2026-05-13 00:05:42：已修改並驗證 `kthoom.js` decode pipeline；範圍限定 archive-sourced image rendering／thumbnail helper，不改 TOC 全量貪心策略、不改 CBR server fallback 的 base64 行為。
- ✅ 2026-05-12 23:56:37：已實作並驗證 `zipstream.js` 的 `requiresDecompressionStream` 判斷與 entry 壓縮法 metadata；`kthoom.js` streaming gate 改為 ZIP stream 可用即先嘗試，遇到 deflated entries 且缺少 `DecompressionStream` 時才回退完整載入；補上 streaming path 的 `archiveEntries = entries`，讓旋轉／重繪可重新讀取 entry。
- ✅ 2026-05-12 23:37:52：完成轉換後書庫檢查：6,610 個 archive 全部可讀；951,327 個 AVIF entries 全部為 ZIP STORE；`archives_with_deflated_avif=0`；`scripts/repack_cbz_store_avif.py /Volumes/GM7000/calibreNew --dry-run` 回報 `already_ok=6610`。
- ⏳ 2026-05-12 23:37:52：開始轉換後 ZIP central directory 檢查；不解壓影像、不修改書庫。
- ✅ 2026-05-12 23:05:08：完成 `scripts/repack_cbz_store_avif.py` 與 `test/test_repack_cbz_store_avif.py`：腳本可遞迴處理書庫 `.cbz/.zip`，將 `.avif` entries 改為 ZIP STORE，預設建立 `.bak` 備份，支援 `--dry-run`、`--no-backup`、`--workers`、`--overwrite-backup`；已用臨時 CBZ 驗證實際可運作。
- ⏳ 2026-05-12 23:05:08：開始 test-first 實作 `scripts/repack_cbz_store_avif.py`；本回合只在專案內新增腳本與測試，實際驗證使用臨時 CBZ，不直接修改 `/Volumes/GM7000/calibreNew`。
- ✅ 2026-05-12 22:58:45：完成 `/Volumes/GM7000/calibreNew` ZIP/CBZ central directory 唯讀評估：6,610 個 archive 全部可讀；951,810 個 image entries，其中 951,327 個為 AVIF（99.95%）；所有 entries 皆為 deflated，AVIF stored entries 為 0。
- ✅ 2026-05-12 22:54:14：確認前端壓縮依賴現況：`cps/static/js/compress/jszip.js` 為 2009-2014 版 JSZip vendor，`uncompress.js` 來自 2017 uncompress.js；目前自製 `zipstream.js` 已用 HTTP Range + `DecompressionStream`，但沒有 worker／robust library 管理。
- ⏳ 2026-05-12 22:54:14：開始 brainstorming／讀碼評估，不修改應用程式碼；目標是提出 ZIP／AVIF reader 效能改善設計取捨。
- ✅ 2026-05-12 22:45:38：重新分類 comic reader 風險：TOC 全量縮圖不視為缺陷；仍需關注 streaming path 未設定 `archiveEntries`、blob URL 釋放後重繪來源不足、CBR fallback 保留完整 base64 的記憶體風險。
- ✅ 2026-05-12 22:39:54：完成 `kthoom.js`／`zipstream.js` 靜態 code-review：`node --check cps/static/js/kthoom.js` 與 `node --check cps/static/js/compress/zipstream.js` 通過；`eslint` 因 ESLint 10 與專案 `.eslintrc` 不相容而無法執行。
- ⏳ 2026-05-12 22:39:54：開始 code-review 檢查；範圍限定 `kthoom.js`、相關 template／route／靜態資源引用，先讀碼再判斷是否需要後續修補。
- ✅ 2026-05-12 22:37:07：已依 `.cursor/rules` 讀取專案規範並同步本回合 `scratchpad.md` 狀態；確認不執行任何破壞性動作。
- ✅ 2026-04-15：實作並驗證：
  - `cps/search.py`：AI 模式下依查詢 token 與 tags 的命中數進行穩定重排序（中文/漢語做同群處理），確保全命中優先；同分用原始 AI/Meili 順序 tie-break。
  - `cps/search_meilisearch.py`：限制 embedder URL 只在 localhost/loopback 時改寫到 `host.docker.internal`（不再改寫 private IP），降低破壞既有 LAN 私網設定風險。
  - 驗證：`python3 -m compileall -q cps` 通過。
- ✅ 2026-04-15 17:38:32：執行 `ai-slop-cleaner`（變更範圍限定於 `.gitignore`、`cps/search.py`、`cps/search_meilisearch.py`）：
  - `cps/search_meilisearch.py`：刪除未使用的 `_embed` 與 `vector_search`，避免死碼累積。
  - `cps/search.py`：精簡 `/ajax/suggest` 產生建議項的重複邏輯、補齊必要換行以提升可讀性。

- ✅ 2026-04-14 16:29:55：已建立根目錄 `AGENTS.md` contributor guide。
- ✅ 2026-04-14 16:30:21：完成 `python3 -m compileall cps` 驗證。
- ✅ 2026-04-14 16:35:02：確認 `gitleaks` 可執行；`eslint 10.x` 與現有 `.eslintrc` 不相容。
- ⏳ 2026-04-14 16:39:20：進入 `$deep-interview`，分析 AI search 自然語言搜尋問題與改進計畫。
## [Remaining Tasks]
- （無待處理項目，AI Meilisearch 搜尋改善已全部結案）

## [Technical Notes]
- ⏳ 2026-05-24 23:05:26：繼續下一階段介面載入效能修復；先重建目前 page count/content thumbnail cache 狀態，並重新量測 live HTML 與 thumbnail route timing，再決定修改點。

- ✅ 2026-05-24 23:14:25：完成下一階段介面載入修復：列表封面 macro 預設只輸出 sm 且 fetchpriority=low，避免高 DPI 自動抓 md/lg；隱藏 list view 封面改用 data-src deferred，切換 list 時由 hydrateDeferredImages 補上 src；detail 內容縮圖首 8 張改 eager/high priority 並移除 [thumbs] console log。驗證：test_interface_image_cache_static 15 tests 通過、py_compile 通過、git diff --check 通過；live 首頁實際可載入 cover src 從 120 降為 60，另 60 為 data-src deferred，HTML / 759 detail 皆 200。

- ✅ 2026-05-24 23:25:45：完成使用者指定前三項下一階段效能工作：1) 新增 scripts/browser_navigation_perf_probe.py 以 headless Chrome CDP 量測首頁、書本頁、author/series/category 與對應 books list 跳轉 waterfall；2) grid/list 初始 DOM 按需化，row-list 改成 inert template，LIST 切換時 hydrateDeferredTemplate + hydrateDeferredImages；3) 修正列表查詢 N+1 風險，fill_indexpage 對 Books 預載 authors/series/ratings/data，order_authors 改批次查 Authors.sort/id。驗證：16 tests OK、py_compile OK、git diff --check OK；live CDP probe 顯示首頁 active nodes=957、rowListTemplateNodes=1098、初始 images=60，LIST 切換後 active=1098、images=120、dataSrc=0；/author nodes=8366、/category nodes=12977 是剩餘長列表 DOM 熱點。
- Web cache strategy（2026-05-13 17:25:11）：不使用 nginx 時仍可由 Flask 改善 browser cache。最高收益是正式環境啟用 static URL content hash，並對帶 hash 的 `/static/*` 回 `public, max-age=31536000, immutable`；未帶 hash 的 static 可維持短快取或 no-cache，避免手動直連 stale。動態 HTML 頁面維持不長快取；封面與內容縮圖已適合 private immutable；`page_count` 這類 tiny JSON 可選擇性加 `?c=last_modified` 與短 private cache，但收益低於 static。
- Interface image cache（2026-05-13 16:29:57）：既有封面 lazy/srcset 機制只有在 `thumbnail` DB row 與 `cps/cache/thumbnails` 檔案存在時才有效；新書缺 row 時 `/cover/<id>/sm|md|lg` 會落回原始 `cover.jpg`。內容縮圖 `page_thumb` 舊流程會在檢查 disk cache 前先 `extract(page-1)`，因此 cache hit 仍有 archive I/O，已列為優先修正。
- Interface AVIF thumbnail boundary（2026-05-13 17:01:30）：不要把 Pillow 當作 AVIF 方案；目前 Pillow fallback 僅補 Calibre 封面 `cover.jpg`，CBZ 內容 AVIF 預覽使用 Homebrew/ImageMagick `magick` 轉小張 WebP，`magick` 不存在或轉換失敗時才退回原始 AVIF cache。
- Max-size CBZ browser probe（2026-05-13 00:37:53）：最大書本為 book id `759`，檔案大小 `2,013,636,026` bytes、`240` 個 AVIF entries、全部 ZIP STORE。實測符合目前設計：TOC 全量貪心會在背景讀完整本，因此內網流量約等同整本 CBZ；但不是 full-download fallback，所有 `/show/759/cbz` request 都是 `206` Range。
- CreateImageBitmap direction（2026-05-13 00:01:03）：優先做 reader 端 decode path，而不是換 zip.js；設計上 `ImageFile` 可保留 `Blob` 給 `createImageBitmap`，`setImage` 直接 draw `ImageBitmap` 到 canvas，失敗才建立 object URL 回退。縮圖仍可全量貪心產生，但應避免永久保留 full-size blob／object URL。
- ZIP extraction optimization（2026-05-12 23:52:43）：目前策略符合「產生端 AVIF 改 ZIP STORE 優先」：stored entries 可直接 Range 讀取 compressed bytes 作為原始影像 bytes，不需要 `DecompressionStream`；deflated entries 保持原解壓需求與 fallback，避免為舊／混合 archive 犧牲相容性。下一層效能改善才是 `createImageBitmap` decode pipeline 與必要時評估 zip.js `HttpRangeReader`。
- Post-repack ZIP verification（2026-05-12 23:37:52）：`avif_method_counts={'stored': 951327}`，`method_counts={'stored': 951327, 'deflated': 500}`；剩餘 deflated entries 皆非 AVIF（多半為非 AVIF 圖片或 metadata），符合「AVIF 改 ZIP STORE、非 AVIF 保留原策略」的腳本設計。
- Repack script usage（2026-05-12 23:05:08）：建議先跑 `scripts/repack_cbz_store_avif.py /Volumes/GM7000/calibreNew --dry-run`；確認後若磁碟空間足夠可直接跑預設備份模式，若不想保留 `.bak` 則使用 `--no-backup`。大量外接碟 I/O 建議先用 `--workers 1` 或小量測試，再依磁碟吞吐調整。
- Calibre library ZIP evaluation（2026-05-12 22:58:45）：書庫 AVIF entries 全部使用 ZIP deflate，總 AVIF compressed/uncompressed ratio 為 1.0003，代表 deflate 後反而增加約 156.53 MiB；若可控制 CBZ 產生流程，AVIF entries 改成 ZIP store 是明確優先方向，可省去 reader 端 inflate 與略減檔案大小。
- Comic reader performance direction（2026-05-12 22:54:14）：若內容幾乎都是 AVIF，ZIP 層最佳化重點不是單純換 unzip library，而是避免 AVIF 再被 ZIP deflate 重複壓縮、保留 Range random access、把 AVIF decode／縮圖生成移出主執行緒或改成瀏覽器原生 `createImageBitmap` pipeline。候選方向：1. 保留自製 `zipstream.js` 並修補 worker／重繪來源；2. 換 `@zip.js/zip.js` 的 `HttpRangeReader`／worker pool；3. 若可控制 CBZ 產生流程，AVIF entries 改用 ZIP store method。
- Comic reader requirement update（2026-05-12 22:45:38）：使用者明確要求 TOC 採全量貪心策略，ZIP stream 可背景慢慢跑；內網環境不在意流量，閱讀體驗優先。因此後續不可把全量 TOC 預載本身視為 bug，應改為「保留全量 TOC，但避免 full-size page buffer/base64 洩漏；確保旋轉／翻轉／DIP 可重新解壓重繪」。
- Comic reader review（2026-05-12 22:39:54）：仍有問題。重點風險為 streaming path 未設定 `archiveEntries`，導致已釋放 blob URL 後旋轉／翻轉／影像處理無法重新解壓已載入頁；streaming path 的 `generateAllThumbs()` 會逐頁解壓全部 ZIP 內容，抵消 lazy streaming；TOC 目前預載全頁 DOM 並保留所有縮圖 data URL，對大本 CBZ 仍有記憶體／網路壓力。
- 預期關鍵模組可能位於 `cps/search*.py`、`cps/admin.py`、前端搜尋 UI 與 Meilisearch 設定相關頁面。
- deep-interview 模式只做需求澄清與規劃，不直接實作。

