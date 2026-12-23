/* eslint-env es6 */
(function () {
    "use strict";

    const button = document.getElementById("home-tour-help");
    const search = document.querySelector("#library-nav form[role=search]");
    if (!button || !search || !window.CalibreTour) return;
    search.after(button);
    const zh = document.getElementById("operation-tour").dataset.zh === "1";
    const t = (cn, en) => zh ? cn : en;
    const ai = search.querySelector("[name=ai]").value === "1";
    const install = document.querySelector("#operation-tour .ot-install");
    if (install && location.protocol === "https:" && window.top === window &&
        (/iPad|iPhone|iPod/.test(navigator.userAgent) ||
         ((navigator.platform === "MacIntel" || /Macintosh/.test(navigator.userAgent)) && navigator.maxTouchPoints > 1))) {
        install.hidden = false;
    }

    function steps() {
        const find = (selector) => document.querySelector("#ph-content " + selector);
        const reading = find("[data-kind=reading] article");
        const first = reading || find("[data-kind=added] article");
        const result = [];
        if (first) {
            result.push({
                target: first,
                title: reading ? t("從上次讀到的地方繼續", "Pick up where you left off") : t("看看最近入庫的書", "Explore recent arrivals"),
                text: reading ? t("點封面繼續閱讀，書名下方會顯示進度。", "Select a cover to resume. Progress appears below the title.") :
                    t("點封面查看書籍介紹和閱讀選項。", "Select a cover for book details and reading options.")
            });
        }
        result.push({
            target: search.querySelector(".form-group"),
            title: t("找一本想看的書", "Find a book"),
            text: t("搜尋書名、作者或標籤。", "Search by title, author or tag.") +
                (ai ? t("也可以直接描述想看的故事。", " Or describe a story you’d like to read.") : "") +
                t("要搭配多個條件，請用「進階搜尋」。", " Combine filters in Advanced Search.")
        });
        if (search.dataset.history) {
            const touch = matchMedia("(pointer: coarse)").matches;
            result.push({
                target: search.querySelector(".form-group"),
                example: "history",
                title: t("預覽與管理最近搜尋", "Preview recent searches"),
                text: t("點空白搜尋框查看紀錄。", "Select the empty search box. ") +
                    (touch ? t("點下箭頭預覽封面，", "Tap the down arrow for covers. ") :
                        t("滑鼠停在紀錄上可預覽封面，", "Hover over a search to preview covers. ")) +
                    t("點文字重新搜尋。「×」移除單筆，「清除全部」需再按一次確認。",
                        "Select the text to search again. × removes one entry. Select Clear all twice to confirm.")
            });
        }
        result.push({
            target: find(".ph-count"),
            title: t("每列要放幾本？", "Adjust books per row"),
            text: t("減少本數可以看清封面，增加本數方便一次瀏覽更多書。選好後點「套用」。",
                "Choose fewer books for bigger covers, or more to browse faster. Then select Apply.")
        }, {
            target: find(".ph-settings"),
            title: t("排出自己的首頁", "Customize home"),
            text: t("調整書架順序、隱藏不常看的區塊，也能加入個人書架。",
                "Reorder shelves, hide sections or add a personal shelf.")
        }, {
            get target() {
                // The account menu moves when a tablet rotates or the window narrows.
                const mobile = document.querySelector("#library-nav .navbar-toggle");
                if (mobile && mobile.getClientRects().length) return mobile;
                return document.querySelector("#library-nav .profileDrop") || first || button;
            },
            example: "languages",
            title: t("從封面辨認書籍語言", "Spot a book’s language"),
            text: t("亮黃代表中文，淺藍代表日文。預設只標中文。點頭像進入個人設定，在「書籍語言標示」選擇要顯示的語言。",
                "Yellow marks Chinese and blue marks Japanese. Only Chinese is on by default. Open your profile from the account menu and choose Book language badges.")
        }, {
            target: button,
            title: t("想複習，點這裡", "Replay this tour"),
            text: t("點問號可以重看首頁教學。開啟漫畫後，閱讀器也有自己的操作教學。",
                "Use this button to replay the tour. The comic reader has its own tips.")
        });
        return result.filter((item) => item.target && item.target.getClientRects().length);
    }

    window.CalibreTour.mount({kind: "home", button, steps, onStep() {
        if (install) install.open = false;
    }});
}());
