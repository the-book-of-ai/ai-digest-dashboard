(function () {
  "use strict";

  var TZ = "America/Los_Angeles";
  var THEME_KEY = "ai-digest-theme";
  var PAGE_SIZE = 60;
  var dashboard = document.getElementById("dashboard");
  if (!dashboard) return;

  // Move the appearance buttons into the masthead, as the template does.
  var masthead = document.querySelector(".masthead");
  var mastheadInner = masthead && masthead.querySelector(".masthead__inner-wrap");
  var appearance = dashboard.querySelector(".dashboard-appearance");
  if (mastheadInner && appearance) {
    masthead.classList.add("masthead--dashboard");
    mastheadInner.append(appearance);
  }

  var el = {
    kicker: document.getElementById("day-kicker"),
    date: document.getElementById("current-date"),
    prev: document.getElementById("prev-day"),
    today: document.getElementById("today-day"),
    next: document.getElementById("next-day"),
    jump: document.getElementById("day-jump"),
    form: document.getElementById("dashboard-search"),
    query: document.getElementById("search-query"),
    all: document.getElementById("search-all"),
    clear: document.getElementById("search-clear"),
    summary: document.getElementById("day-summary"),
    grid: document.getElementById("item-grid"),
    message: document.getElementById("dashboard-message"),
    updated: document.getElementById("updated-at"),
    health: document.getElementById("source-health"),
    healthSummary: document.getElementById("source-summary"),
    healthList: document.getElementById("source-list"),
  };

  var indexData = null;
  var searchData = null;
  var digestData = null;
  var currentDate = null;
  var searchAll = false;
  var dayItems = null;
  var dayItemsDate = null;
  var dayLoadToken = 0;
  var requestToken = 0;
  var shown = PAGE_SIZE;
  var debounce = null;

  function siteRoot() {
    var raw = dashboard.getAttribute("data-baseurl") || "";
    if (!raw || raw === "/") return "";
    return raw.replace(/\/$/, "");
  }

  function dataUrl(path) {
    return siteRoot() + "/assets/data/" + path;
  }

  function fetchJSON(path) {
    return fetch(dataUrl(path), { cache: "no-cache" }).then(function (response) {
      if (!response.ok) {
        var error = new Error("HTTP " + response.status);
        error.status = response.status;
        throw error;
      }
      return response.json();
    });
  }

  // ---- dates (all America/Los_Angeles) ------------------------------------

  function todayISO() {
    var parts = new Intl.DateTimeFormat("en-US", {
      timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit",
    }).formatToParts(new Date());
    var bag = {};
    parts.forEach(function (part) { bag[part.type] = part.value; });
    return bag.year + "-" + bag.month + "-" + bag.day;
  }

  function isISODate(value) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
    var p = value.split("-").map(Number);
    var utc = new Date(Date.UTC(p[0], p[1] - 1, p[2]));
    return utc.getUTCFullYear() === p[0] && utc.getUTCMonth() === p[1] - 1 && utc.getUTCDate() === p[2];
  }

  function addDays(isoDate, delta) {
    var p = isoDate.split("-").map(Number);
    var utc = new Date(Date.UTC(p[0], p[1] - 1, p[2] + delta));
    return utc.getUTCFullYear() + "-" + String(utc.getUTCMonth() + 1).padStart(2, "0") +
      "-" + String(utc.getUTCDate()).padStart(2, "0");
  }

  function formatLong(isoDate) {
    var p = isoDate.split("-").map(Number);
    return new Intl.DateTimeFormat("en-US", {
      timeZone: TZ, weekday: "long", year: "numeric", month: "long", day: "numeric",
    }).format(new Date(Date.UTC(p[0], p[1] - 1, p[2], 20)));
  }

  function formatTime(iso) {
    var date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "";
    return new Intl.DateTimeFormat("en-US", {
      timeZone: TZ, hour: "numeric", minute: "2-digit", timeZoneName: "short",
    }).format(date);
  }

  function formatStamp(iso) {
    var date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "";
    return new Intl.DateTimeFormat("en-US", {
      timeZone: TZ, year: "numeric", month: "short", day: "numeric",
      hour: "numeric", minute: "2-digit", timeZoneName: "short",
    }).format(date);
  }

  function navDays() {
    var today = todayISO();
    var set = {};
    ((indexData && indexData.days) || []).forEach(function (day) {
      if (isISODate(day)) set[day] = true;
    });
    set[today] = true;
    set[addDays(today, -1)] = true;
    return Object.keys(set).sort().reverse();
  }

  function clampDate(date) {
    var days = navDays();
    if (date > days[0]) return days[0];
    if (date < days[days.length - 1]) return days[days.length - 1];
    return date;
  }

  function kickerFor(date) {
    var today = todayISO();
    if (date === today) return "Today";
    if (date === addDays(today, -1)) return "Yesterday";
    return date > today ? "Upcoming" : "Earlier";
  }

  // ---- DOM helpers --------------------------------------------------------

  function node(tag, className, text) {
    var n = document.createElement(tag);
    if (className) n.className = className;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function safeUrl(value) {
    try {
      var u = new URL(value, window.location.href);
      return u.protocol === "https:" || u.protocol === "http:" ? u.href : "#";
    } catch (e) {
      return "#";
    }
  }

  function setBusy(busy) {
    el.grid.setAttribute("aria-busy", busy ? "true" : "false");
  }

  function showMessage(text, kind) {
    el.message.textContent = "";
    if (!text) return;
    var box = node("div", "notice" + (kind ? " notice--" + kind : ""));
    box.appendChild(node("p", "", text));
    el.message.appendChild(box);
  }

  // ---- cards --------------------------------------------------------------

  function card(item, showDate) {
    var li = node("li", "news-card");
    var link = node("a", "news-card__link");
    link.href = safeUrl(item.url);
    link.rel = "noopener noreferrer";
    link.target = "_blank";

    var body = node("span", "news-card__body");
    var meta = node("span", "news-card__meta");
    meta.appendChild(node("span", "news-card__source", item.source || ""));
    if (item.kind === "podcast") meta.appendChild(node("span", "news-card__badge", "Podcast"));
    body.appendChild(meta);
    body.appendChild(node("h3", "news-card__title", item.title || "(untitled)"));
    if (item.summary) body.appendChild(node("span", "news-card__summary", item.summary));

    var foot = node("span", "news-card__foot");
    var when = showDate && item.date ? item.date + " · " : "";
    var time = item.published ? formatTime(item.published) : "";
    foot.appendChild(node("span", "news-card__time", when + time));
    if (item.themes && item.themes.length) {
      var tags = node("span", "news-card__tags");
      item.themes.forEach(function (t) { tags.appendChild(node("span", "news-card__tag", t)); });
      foot.appendChild(tags);
    }
    body.appendChild(foot);
    link.appendChild(body);
    li.appendChild(link);
    return li;
  }

  function render(items, opts) {
    opts = opts || {};
    el.grid.textContent = "";
    if (!items.length) {
      var empty = node("div", "notice dashboard-empty");
      empty.appendChild(node("p", "", opts.emptyText || "Nothing here."));
      el.grid.appendChild(empty);
      return;
    }
    var list = node("ul", "news-grid");
    items.slice(0, shown).forEach(function (item) { list.appendChild(card(item, opts.showDate)); });
    el.grid.appendChild(list);
    if (items.length > shown) {
      var more = node("button", "btn btn--light-outline dashboard-more",
        "Show more (" + (items.length - shown) + " left)");
      more.type = "button";
      more.addEventListener("click", function () { shown += PAGE_SIZE; refresh(); });
      el.grid.appendChild(more);
    }
  }

  // ---- search state -------------------------------------------------------

  function filters() {
    return {
      q: (el.query.value || "").trim(),
    };
  }

  function searching() {
    return !!filters().q;
  }

  function matches(item, f) {
    if (f.q) {
      var hay = ((item.title || "") + " " + (item.source || "") + " " + (item.summary || "")).toLowerCase();
      var words = f.q.toLowerCase().split(/\s+/).filter(Boolean);
      for (var i = 0; i < words.length; i++) {
        if (hay.indexOf(words[i]) === -1) return false;
      }
    }
    return true;
  }

  function digestItems(date) {
    if (!digestData) return [];
    return digestData.items.filter(function (item) {
      return !date || item.date === date;
    });
  }

  function renderDigest(date) {
    var box = document.getElementById("breaking-news");
    box.textContent = "";
    if (searching()) return;
    var items = digestItems(date);
    if (!items.length) return;
    var header = node("h3", "breaking-news__title", "Breaking news");
    box.appendChild(header);
    var list = node("ul", "breaking-news__list");
    items.forEach(function (item) {
      var li = node("li");
      var a = node("a", "", item.title);
      a.href = safeUrl(item.url);
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      li.appendChild(a);
      li.appendChild(document.createTextNode(" (" + item.date + ")"));
      list.appendChild(li);
    });
    box.appendChild(list);
  }

  function syncUrl() {
    var f = filters();
    var params = new URLSearchParams();
    if (currentDate && currentDate !== todayISO()) params.set("date", currentDate);
    if (f.q) params.set("q", f.q);
    if (searchAll) params.set("scope", "all");
    var qs = params.toString();
    var next = window.location.pathname + (qs ? "?" + qs : "");
    if (next !== window.location.pathname + window.location.search) {
      window.history.replaceState(null, "", next);
    }
  }

  // ---- views --------------------------------------------------------------

  function updateNav() {
    var days = navDays();
    var today = todayISO();
    el.kicker.textContent = searching() ? "Search" : kickerFor(currentDate);
    el.date.textContent = searching() ? (searchAll ? "All stored days" : formatLong(currentDate)) : formatLong(currentDate);
    el.prev.disabled = currentDate <= days[days.length - 1];
    el.next.disabled = currentDate >= days[0];
    el.today.disabled = currentDate === today;
    if (currentDate === today) el.today.setAttribute("aria-current", "date");
    else el.today.removeAttribute("aria-current");
    el.jump.value = currentDate;
    el.clear.hidden = !searching();
    el.all.setAttribute("aria-pressed", searchAll ? "true" : "false");
    renderDigest(currentDate);
  }

  function refresh() {
    updateNav();
    syncUrl();
    if (searching()) return showSearch();
    return showDay(currentDate);
  }

  function showSearch() {
    var f = filters();
    if (searchAll) {
      if (!searchData) {
        el.summary.textContent = "Loading search index…";
        return;
      }
      var items = searchData.items.concat(digestItems(null));
      var hits = items.filter(function (item) { return matches(item, f); });
      el.summary.textContent = hits.length + (hits.length === 1 ? " item" : " items") + " match across all days.";
      showMessage("");
      setBusy(false);
      render(hits, { showDate: true, emptyText: "No items match. Try fewer words or clear the search." });
      return;
    }
    var token = ++dayLoadToken;
    var requestedDate = currentDate;
    var finish = function (items) {
      if (token !== dayLoadToken || !searching() || searchAll || currentDate !== requestedDate) return;
      var hits = items.concat(digestItems(requestedDate)).filter(function (item) { return matches(item, f); });
      el.summary.textContent = hits.length + (hits.length === 1 ? " item" : " items") + " match on " + formatLong(requestedDate) + ".";
      showMessage("");
      setBusy(false);
      render(hits, { showDate: false, emptyText: "No items match on this day. Try fewer words or turn on All." });
    };
    if (dayItemsDate === requestedDate && dayItems) {
      finish(dayItems);
      return;
    }
    el.summary.textContent = "Loading " + formatLong(requestedDate) + "…";
    setBusy(true);
    showMessage("");
    fetchJSON("days/" + requestedDate + ".json").then(function (data) {
      dayItems = data.items;
      dayItemsDate = requestedDate;
      finish(data.items);
    }).catch(function () {
      if (token !== dayLoadToken) return;
      setBusy(false);
      showMessage("Could not load this day for search.", true);
      el.summary.textContent = "Search unavailable.";
    });
  }

  function showDay(date) {
    var token = ++requestToken;
    var dayToken = ++dayLoadToken;
    setBusy(true);
    el.summary.textContent = "Loading…";
    return fetchJSON("days/" + date + ".json").then(function (payload) {
      if (token !== requestToken) return;
      var items = Array.isArray(payload.items) ? payload.items : [];
      dayItems = items;
      dayItemsDate = date;
      el.summary.textContent = items.length + (items.length === 1 ? " item" : " items") +
        " on " + formatLong(date) + ".";
      showMessage("");
      setBusy(false);
      render(items, {
        emptyText: date === todayISO()
          ? "Nothing published yet today. The feeds are checked every hour."
          : "No items stored for this day.",
      });
    }).catch(function (error) {
      if (token !== requestToken) return;
      setBusy(false);
      if (error.status === 404) {
        el.summary.textContent = "0 items on " + formatLong(date) + ".";
        showMessage("");
        render([], {
          emptyText: date === todayISO()
            ? "Nothing published yet today. The feeds are checked every hour."
            : "No items stored for this day.",
        });
      } else {
        el.summary.textContent = "Could not load this day.";
        showMessage("Could not load items (" + error.message + "). Reload to try again.", "danger");
        el.grid.textContent = "";
      }
    });
  }

  function goTo(date) {
    currentDate = clampDate(date);
    shown = PAGE_SIZE;
    if (searching()) {
      el.query.value = "";
    }
    refresh();
  }

  // ---- health -------------------------------------------------------------

  function renderHealth() {
    var sources = (indexData && indexData.sources) || [];
    if (digestData) {
      sources = sources.concat([{
        name: "Book of AI Digest (JSON)",
        feed_url: dataUrl("digest/latest.json"),
        status: "ok",
        items: digestData.items.length,
        label: " — " + digestData.items.length + " items across " + digestData.days.length + " days",
      }]);
    }
    el.healthList.textContent = "";
    var bad = sources.filter(function (s) { return s.status === "error"; });
    el.healthSummary.textContent = sources.length
      ? "News sources: " + (sources.length - bad.length) + " of " + sources.length + " working"
      : "News sources";
    sources.forEach(function (s) {
      var li = node("li");
      var a = node("a", "", s.name || s.feed_url);
      a.href = safeUrl(s.feed_url);
      li.appendChild(a);
      var label = s.label || (s.status === "error" ? " — error: " + (s.error || "unknown")
        : s.status === "empty" ? " — no new items in the last week"
        : " — " + s.items + " new this run");
      var tail = node("span", s.status === "error" ? "source-error" : "", label);
      li.appendChild(tail);
      el.healthList.appendChild(li);
    });
    if (bad.length) el.health.open = true;
  }

  // ---- theme (light/dark) -------------------------------------------------

  function applyMode(mode) {
    var link = document.getElementById("dark-theme");
    if (link) {
      link.media = mode === "dark" ? "all" : mode === "light" ? "not all" : "(prefers-color-scheme: dark)";
    }
    var root = document.documentElement;
    root.style.colorScheme = mode === "dark" ? "dark" : mode === "light" ? "light" : "light dark";
    root.setAttribute("data-theme", mode);
    Array.prototype.forEach.call(document.querySelectorAll("[data-theme]"), function (b) {
      if (b.tagName === "BUTTON") b.setAttribute("aria-pressed", b.getAttribute("data-theme") === mode ? "true" : "false");
    });
  }

  function initAppearance() {
    var mode = "system";
    try { mode = localStorage.getItem(THEME_KEY) || "system"; } catch (e) {}
    applyMode(mode);
    Array.prototype.forEach.call(document.querySelectorAll("button[data-theme]"), function (b) {
      b.addEventListener("click", function () {
        var next = b.getAttribute("data-theme");
        try { localStorage.setItem(THEME_KEY, next); } catch (e) {}
        applyMode(next);
      });
    });
  }

  // ---- init ---------------------------------------------------------------

  function fillSelects() {
    var days = navDays();
    el.jump.textContent = "";
    days.forEach(function (day) {
      var o = node("option", "", day + " — " + kickerFor(day));
      o.value = day;
      el.jump.appendChild(o);
    });
  }

  function readUrl() {
    var params = new URLSearchParams(window.location.search);
    var date = params.get("date");
    currentDate = clampDate(date && isISODate(date) ? date : todayISO());
    el.query.value = params.get("q") || "";
    searchAll = params.get("scope") === "all";
  }

  function bind() {
    el.prev.addEventListener("click", function () { goTo(addDays(currentDate, -1)); });
    el.next.addEventListener("click", function () { goTo(addDays(currentDate, 1)); });
    el.today.addEventListener("click", function () { goTo(todayISO()); });
    el.jump.addEventListener("change", function () { goTo(el.jump.value); });
    el.form.addEventListener("submit", function (e) { e.preventDefault(); shown = PAGE_SIZE; refresh(); });
    el.all.addEventListener("click", function () {
      searchAll = !searchAll;
      shown = PAGE_SIZE;
      refresh();
    });
    el.query.addEventListener("input", function () {
      clearTimeout(debounce);
      debounce = setTimeout(function () { shown = PAGE_SIZE; refresh(); }, 150);
    });
    el.clear.addEventListener("click", function () {
      el.query.value = "";
      searchAll = false;
      shown = PAGE_SIZE;
      refresh();
    });
  }

  initAppearance();

  Promise.all([
    fetchJSON("index.json"),
    fetchJSON("search-index.json").catch(function () { return { themes: [], items: [] }; }),
    fetchJSON("digest/latest.json").catch(function () { return null; }),
  ]).then(function (results) {
    indexData = results[0];
    searchData = results[1];
    digestData = results[2];
    if (indexData.generated_at) el.updated.textContent = "Last updated " + formatStamp(indexData.generated_at) + ".";
    fillSelects();
    renderHealth();
    readUrl();
    bind();
    refresh();
  }).catch(function (error) {
    setBusy(false);
    el.summary.textContent = "No data yet.";
    el.grid.textContent = "";
    showMessage(
      error.status === 404
        ? "The first data run has not finished yet. Check back after the next hourly update."
        : "Could not load the dashboard data (" + error.message + ").",
      "warning"
    );
  });
})();
