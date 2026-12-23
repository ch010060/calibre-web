/* eslint-env es6 */
(function () {
    "use strict";
    const byId = (key) => document.getElementById("rs-" + key);
    const root = document.getElementById("reading-stats");
    const payload = JSON.parse(byId("data").textContent);
    const tr = (tw, en) => root.dataset.zh === "1" ? tw : en;
    const choices = {period: "30", view: "trend", rank: "active_ms", split: "devices",
        rhythm: "week", unit: "active_ms", interest: "authors"};
    const colors = ["#ffcb68", "#6bd3bf", "#ac9af7", "#83bafb", "#ff98a1"];
    const number = (n) => n.toLocaleString("en-US");
    const compactMinutes = (ms) => ms && ms < 60000 ? "<1" : Math.floor(ms / 60000);
    const time = (ms) => {
        const minutes = Math.floor(ms / 60000);
        if (!minutes) return number(ms / 1000) + tr(" 秒", " s");
        if (minutes < 10) return minutes + tr(" 分 ", " min ") + Math.floor((ms % 60000) / 1000) + tr(" 秒", " s");
        const hours = Math.floor(minutes / 60);
        return (hours ? hours + tr(" 小時 ", " h ") : "") + (minutes % 60) + tr(" 分", " min");
    };
    const value = (key, n) => key === "active_ms" ? time(n) : number(n) + ({
        views: tr(" 頁", " pages"), books: tr(" 本", " books")
    }[key] || tr(" 次", " times"));
    const none = tr("這段期間尚無紀錄", "No records for this period");
    const iso = (ts) => new Date(ts).toISOString().slice(0, 10);
    const short = (date) => date.slice(5).replace("-", "/");
    const dayMs = 86400000;
    const weekdays = tr("一 二 三 四 五 六 日", "Mo Tu We Th Fr Sa Su").split(" ");
    const weekday = (date) => (new Date(date).getUTCDay() + 6) % 7;
    const sum = (rows, metric) => rows.reduce((total, row) => total + row[metric], 0);
    let stats = payload.stats;
    let selected, days, books;
    let offset = 0;

    function add(parent, tag, text, css) {
        const el = document.createElement(tag);
        if (css) el.className = css;
        if (text !== null) el.textContent = text;
        parent.append(el);
        return el;
    }

    function periodRange(period, delta) {
        // Use date-only UTC arithmetic on Taipei dates supplied by the server.
        const now = new Date(payload.today);
        let first, last;
        if (period === "month" || period === "year") {
            const month = period === "month";
            const y = now.getUTCFullYear() + (month ? 0 : delta);
            const m = month ? now.getUTCMonth() + delta : 0;
            first = Date.UTC(y, m, 1);
            last = Date.UTC(y, m + (month ? 1 : 12), 0);
        } else {
            last = now.getTime() + (delta * Number(period) * dayMs);
            first = last - ((Number(period) - 1) * dayMs);
        }
        return [iso(first), iso(Math.min(last, now.getTime()))];
    }

    function toggle(name, next) {
        choices[name] = next;
        for (const button of root.querySelectorAll("[data-" + name + "]")) {
            button.setAttribute("aria-pressed", button.dataset[name] === next);
        }
    }

    function renderOverview() {
        const period = stats.period;
        byId("range").textContent = period.from.replace(/-/g, "/") + " – " + period.to.replace(/-/g, "/");
        byId("next").disabled = offset === 0;
        byId("prev").disabled = period.from <= "1970-01-01";
        byId("time").replaceChildren();
        for (const part of time(stats.active_ms).split(" ")) {
            add(byId("time"), /^[\d,.]+$/.test(part) ? "b" : "small", part);
        }
        byId("average").textContent = tr("閱讀日平均 ", "Per active day ") +
            time(stats.active_ms / (stats.active_days || 1)) + "  ·  " +
            number(stats.unique_pages) + tr(" 個不重複頁面", " distinct pages");
        const counts = byId("counts");
        counts.replaceChildren();
        for (const [label, total] of [
            [tr("有效翻閱頁數", "Page views"), stats.views],
            [tr("閱讀作品", "Books"), stats.books],
            [tr("閱讀天數", "Active days"), stats.active_days],
            [tr("完讀", "Finishes"), stats.completions],
            [tr("重讀", "Rereads"), stats.rereads],
            [tr("重訪", "Revisits"), stats.revisits]
        ]) {
            const cell = add(counts, "div");
            add(cell, "dt", label);
            add(cell, "dd", number(total));
        }
        byId("empty").hidden = stats.books !== 0;
    }

    function workList(container, items, key) {
        container.replaceChildren();
        if (key === "favorites") add(container, "p", tr("依期間翻閱次數排列目前收藏，最多 6 頁", "Up to 6 saved pages by views in this period"));
        if (!items.length) {
            add(container, "p", key === "favorites" ? tr("尚未收藏頁面", "No saved pages") : none);
            return;
        }
        for (const item of items) {
            const row = add(container, "a", null, "rs-work");
            row.href = item.url;
            if (item.cover) {
                const img = add(row, "img");
                img.loading = "lazy";
                img.alt = "";
                img.src = item.cover;
            }
            const name = add(row, "div");
            add(name, "strong", item.title);
            add(name, "small", key === "favorites" ? number(item.views) + tr(" 次翻閱", " views") : value("views", item.views));
            add(row, "b", key === "favorites" ? tr("第 ", "p. ") + item.page + tr(" 頁", "") : value(key, item[key]));
        }
    }

    function ranking() {
        const key = choices.rank;
        const list = key === "favorites" ? stats.favorites :
            stats.works.filter((w) => w[key] > 0).sort((a, b) => b[key] - a[key]).slice(0, 10);
        workList(byId("ranking"), list, key);
    }

    function chooseDay(index) {
        selected = index;
        const row = days[index];
        byId("back").disabled = index === 0;
        byId("ahead").disabled = index === days.length - 1;
        const key = byId("metric").value;
        const metrics = [...new Set([key, "active_ms", "views", "books"])];
        byId("selection").textContent = short(row.date) + "　" + metrics.map((m) => value(m, row[m])).join(" · ");
        for (const btn of byId("plot").querySelectorAll("button")) {
            btn.setAttribute("aria-pressed", Number(btn.dataset.day) === index);
        }
        if (choices.view === "calendar") {
            workList(byId("day-list"), row.works.map((work) => ({...books.get(work.id), ...work})), "active_ms");
        }
    }

    function plot() {
        const chart = byId("plot");
        const calendar = choices.view === "calendar";
        byId("habits").hidden = calendar;
        byId("day").hidden = !calendar;
        const key = byId("metric").value;
        const month = days[selected].date.slice(0, 7);
        const visible = days.filter((d) => choices.period !== "year" || d.date.startsWith(month));
        const peak = Math.max(0, ...visible.map((d) => d[key]));
        const months = byId("months");
        months.hidden = choices.period !== "year";
        months.replaceChildren();
        if (!months.hidden) {
            for (const yymm of new Set(days.map((d) => d.date.slice(0, 7)))) {
                const monthly = days.filter((d) => d.date.startsWith(yymm));
                const monthButton = add(months, "button", Number(yymm.slice(-2)) + tr(" 月", ""));
                monthButton.type = "button";
                monthButton.setAttribute("aria-pressed", month === yymm);
                monthButton.dataset.month = yymm;
                add(monthButton, "small", time(sum(monthly, "active_ms")));
            }
        }
        chart.replaceChildren();
        chart.className = calendar ? "rs-calendar" : "rs-bars";
        if (calendar) {
            for (const label of weekdays) add(chart, "small", label);
        }
        visible.forEach((d, i) => {
            const btn = add(chart, "button");
            btn.type = "button";
            btn.dataset.day = days.indexOf(d);
            const amount = d[key];
            btn.title = d.date + " · " + value(key, amount);
            btn.setAttribute("aria-label", btn.title);
            if (calendar) {
                if (!i) btn.style.gridColumnStart = weekday(d.date) + 1;
                btn.className = "rs-level-" + Math.ceil(4 * amount / (peak || 1));
                add(btn, "span", !i || d.date.endsWith("01") ? short(d.date) : Number(d.date.slice(-2)));
                add(btn, "small", key === "active_ms" ? compactMinutes(amount) + tr(" 分", "m") : number(amount));
            } else {
                const bar = add(btn, "i");
                bar.style.height = (100 * amount / (peak || 1)) + "%";
                if (peak && visible.findIndex((item) => item[key] === peak) === i) add(btn, "b", value(key, peak));
                if (i % (visible.length <= 7 ? 1 : 6) === 0) add(btn, "span", short(d.date));
            }
        });
        chooseDay(selected);
    }

    function habits() {
        const target = byId("ring");
        target.replaceChildren();
        const rows = stats[choices.split].filter((r) => r.active_ms > 0).sort((a, b) => b.active_ms - a.active_ms);
        const total = sum(rows, "active_ms");
        if (!total) {
            add(target, "p", none);
            return;
        }
        let used = 0;
        const wheel = add(target, "div", null, "rs-wheel");
        wheel.setAttribute("aria-hidden", "true");
        const legend = add(target, "div");
        const arcs = rows.map((row, i) => {
            const begin = used;
            used += row.active_ms / total * 100;
            const percent = (Math.round(used) - Math.round(begin)) + "%";
            if (!i) {
                add(wheel, "b", percent);
                add(wheel, "small", row.name);
            }
            const item = add(legend, "div", null, "rs-key");
            const color = colors[i % colors.length];
            add(item, "i").style.backgroundColor = color;
            add(item, "span", row.name);
            add(item, "b", percent);
            add(item, "small", time(row.active_ms));
            return color + " " + begin + "% " + used + "%";
        });
        wheel.style.backgroundImage = "conic-gradient(" + arcs.join(",") + ")";
    }

    function breakdown(container, rows, key) {
        container.replaceChildren();
        const high = Math.max(...rows.map((row) => row[key]));
        if (!high) {
            add(container, "p", none);
            return;
        }
        for (const row of rows) {
            const line = add(container, "div", null, "rs-line");
            add(line, "span", row.name);
            const track = add(line, "div");
            add(track, "i").style.width = (row[key] / high * 100) + "%";
            add(line, "small", value(key, row[key]));
        }
    }

    function distribution() {
        for (const field of ["types", "lengths"]) {
            breakdown(byId(field), stats[field], choices.unit);
        }
    }

    function interest() {
        breakdown(byId("interests"), stats[choices.interest], "active_ms");
    }

    function rhythm() {
        const container = byId("rhythm");
        container.replaceChildren();
        const week = choices.rhythm === "week";
        const totals = Array(week ? 7 : 24).fill(0);
        if (week) {
            for (const day of days) totals[weekday(day.date)] += day.active_ms;
        } else {
            for (const hour of stats.hours) totals[Number(hour.name)] = hour.active_ms;
        }
        const max = Math.max(...totals);
        if (!max) {
            add(container, "p", none);
            return;
        }
        const bars = add(container, "div", null, "rs-bars");
        totals.forEach((ms, i) => {
            const col = add(bars, "div");
            const name = week ? tr("週", "") + weekdays[i] : i + ":00";
            col.title = name + " · " + time(ms);
            add(col, "span", col.title, "sr-only");
            add(col, "i").style.height = (100 * ms / max) + "%";
            if (ms && (week || ms === max)) add(col, "b", compactMinutes(ms));
            if (week || !(i % 4)) add(col, "span", name);
        });
        add(container, "p", tr("期間累計分鐘數 · 台灣時間", "Total minutes · Taipei time"));
    }

    function render() {
        const daily = new Map(stats.daily.map((row) => [row.date, row]));
        days = [];
        for (let ts = Date.parse(stats.period.from); ts <= Date.parse(stats.period.to); ts += dayMs) {
            const date = iso(ts);
            days.push(daily.get(date) || {date, "active_ms": 0, views: 0, books: 0, completions: 0, rereads: 0, works: []});
        }
        selected = days.length - 1;
        books = new Map(stats.works.map((work) => [work.id, work]));
        renderOverview();
        plot();
        habits();
        ranking();
        distribution();
        interest();
        rhythm();
    }

    function reportError() {
        const alert = byId("error");
        alert.hidden = false;
        alert.textContent = tr("無法更新，請重新整理後再試。", "Update failed. Reload the page and try again.");
    }

    async function request(url, options) {
        byId("error").hidden = true;
        const response = await fetch(url, {cache: "no-store", redirect: "error", ...options});
        if (!response.ok) throw new Error("Update failed");
        return response.json();
    }

    async function changePeriod(period, delta) {
        if (root.hasAttribute("aria-busy")) return;
        const range = periodRange(period, delta);
        const url = new URL(payload.statsUrl, location.href);
        url.searchParams.set("from", range[0]);
        url.searchParams.set("to", range[1]);
        root.setAttribute("aria-busy", "true");
        try {
            stats = await request(url);
            offset = delta;
            toggle("period", period);
            render();
        } catch {
            reportError();
        } finally {
            root.removeAttribute("aria-busy");
        }
    }

    function move(step) {
        const next = selected + step;
        if (!days[next]) return;
        if (choices.period === "year" && days[next].date.slice(0, 7) !== days[selected].date.slice(0, 7)) {
            selected = next;
            plot();
        } else {
            chooseDay(next);
        }
    }

    const handlers = {view: plot, rank: ranking, split: habits, rhythm, unit: distribution, interest};
    root.addEventListener("click", (event) => {
        const button = event.target.closest("button");
        if (!button) return;
        const data = button.dataset;
        if (data.period) return changePeriod(data.period, 0);
        if (data.day) return chooseDay(Number(data.day));
        if (data.month) {
            selected = days.findIndex((day) => day.date.startsWith(data.month));
            plot();
            byId("months").querySelector("[aria-pressed=true]").focus({preventScroll: true});
            return;
        }
        for (const key of Object.keys(handlers)) {
            if (data[key]) {
                toggle(key, data[key]);
                handlers[key]();
            }
        }
    });
    byId("prev").onclick = () => changePeriod(choices.period, offset - 1);
    byId("next").onclick = () => changePeriod(choices.period, offset + 1);
    byId("back").onclick = () => move(-1);
    byId("ahead").onclick = () => move(1);
    byId("metric").onchange = plot;

    function save(key, flag) {
        const body = new URLSearchParams();
        body.set("account", payload.account);
        body.set("csrf_token", root.dataset.csrf);
        body.set(key, flag ? "1" : "0");
        return request(payload.settingsUrl, {method: "POST", body});
    }

    const enabled = byId("enabled");
    enabled.onchange = async () => {
        enabled.disabled = true;
        try {
            payload.enabled = (await save("enabled", enabled.checked)).enabled;
        } catch {
            reportError();
        } finally {
            enabled.disabled = false;
            enabled.checked = payload.enabled;
            byId("paused").hidden = payload.enabled;
        }
    };
    const tips = [
        [tr("你的閱讀摘要", "Your reading summary"), tr("選擇近 7 天、30 天或月與年回顧。翻閱頁數包含重看，跨裝置重疊時間只算一次。", "Choose the last 7 or 30 days, month or year. Page views include repeats. Time shared by devices counts once.")],
        [tr("回到某一天", "Go back to a day"), tr("切到日曆並點選日期，查看當天的作品。年回顧也可以切換月份。", "Open Calendar and pick a date to see its books. In Yearly, pick a month first.")],
        [tr("掌握閱讀喜好", "Discover your habits"), tr("依時間、作品數或頁數比較篇幅與類型。關閉「記錄閱讀活動」即可暫停這個帳號的新統計。", "Compare type and length by time, books or views. Turn off tracking to pause new statistics for your account.")]
    ];
    let step = 0;
    const guide = byId("guide");
    function showTip(index) {
        step = index;
        byId("step").textContent = (index + 1) + " / " + tips.length;
        byId("tip").textContent = tips[index][0];
        byId("explain").textContent = tips[index][1];
        byId("return").disabled = index === 0;
        byId("forward").textContent = index < tips.length - 1 ? tr("下一步", "Next") : tr("完成", "Done");
        if (!guide.open) guide.showModal();
        byId("forward").focus();
    }
    byId("help").onclick = () => showTip(0);
    byId("skip").onclick = () => guide.close();
    byId("return").onclick = () => showTip(step - 1);
    byId("forward").onclick = () => step === tips.length - 1 ? guide.close() : showTip(step + 1);
    guide.onclose = async () => {
        if (!payload.guided) {
            try {
                payload.guided = (await save("guided", true)).guided;
            } catch {
                reportError();
            }
        }
    };
    byId("paused").hidden = payload.enabled;
    render();
    if (!payload.guided) showTip(0);
})();
