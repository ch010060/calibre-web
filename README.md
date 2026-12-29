# Calibre-Web 漫畫書庫

**用 Calibre 整理藏書，在瀏覽器找書、看圖、接著讀。** 這個分支以漫畫、畫集和跨裝置閱讀為主，提供繁體中文介面、逐頁畫廊、作者追蹤與書庫維護工具。

A self-hosted Calibre-Web fork for comics and art books, with a page gallery, a browser reader, creator updates and library maintenance tools.

[個人書庫](#個人書庫) · [找書與篩選](#找書與篩選) · [畫廊與閱讀器](#畫廊與閱讀器) · [作者與新作](#作者與新作) · [管理中心](#管理中心) · [本機啟動](#本機啟動) · [開發與測試](#開發與測試)

![首頁依最近閱讀順序顯示五本作品、頁碼、進度和續讀按鈕](docs/screenshots/home.jpg)

> 圖中使用虛構書名、作者、封面、內頁和管理紀錄。截圖來自本分支的實際模板與瀏覽器介面，手機畫面以窄版視窗擷取。

## 個人書庫

在首頁選「從第 14 頁繼續」，就能從上次停下的地方打開《潮汐觀測所》。也可以先進入「所有書籍」，按閱讀狀態、評分或語言縮小範圍，再切換網格或清單。

![桌面書庫的排序、閱讀狀態與每列本數](docs/screenshots/library.jpg)

## 找書與篩選

記得書名時用關鍵字搜尋。只記得畫面時，在已設定智慧搜尋的書庫輸入「海岸與星空」，再選「旅行」標籤和中文。常用條件可存成智慧書架。

| 智慧搜尋與關鍵字搜尋 | 在結果內篩選 |
| --- | --- |
| ![智慧搜尋結果依關聯性排列](docs/screenshots/search.jpg) | ![按作者、社團、頁數和標籤篩選](docs/screenshots/refine.jpg) |

<details>
<summary>手機上的首頁、書庫與搜尋</summary>

<p>
  <img src="docs/screenshots/home-mobile.jpg" alt="手機首頁的繼續閱讀與推薦作品" width="31%">
  <img src="docs/screenshots/library-mobile.jpg" alt="手機書庫與閱讀篩選" width="31%">
  <img src="docs/screenshots/search-mobile.jpg" alt="手機智慧搜尋與密集網格" width="31%">
</p>

</details>

## 畫廊與閱讀器

畫廊把書目、閱讀進度、下載和標籤放在縮圖上方。可以直接點選內頁、只看已收藏的頁面，或跳到目前進度。右側的「作品探索」可依作者、原作或題材找下一本，窄螢幕會把它移到頁面下方。

![畫廊中的書目、全部標籤、作品探索和可定位的內頁縮圖](docs/screenshots/gallery.jpg)

閱讀器可切換單頁與雙頁、調整閱讀方向、長按局部放大，或從跳頁面板選取縮圖。離開後再返回書庫，能回到原本選書的位置。

| 雙頁閱讀 | 跳頁與收藏 |
| --- | --- |
| ![雙頁閱讀與下方進度控制](docs/screenshots/reader.jpg) | ![從縮圖跳頁或選取已收藏的頁面](docs/screenshots/reader-jump.jpg) |

<p>
  <img src="docs/screenshots/gallery-mobile.jpg" alt="手機畫廊的標籤與下載按鈕" width="31%">
  <img src="docs/screenshots/reader-mobile.jpg" alt="手機單頁閱讀" width="31%">
  <img src="docs/screenshots/reader-mobile-jump.jpg" alt="手機跳頁面板" width="31%">
</p>

## 作者與新作

用筆名、別名或社團名稱搜尋，從作者頁查看館藏與外部連結。收藏後，打開「新作動態」就能看到追蹤對象最近加入這座書庫的作品。不同作者即使同屬一個社團，也可以各自追蹤。

| 作者與館藏 | 新作動態 |
| --- | --- |
| ![作者全景背景、來源連結與作品書架](docs/screenshots/creator.jpg) | ![收藏作者的新入庫作品和追蹤清單](docs/screenshots/follows.jpg) |

<details>
<summary>手機上的作者頁與新作動態</summary>

<p>
  <img src="docs/screenshots/creator-mobile.jpg" alt="手機作者頁" width="36%">
  <img src="docs/screenshots/follows-mobile.jpg" alt="手機新作動態" width="36%">
</p>

</details>

## 管理中心

管理員可以從總覽查看服務、磁碟空間和近期工作，再從每日維護的時間軸找出耗時或失敗的階段。下圖分別示範正常狀態及部分工作失敗的情境。

| 服務與備份概況 | 每日維護與耗時 |
| --- | --- |
| ![管理中心的服務健康、容量、排程和備份](docs/screenshots/dashboard.jpg) | ![每日維護分段耗時、趨勢與異常事件](docs/screenshots/maintenance.jpg) |

### 新書驗收與個別重試

展開一本書就能核對原始檔、頁數、容量、縮圖、搜尋索引與已啟用的 AI 處理結果。遇到失敗時，先看受影響的書和階段，再選擇單本或單項重試。標示「下次維護」的操作會排入後續工作。

| 逐本驗收 | 確認重試範圍 |
| --- | --- |
| ![新書批次內一筆縮圖缺漏的驗收明細](docs/screenshots/check.jpg) | ![只重試作者橫幅的確認視窗](docs/screenshots/retry.jpg) |

### 作者素材審核

在審核佇列選取作者，對照來源、別名和館藏，再決定確認、否決或略過。管理員也可以調整作者關聯與素材，保留人工處理紀錄。

![作者素材管理的待審清單與個別頭像、來源、作品對照](docs/screenshots/review.jpg)

<details>
<summary>手機管理中心、維護、驗收、重試與頭像審核</summary>

<p>
  <img src="docs/screenshots/dashboard-mobile.jpg" alt="手機管理總覽" width="31%">
  <img src="docs/screenshots/maintenance-mobile.jpg" alt="手機每日維護" width="31%">
  <img src="docs/screenshots/check-mobile.jpg" alt="手機單本驗收" width="31%">
</p>
<p>
  <img src="docs/screenshots/retry-mobile.jpg" alt="手機個別重試" width="31%">
  <img src="docs/screenshots/review-mobile.jpg" alt="手機作者素材審核" width="31%">
</p>

</details>

## 本機啟動

此儲存庫的預設分支為 `comics-ai-experiment`。要使用上圖中的功能，請從本分支原始碼啟動。上游的 PyPI 套件與容器映像有各自的發布版本。

### 1. 準備書庫與環境

使用 [Calibre](https://calibre-ebook.com/download) 建立書庫。第一次試用建議先放入幾本測試書，確認書庫根目錄內有 `metadata.db`。以下以 Git、Conda 和 Python 3.10 為例。

```sh
git clone --branch comics-ai-experiment https://github.com/ch010060/calibre-web.git
cd calibre-web
conda create -n calibre-web python=3.10 pip
conda activate calibre-web
python -m pip install -r requirements.txt
python -m pip check
```

[相依套件清單](requirements.txt) 包含影像處理與放大套件。部分平台需要原生編譯工具、影像函式庫或相容的 PyTorch 與 torchvision 組合。模型權重需另行準備。

### 2. 連上本機服務

```sh
python cps.py -i 127.0.0.1
```

1. 在同一台機器開啟 [http://127.0.0.1:8083](http://127.0.0.1:8083)。
2. 全新安裝以 `admin` 及 [初始密碼](cps/constants.py#L135) 登入，立即更改密碼。已有設定資料庫時，使用原有帳號。
3. 選擇包含 `metadata.db` 的書庫目錄，儲存後確認書目和封面。打開一本 CBZ，測試畫廊、翻頁和續讀。

預設連接埠為 `8083`，可用 `CALIBRE_PORT` 指定其他連接埠。`-i 127.0.0.1` 僅接受本機連線。如需從其他裝置使用，請先設定帳號權限、網路存取限制與 HTTPS。

### 3. 依需求加入服務

| 功能 | 需要的設定 |
| --- | --- |
| 搜尋索引與智慧搜尋 | 設定 Meilisearch 並建立索引。需要語意查詢時再設定向量服務。 |
| CBZ 內頁標籤 | 依 [離線標籤指南](scripts/local_tags.md) 準備獨立的 Python 3.11 以上環境、ONNX Runtime 與模型。 |
| 閱讀器去網點 | 已隨附 WebAssembly 檔案。只有重建核心時需要 [編譯工具](scripts/halftone/README.md)。 |
| 自動維護 | 依主機設定維護工作與執行時間。截圖中的時段與統計是示範值，啟動網站不會替主機安裝這些外部排程。 |

### 書庫與備份

- **Calibre 書庫**包含 `metadata.db`、原書及封面。請完整備份書庫目錄。
- **Calibre-Web** 使用 `app.db` 保存帳號與網站設定，可透過 `-p` 指定檔案位置。多個實例應各自使用獨立的設定。
- **作者資料**另有素材庫與人工編輯紀錄。還原前先預覽備份範圍，停用其他寫入工作並核對書庫。詳見 [作者資料備份與復原](scripts/creator_backups.md)。

## 開發與測試

快速檢查使用 Python 3.10 和 Node.js 24，涵蓋語法、JavaScript 測試及不需安裝應用程式套件的 Python 測試。

```sh
python scripts/regression.py quick
```

完整回歸請另建測試環境，安裝 Google Chrome，依 [回歸測試指南](test/REGRESSION.md) 安裝測試套件與 WebKit。測試使用合成書庫。提交問題時請使用虛構資料重現，避免附上私人書庫、設定資料庫或登入資訊。

[本分支的 Pull Requests](https://github.com/ch010060/calibre-web/pulls) · [持續整合](https://github.com/ch010060/calibre-web/actions) · [上游貢獻指南](CONTRIBUTING.md) · [上游安全性回報](SECURITY.md)

## 專案來源與授權

本分支從 [OlivierMaire/calibre-web](https://github.com/OlivierMaire/calibre-web) 分出，源自 [Calibre-Web](https://github.com/janeczku/calibre-web) 和 [library](https://github.com/mutschler/calibreserver)，沿用 [GNU GPL v3 授權](LICENSE)。一般功能可參考 [上游 Wiki](https://github.com/janeczku/calibre-web/wiki)。
