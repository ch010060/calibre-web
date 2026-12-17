/* eslint-env es6 */
(function () {
    "use strict";

    const search = window.advancedSearch;
    if (!window.CalibreTour || !search || !search.personal) return;
    const t = (tw, en) => search.tw ? tw : en;
    const find = (selector) => document.querySelector(".as-page " + selector);

    function steps() {
        // Resetting filters or saving a preset recreates the save button.
        const shelf = find("[data-smart-form]");
        return [
            {
                get target() {
                    // Re-evaluate after rotation when the full grid no longer fits.
                    return find(matchMedia("(max-height: 440px)").matches ? "#bookAuthor" : ".as-basic");
                },
                title: t("組合搜尋條件", "Combine filters"),
                text: t("試試輸入作者，再選「未讀」。展開「更多條件」還能限定語言、日期和評分。",
                    "Try an author and select Unread. Open More filters to narrow by language, date or rating.")
            },
            {
                target: find(".as-searchbar"),
                title: t("找出想要的標籤", "Find tags"),
                text: t("輸入標籤名稱或選下方分類。預設依書籍數量由多到少排列，也能改按名稱排序。",
                    "Type a tag or choose a category below. Tags with more books appear first. You can also sort by name.")
            },
            {
                target: find(".as-mode"),
                title: t("指定包含或排除", "Include or exclude"),
                text: t("先選模式，再點標籤。書籍必須符合所有「包含」標籤，符合任一「排除」標籤就會被排除。",
                    "Choose a mode, then pick tags. Books must have every included tag and none of the excluded tags.")
            },
            {
                target: find("#as-manage"),
                title: t("釘選常用標籤", "Pin your favorites"),
                text: t("在這裡釘選標籤、調整順序。同一個帳號在手機、平板和電腦都能使用這份清單。",
                    "Pin and reorder tags here. Your list follows your account across devices.")
            },
            {
                target: find("#as-filter"),
                title: t("隱藏不常用的標籤", "Hide unwanted tags"),
                text: t("輸入「翻譯」就能隱藏「吹雪翻譯」等含有這個詞的標籤，簡繁體都適用。只隱藏選項，不排除書籍。",
                    "Hide tags by part of their name, including Traditional and Simplified Chinese variants. Books stay in the results.")
            },
            {
                target: find("#as-presets .ap-save"),
                title: t("查看符合數量，儲存組合", "Check matches and save"),
                text: t("符合的書籍數量會隨條件更新。按「儲存目前條件」就能下次再用。",
                    "The match count updates as you change filters. Save current filters to reuse them later.") +
                    (shelf ? t("也能存成自動更新的智慧書架。", " You can also save a smart shelf that updates automatically.") : "")
            }
        ].filter((item) => item.target && item.target.getClientRects().length);
    }

    const button = find("#as-tour-help");
    window.CalibreTour.mount({
        kind: "advanced",
        button,
        steps,
        onClose: () => button.scrollIntoView({block: "center", inline: "nearest", behavior: "instant"}),
        invite: {
            element: find("#as-tour-invite"),
            start: find("#as-tour-start"),
            dismiss: find("#as-tour-dismiss")
        }
    });
}());
