(function () {
  "use strict";

  var ZERO_DECIMAL = { JPY: true, KRW: true };
  var COLLAPSED_CARDS_KEY = "pm.cards.collapsed.v1";
  var OPEN_DETAILS_KEY = "pm.details.open.v1";
  var BARE_TABS = ["/", "/transactions", "/recurring", "/settings"];
  var BARE_TAB_SET = Object.create(null);
  BARE_TABS.forEach(function (tabPath) {
    BARE_TAB_SET[tabPath] = true;
  });
  var TAB_CACHE_TTL_MS = 45000;
  var tabCache = new Map();
  var tabCacheGen = 0;
  var tabNavSeq = 0;
  var isNavInFlight = false;
  var hiddenAt = 0;

  function activateAsyncStylesheets() {
    document.querySelectorAll("link[data-async-css]").forEach(function (link) {
      if (link.media !== "all") link.media = "all";
    });
  }
  activateAsyncStylesheets();

  function readJsonArray(key) {
    try {
      var raw = window.localStorage.getItem(key);
      if (raw === null) return null;
      var parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed : null;
    } catch (_err) {
      return null;
    }
  }

  function writeJsonArray(key, items) {
    try {
      window.localStorage.setItem(key, JSON.stringify(items));
    } catch (_err) {
      // ignore storage quota/privacy failures
    }
  }

  function normalizePath(path) {
    if (!path || path === "/") return "/";
    return path.replace(/\/+$/, "") || "/";
  }

  function syncActiveNav(pathname) {
    var target = normalizePath(pathname);
    document.querySelectorAll(".rail-link, .bottomnav-item").forEach(function (link) {
      var href = link.getAttribute("href");
      if (!href) return;
      var linkPath = "/";
      try {
        linkPath = normalizePath(new URL(href, window.location.origin).pathname);
      } catch (_err) {
        return;
      }
      var active = linkPath === target;
      link.classList.toggle("is-active", active);
      if (active) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
  }

  function setNavigating(active) {
    isNavInFlight = !!active;
    document.body.classList.toggle("is-navigating", !!active);
  }

  function getBareTabPath(link) {
    if (!link) return null;
    var href = link.getAttribute("href");
    if (!href) return null;
    try {
      var url = new URL(href, window.location.origin);
      if (url.origin !== window.location.origin || url.search || url.hash) return null;
      var path = normalizePath(url.pathname);
      return BARE_TAB_SET[path] ? path : null;
    } catch (_err) {
      return null;
    }
  }

  function clearTabCache() {
    tabCacheGen++;
    tabCache.clear();
  }

  function invalidateAllCaches() {
    clearTabCache();
    try {
      window.sessionStorage.removeItem("htmx-history-cache");
    } catch (_err) {
      // ignore storage quota/privacy failures
    }
  }

  function preloadTab(path) {
    if (!BARE_TAB_SET[path]) return null;
    var existing = tabCache.get(path);
    var now = Date.now();
    if (existing) {
      if (existing.html !== null && now - existing.ts < TAB_CACHE_TTL_MS) {
        return Promise.resolve(existing.html);
      }
      if (existing.promise && now - existing.ts < TAB_CACHE_TTL_MS) {
        return existing.promise;
      }
    }
    var gen = tabCacheGen;
    var entry = { promise: null, html: null, ts: now };
    entry.promise = fetch(path, {
      headers: { "HX-Request": "true", "HX-Boosted": "true" },
      credentials: "same-origin"
    })
      .then(function (res) {
        if (!res.ok) throw new Error("Preload status " + res.status);
        if (res.redirected) {
          var finalPath = normalizePath(new URL(res.url, window.location.origin).pathname);
          if (finalPath !== path) throw new Error("Preload redirected");
        }
        return res.text();
      })
      .then(function (html) {
        if (gen !== tabCacheGen) return null;
        entry.html = html;
        entry.ts = Date.now();
        entry.promise = null;
        return html;
      })
      .catch(function () {
        if (tabCache.get(path) === entry) tabCache.delete(path);
        return null;
      });
    tabCache.set(path, entry);
    return entry.promise;
  }

  function applyMainTitle(root) {
    if (!root || !root.getAttribute) return;
    var title = root.getAttribute("data-page-title");
    if (title) document.title = title;
  }

  function scrollToCurrentHash() {
    if (!window.location.hash || window.location.hash.length <= 1) return;
    var id = "";
    try {
      id = decodeURIComponent(window.location.hash.slice(1));
    } catch (_err) {
      return;
    }
    if (!id) return;
    var target = document.getElementById(id);
    if (target && typeof target.scrollIntoView === "function") {
      target.scrollIntoView();
    }
  }

  function swapMainFromHtml(path, html, pushHistory) {
    if (!html) return false;
    var doc = new DOMParser().parseFromString(html, "text/html");
    var parsedMain = doc.getElementById("main-content");
    var currentMain = document.getElementById("main-content");
    if (!parsedMain || !currentMain) return false;
    var nextMain = document.importNode(parsedMain, true);
    applyCollapseState(nextMain);
    currentMain.replaceWith(nextMain);
    var title = nextMain.getAttribute("data-page-title") || (doc.title ? doc.title.trim() : "");
    if (title) document.title = title;
    if (window.htmx && typeof window.htmx.process === "function") {
      window.htmx.process(nextMain);
    }
    lastModalTrigger = null;
    lastModalTriggerLabel = null;
    closeModal();
    closeAllChipMenus(false);
    syncActiveNav(path);
    syncPushSettingsUi(nextMain);
    if (pushHistory && (normalizePath(window.location.pathname) !== path || window.location.search || window.location.hash)) {
      history.pushState({ pmTab: path }, "", path);
    }
    window.scrollTo(0, 0);
    setNavigating(false);
    return true;
  }

  function scheduleTabWarmup() {
    setTimeout(function () {
      if (navigator.connection && navigator.connection.saveData) return;
      var currentPath = normalizePath(window.location.pathname);
      var queue = BARE_TABS.filter(function (p) {
        return p !== currentPath;
      });
      function warmNext() {
        if (!queue.length) return;
        if (isNavInFlight || document.body.classList.contains("is-navigating")) return;
        var nextPath = queue.shift();
        var p = preloadTab(nextPath);
        if (p && typeof p.then === "function") {
          p.then(warmNext, warmNext);
        } else {
          warmNext();
        }
      }
      warmNext();
    }, 600);
  }

  function isMainNavEvent(detail) {
    if (!detail) return false;
    if (detail.target && detail.target.id === "main-content") return true;
    var elt = detail.elt;
    if (elt && elt.getAttribute && elt.getAttribute("hx-target") === "#main-content") return true;
    return false;
  }

  function setCardCollapsed(article, collapsed) {
    article.classList.toggle("is-collapsed", collapsed);
    var toggle = article.querySelector("[data-card-toggle]");
    var body = article.querySelector(".card-body");
    if (toggle) toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    if (body) body.hidden = collapsed;
  }

  function updateCardsToggleAllButton(section) {
    var btn = section.querySelector("[data-cards-toggle-all]");
    if (!btn) return;
    var articles = section.querySelectorAll(".card-panel[data-card-id]");
    if (!articles.length) return;
    var allCollapsed = true;
    for (var i = 0; i < articles.length; i++) {
      if (!articles[i].classList.contains("is-collapsed")) {
        allCollapsed = false;
        break;
      }
    }
    btn.textContent = allCollapsed ? "Expand all" : "Collapse all";
    btn.setAttribute("aria-label", allCollapsed ? "Expand all cards" : "Collapse all cards");
  }

  function applyCollapseState(root) {
    var scope = root || document;
    var section = scope.id === "cards-section" ? scope : scope.querySelector("#cards-section");
    if (section) {
      var articles = Array.prototype.slice.call(section.querySelectorAll(".card-panel[data-card-id]"));
      if (articles.length) {
        var saved = readJsonArray(COLLAPSED_CARDS_KEY);
        var collapsedSet = Object.create(null);
        if (saved === null) {
          var pocketCount = section.querySelectorAll(".pocket-chip").length;
          if (!(articles.length <= 2 && pocketCount <= 8)) {
            for (var i = 1; i < articles.length; i++) {
              collapsedSet[articles[i].getAttribute("data-card-id")] = true;
            }
          }
        } else {
          for (var j = 0; j < saved.length; j++) {
            collapsedSet[String(saved[j])] = true;
          }
        }
        articles.forEach(function (article) {
          var id = article.getAttribute("data-card-id");
          setCardCollapsed(article, !!collapsedSet[id]);
        });
        updateCardsToggleAllButton(section);
      }
    }

    var openList = readJsonArray(OPEN_DETAILS_KEY) || [];
    var openSet = Object.create(null);
    for (var k = 0; k < openList.length; k++) {
      openSet[String(openList[k])] = true;
    }
    scope.querySelectorAll("details[data-collapse-key]").forEach(function (details) {
      var key = details.getAttribute("data-collapse-key");
      var wantOpen = !!openSet[key];
      if (details.open !== wantOpen) details.open = wantOpen;
    });
  }

  function saveCollapsedCardsFromDom(section) {
    if (!section) return;
    var collapsed = [];
    section.querySelectorAll(".card-panel[data-card-id]").forEach(function (article) {
      if (article.classList.contains("is-collapsed")) {
        collapsed.push(article.getAttribute("data-card-id"));
      }
    });
    writeJsonArray(COLLAPSED_CARDS_KEY, collapsed);
  }

  // Toast events emitted by HX-Trigger from mutating endpoints.
  function showToast(message, tone) {
    var stack = document.getElementById("toast-stack");
    if (!stack) return;
    var toast = document.createElement("div");
    toast.className = "toast" + (tone ? " toast-" + tone : "");
    if (tone === "error") toast.setAttribute("role", "alert");
    toast.textContent = message || "";
    stack.appendChild(toast);
    var delay = tone === "error" ? 6000 : 3500;
    setTimeout(function () {
      toast.style.opacity = "0";
      setTimeout(function () {
        toast.remove();
      }, 300);
    }, delay);
  }

  document.body.addEventListener("showToast", function (event) {
    var detail = event.detail || {};
    showToast(detail.message || "", detail.tone);
  });

  // Connection banner for always-online app
  var banner = null;

  function showBanner() {
    if (banner) return;
    banner = document.createElement("div");
    banner.className = "offline-banner";
    banner.setAttribute("role", "alert");
    banner.setAttribute("aria-live", "assertive");
    banner.textContent = "Connection unavailable -- changes require network access.";
    document.body.appendChild(banner);
  }

  function hideBanner() {
    if (banner) {
      banner.remove();
      banner = null;
    }
  }

  document.body.addEventListener("htmx:sendError", function () {
    setNavigating(false);
    syncActiveNav(window.location.pathname);
    showBanner();
  });
  window.addEventListener("offline", showBanner);
  window.addEventListener("online", hideBanner);

  // Modal lifecycle with focus restore and Escape close
  var lastModalTrigger = null;
  var lastModalTriggerLabel = null;
  var activeChipToggle = null;

  function findFocusTargetByLabel(label) {
    if (!label) return null;
    var toggles = document.querySelectorAll("[data-chip-toggle]");
    for (var i = 0; i < toggles.length; i++) {
      if (toggles[i].getAttribute("aria-label") === label) return toggles[i];
    }
    return null;
  }

  function closeModal() {
    var root = document.getElementById("modal-root");
    if (root) root.innerHTML = "";
    document.body.classList.remove("has-modal");
    var target = null;
    if (lastModalTrigger && document.contains(lastModalTrigger)) {
      target = lastModalTrigger;
    } else if (lastModalTriggerLabel) {
      target = findFocusTargetByLabel(lastModalTriggerLabel);
    }
    lastModalTrigger = null;
    lastModalTriggerLabel = null;
    if (target && typeof target.focus === "function") target.focus();
  }

  document.body.addEventListener("closeModal", closeModal);

  document.body.addEventListener("htmx:beforeRequest", function (event) {
    if (isMainNavEvent(event.detail)) {
      lastModalTrigger = null;
      lastModalTriggerLabel = null;
      closeModal();
      closeAllChipMenus(false);
      setNavigating(true);
    }
    var elt = event.detail.elt;
    if (elt && elt.getAttribute && elt.getAttribute("hx-target") === "#modal-root") {
      if (elt.closest && elt.closest(".chip-menu")) {
        var chip = elt.closest(".pocket-chip");
        var owner = chip && chip.querySelector("[data-chip-toggle]");
        lastModalTrigger = owner || elt;
        lastModalTriggerLabel = owner ? owner.getAttribute("aria-label") : null;
      } else {
        lastModalTrigger = elt;
        lastModalTriggerLabel = elt.getAttribute("aria-label");
      }
    }
  });

  document.body.addEventListener("htmx:beforeSwap", function (event) {
    if (
      event.detail &&
      event.detail.target &&
      event.detail.target.id === "main-content" &&
      event.detail.fragment
    ) {
      applyCollapseState(event.detail.fragment);
    }
  });

  document.body.addEventListener("htmx:oobBeforeSwap", function (event) {
    if (event.detail && event.detail.fragment) {
      applyCollapseState(event.detail.fragment);
    }
  });

  document.body.addEventListener("htmx:afterSwap", function (event) {
    applyCollapseState();
    if (event.detail.target && event.detail.target.id === "modal-root") {
      var modal = event.detail.target.querySelector(".modal");
      document.body.classList.toggle("has-modal", !!modal);
      if (modal) {
        var transferForm = modal.querySelector("[data-transfer-form]");
        if (transferForm) {
          syncTransferDestOptions(transferForm);
          updateTransferHints(transferForm);
        }
        var focusable =
          modal.querySelector(".tab-panel.is-active input[name=amount], .tab-panel.is-active input[name=out_amount]") ||
          modal.querySelector("input[autofocus], input:not([type=hidden]), select, textarea") ||
          modal.querySelector("button");
        if (focusable) focusable.focus();
      }
    }
  });

  document.body.addEventListener("htmx:oobAfterSwap", function () {
    applyCollapseState();
  });

  function handleNavRestore() {
    setNavigating(false);
    syncActiveNav(window.location.pathname);
    applyMainTitle(document.getElementById("main-content"));
    applyCollapseState();
    scrollToCurrentHash();
  }

  document.body.addEventListener("htmx:afterSettle", handleNavRestore);
  document.body.addEventListener("htmx:afterSettle", function (event) {
    var target = event && event.detail && event.detail.target;
    if (target && (target.id === "main-content" || target.id === "settings-push")) {
      syncPushSettingsUi(target);
    }
  });
  document.body.addEventListener("htmx:historyRestore", handleNavRestore);

  function extractErrorText(xhr) {
    var ct = (xhr.getResponseHeader && xhr.getResponseHeader("content-type")) || "";
    if (ct.indexOf("text/html") !== -1) {
      var doc = new DOMParser().parseFromString(xhr.responseText || "", "text/html");
      return (doc.body && doc.body.textContent ? doc.body.textContent : "").trim() || "Request failed";
    }
    if (ct.indexOf("application/json") !== -1) {
      try {
        var data = JSON.parse(xhr.responseText || "{}");
        if (typeof data.detail === "string" && data.detail.trim()) return data.detail.trim();
        if (typeof data.message === "string" && data.message.trim()) return data.message.trim();
      } catch (_err) {
        return "Request failed";
      }
    }
    if (ct.indexOf("text/plain") !== -1) {
      return (xhr.responseText || "").trim() || "Request failed";
    }
    return "Request failed";
  }

  // Inline 422/404 errors land in form error slot or toast for non-form triggers
  document.body.addEventListener("htmx:responseError", function (event) {
    setNavigating(false);
    syncActiveNav(window.location.pathname);
    var xhr = event.detail.xhr;
    var elt = event.detail.elt;
    var form = elt && elt.closest ? elt.closest("form") : null;
    var slot = form && form.querySelector("[data-error-slot]");
    if (xhr.status === 0) {
      showBanner();
      return;
    }
    if (xhr.status === 422 || xhr.status === 404) {
      var ct = (xhr.getResponseHeader && xhr.getResponseHeader("content-type")) || "";
      if (slot && ct.indexOf("text/html") !== -1) {
        var err = document.createElement("div");
        err.className = "form-error";
        err.setAttribute("role", "alert");
        err.textContent = extractErrorText(xhr);
        slot.replaceChildren(err);
        slot.scrollIntoView({ block: "nearest" });
        return;
      }
      showToast(extractErrorText(xhr), "error");
      return;
    }
    showToast(extractErrorText(xhr), "error");
  });

  document.body.addEventListener("htmx:afterRequest", function (event) {
    var elt = event.detail.elt;
    var form = elt && elt.closest ? elt.closest("form") : null;
    var slot = form && form.querySelector("[data-error-slot]");
    if (!event.detail.failed) {
      hideBanner();
      if (slot) slot.innerHTML = "";
      var reqCfg = event.detail.requestConfig;
      var verb = reqCfg && reqCfg.verb ? String(reqCfg.verb).toLowerCase() : "";
      if (verb && verb !== "get") {
        invalidateAllCaches();
      }
    }
  });

  function closeAllChipMenus(restoreFocus) {
    document.querySelectorAll(".chip-menu").forEach(function (menu) {
      menu.hidden = true;
    });
    document.querySelectorAll("[data-chip-toggle]").forEach(function (btn) {
      btn.setAttribute("aria-expanded", "false");
    });
    if (restoreFocus && activeChipToggle && typeof activeChipToggle.focus === "function") {
      activeChipToggle.focus();
    }
    activeChipToggle = null;
  }

  function positionChipMenu(toggle, menu) {
    var rect = toggle.getBoundingClientRect();
    menu.hidden = false;
    var menuRect = menu.getBoundingClientRect();
    var minTop = 8;
    var mobileTop = document.querySelector(".mobile-top");
    if (mobileTop) {
      var topRect = mobileTop.getBoundingClientRect();
      if (topRect.height > 0 && topRect.bottom > 0) {
        minTop = Math.max(minTop, topRect.bottom + 6);
      }
    }
    var maxBottom = window.innerHeight - 12;
    var bottomNav = document.querySelector(".bottomnav");
    if (bottomNav) {
      var navRect = bottomNav.getBoundingClientRect();
      if (navRect.height > 0 && navRect.top < window.innerHeight) {
        maxBottom = Math.min(maxBottom, navRect.top - 6);
      }
    }
    var top = Math.min(rect.bottom + 6, maxBottom - menuRect.height);
    var left = Math.min(rect.left, window.innerWidth - menuRect.width - 12);
    menu.style.top = Math.max(minTop, top) + "px";
    menu.style.left = Math.max(8, left) + "px";
  }

  function parseLooseAmount(raw) {
    if (!raw) return NaN;
    var text = String(raw).replace(/\s+/g, "");
    var neg = text.charAt(0) === "-";
    if (neg) text = text.slice(1);
    if (!text) return NaN;
    var dotCount = (text.match(/\./g) || []).length;
    var commaCount = (text.match(/,/g) || []).length;
    if (dotCount > 0 && commaCount > 0) {
      var lastDot = text.lastIndexOf(".");
      var lastComma = text.lastIndexOf(",");
      if (lastDot > lastComma) {
        text = text.replace(/,/g, "");
      } else {
        text = text.replace(/\./g, "").replace(/,/g, ".");
      }
    } else if (dotCount > 1) {
      if (/^\d{1,3}(?:\.\d{3})+$/.test(text)) {
        text = text.replace(/\./g, "");
      } else {
        var lastD = text.lastIndexOf(".");
        text = text.slice(0, lastD).replace(/\./g, "") + "." + text.slice(lastD + 1);
      }
    } else if (commaCount > 1) {
      if (/^\d{1,3}(?:,\d{3})+$/.test(text)) {
        text = text.replace(/,/g, "");
      } else {
        var lastC = text.lastIndexOf(",");
        text = text.slice(0, lastC).replace(/,/g, "") + "." + text.slice(lastC + 1);
      }
    } else if (commaCount === 1) {
      text = text.replace(",", ".");
    }
    var value = Number(text);
    if (isNaN(value)) return NaN;
    return neg ? -value : value;
  }

  function currencyFromOption(select) {
    if (!select) return "";
    var option = select.options[select.selectedIndex];
    if (!option) return "";
    var attr = option.getAttribute("data-currency");
    if (attr) return attr;
    var match = option.textContent.match(/\((-?[0-9.,\s]+) ([A-Z]{3})\)$/);
    return match ? match[2] : "";
  }

  function syncTransferDestOptions(transferForm) {
    var sourceSelect = transferForm.querySelector("[name=source_pocket_id]");
    var destSelect = transferForm.querySelector("[name=dest_pocket_id]");
    if (!sourceSelect || !destSelect) return;
    var srcVal = sourceSelect.value;
    var needsFallback = false;
    for (var i = 0; i < destSelect.options.length; i++) {
      var opt = destSelect.options[i];
      var same = srcVal !== "" && opt.value === srcVal;
      opt.disabled = same;
      if (same && opt.selected) needsFallback = true;
    }
    if (needsFallback) {
      for (var j = 0; j < destSelect.options.length; j++) {
        if (!destSelect.options[j].disabled) {
          destSelect.selectedIndex = j;
          break;
        }
      }
    }
  }

  function updateTransferHints(transferForm, changedTarget) {
    syncTransferDestOptions(transferForm);
    var sourceSelect = transferForm.querySelector("[name=source_pocket_id]");
    var destSelect = transferForm.querySelector("[name=dest_pocket_id]");
    var outInput = transferForm.querySelector("[name=out_amount]");
    var inInput = transferForm.querySelector("[name=in_amount]");
    var hint = transferForm.querySelector("[data-rate-hint]");
    var availableDest = 0;
    if (destSelect) {
      for (var k = 0; k < destSelect.options.length; k++) {
        if (!destSelect.options[k].disabled) availableDest++;
      }
    }
    var sourceCurrency =
      currencyFromOption(sourceSelect) || transferForm.getAttribute("data-source-currency") || "";
    var destCurrency =
      currencyFromOption(destSelect) || transferForm.getAttribute("data-dest-currency") || "";
    var sameCurrency = sourceCurrency && destCurrency && sourceCurrency === destCurrency;
    if (changedTarget && inInput && changedTarget === inInput) {
      inInput.dataset.manual = inInput.value.trim() ? "1" : "";
    }
    if (
      sameCurrency &&
      outInput &&
      inInput &&
      (changedTarget === outInput || changedTarget === sourceSelect || changedTarget === destSelect) &&
      inInput.dataset.manual !== "1"
    ) {
      inInput.value = outInput.value;
    }
    if (!hint) return;
    if (destSelect && availableDest < 1) {
      hint.textContent = "Add a second pocket to transfer between pockets";
      hint.hidden = false;
      return;
    }
    if (sameCurrency) {
      hint.hidden = true;
      return;
    }
    var outValue = outInput ? parseLooseAmount(outInput.value) : NaN;
    var inValue = inInput ? parseLooseAmount(inInput.value) : NaN;
    if (
      sourceCurrency && destCurrency &&
      !isNaN(outValue) && !isNaN(inValue) && outValue > 0 && inValue > 0
    ) {
      var rate = inValue / outValue;
      var shown = rate >= 1 ? rate.toFixed(2) : rate.toFixed(4);
      hint.textContent = "Implied rate: 1 " + sourceCurrency + " = " + shown + " " + destCurrency;
      hint.hidden = false;
    } else {
      hint.hidden = true;
    }
  }

  function activateTab(tab, focusInput) {
    var modal = tab.closest(".modal");
    if (!modal) return;
    modal.querySelectorAll(".tab").forEach(function (item) {
      var active = item === tab;
      item.classList.toggle("is-active", active);
      item.setAttribute("aria-selected", active ? "true" : "false");
      item.setAttribute("tabindex", active ? "0" : "-1");
    });
    var activeTab = tab.getAttribute("data-tab");
    modal.querySelectorAll("[data-tab-panel]").forEach(function (panel) {
      var isActive = panel.getAttribute("data-tab-panel") === activeTab;
      panel.classList.toggle("is-active", isActive);
      panel.hidden = !isActive;
    });
    if (focusInput) {
      var focusField = modal.querySelector(
        ".tab-panel.is-active input[name=amount], .tab-panel.is-active input[name=out_amount]"
      );
      if (focusField) focusField.focus();
    }
  }

  function getFocusableElements(container) {
    var selector =
      'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
    return Array.prototype.slice.call(container.querySelectorAll(selector)).filter(function (el) {
      return el.offsetParent !== null;
    });
  }

  window.addEventListener("scroll", function () {
    if (!activeChipToggle) return;
    closeAllChipMenus(false);
  }, true);
  window.addEventListener("resize", function () {
    if (!activeChipToggle) return;
    closeAllChipMenus(false);
  });

  document.addEventListener("toggle", function (event) {
    var details = event.target;
    if (!details || !details.matches || !details.matches("details[data-collapse-key]")) return;
    var key = details.getAttribute("data-collapse-key");
    if (!key) return;
    var current = readJsonArray(OPEN_DETAILS_KEY) || [];
    var idx = current.indexOf(key);
    if (details.open && idx === -1) {
      current.push(key);
      writeJsonArray(OPEN_DETAILS_KEY, current);
    } else if (!details.open && idx !== -1) {
      current.splice(idx, 1);
      writeJsonArray(OPEN_DETAILS_KEY, current);
    }
  }, true);

  document.addEventListener("keydown", function (event) {
    var active = document.activeElement;
    var openMenu = active && active.closest ? active.closest(".chip-menu") : null;
    if (openMenu && !openMenu.hidden) {
      var menuItems = Array.prototype.slice.call(openMenu.querySelectorAll(".chip-menu-item"));
      if (event.key === "Escape") {
        event.preventDefault();
        closeAllChipMenus(true);
        return;
      }
      if ((event.key === "ArrowDown" || event.key === "ArrowUp") && menuItems.length) {
        event.preventDefault();
        var idx = menuItems.indexOf(active);
        var nextIdx = event.key === "ArrowDown"
          ? (idx + 1) % menuItems.length
          : (idx - 1 + menuItems.length) % menuItems.length;
        menuItems[nextIdx].focus();
        return;
      }
      if (event.key === "Home" && menuItems.length) {
        event.preventDefault();
        menuItems[0].focus();
        return;
      }
      if (event.key === "End" && menuItems.length) {
        event.preventDefault();
        menuItems[menuItems.length - 1].focus();
        return;
      }
      if (event.key === "Tab") {
        closeAllChipMenus(false);
        return;
      }
    }

    if (event.key === "Escape") {
      var hadMenu = !!activeChipToggle;
      closeAllChipMenus(hadMenu);
      var root = document.getElementById("modal-root");
      if (!hadMenu && root && root.innerHTML) closeModal();
      return;
    }

    var modalRoot = document.getElementById("modal-root");
    var openModal = modalRoot && modalRoot.querySelector(".modal");
    if (openModal && event.key === "Tab") {
      var focusables = getFocusableElements(openModal);
      if (!focusables.length) {
        event.preventDefault();
        return;
      }
      var first = focusables[0];
      var last = focusables[focusables.length - 1];
      if (event.shiftKey) {
        if (active === first || !openModal.contains(active)) {
          event.preventDefault();
          last.focus();
        }
      } else {
        if (active === last || !openModal.contains(active)) {
          event.preventDefault();
          first.focus();
        }
      }
      return;
    }

    var currentTab = active && active.closest ? active.closest('.tab[role="tab"]') : null;
    if (currentTab) {
      var tabList = currentTab.closest(".tab-switcher");
      if (tabList) {
        var tabs = Array.prototype.slice.call(tabList.querySelectorAll('.tab[role="tab"]'));
        var tabIdx = tabs.indexOf(currentTab);
        var targetTab = null;
        if (event.key === "ArrowRight") targetTab = tabs[(tabIdx + 1) % tabs.length];
        else if (event.key === "ArrowLeft") targetTab = tabs[(tabIdx - 1 + tabs.length) % tabs.length];
        else if (event.key === "Home") targetTab = tabs[0];
        else if (event.key === "End") targetTab = tabs[tabs.length - 1];
        if (targetTab) {
          event.preventDefault();
          activateTab(targetTab, false);
          targetTab.focus();
          return;
        }
      }
    }

    var inField = active && (/^(INPUT|SELECT|TEXTAREA)$/.test(active.tagName) || active.isContentEditable);
    var modalOpen = modalRoot && modalRoot.innerHTML.trim() !== "";
    if (
      !event.repeat &&
      event.key.toLowerCase() === "n" &&
      !event.metaKey &&
      !event.ctrlKey &&
      !event.altKey &&
      !inField &&
      !modalOpen
    ) {
      var triggers = document.querySelectorAll("[data-quick-add-trigger]");
      var visibleTrigger = null;
      for (var t = 0; t < triggers.length; t++) {
        if (triggers[t].offsetParent !== null) {
          visibleTrigger = triggers[t];
          break;
        }
      }
      if (visibleTrigger) {
        event.preventDefault();
        closeAllChipMenus(false);
        visibleTrigger.click();
      }
    }
  });

  function cloneEmptyRow(container, selector) {
    var template = container && container.querySelector(selector);
    if (!template) return null;
    var clone = template.cloneNode(true);
    clone.querySelectorAll("input").forEach(function (input) {
      input.value = "";
    });
    var select = clone.querySelector("select");
    if (select) select.selectedIndex = 0;
    container.appendChild(clone);
    return clone;
  }

  document.addEventListener("click", function (event) {
    var navLink = event.target.closest(".rail-link, .bottomnav-item, .brand");
    if (navLink && navLink.href && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
      try {
        syncActiveNav(new URL(navLink.href, window.location.origin).pathname);
      } catch (_err) {
        // ignore invalid href
      }
    }

    var cardToggle = event.target.closest("[data-card-toggle]");
    if (cardToggle) {
      var cardArticle = cardToggle.closest(".card-panel[data-card-id]");
      var section = cardToggle.closest("#cards-section");
      if (cardArticle) {
        closeAllChipMenus(false);
        setCardCollapsed(cardArticle, !cardArticle.classList.contains("is-collapsed"));
        saveCollapsedCardsFromDom(section);
        updateCardsToggleAllButton(section);
      }
      return;
    }

    var toggleAll = event.target.closest("[data-cards-toggle-all]");
    if (toggleAll) {
      var cardsSection = toggleAll.closest("#cards-section");
      if (cardsSection) {
        closeAllChipMenus(false);
        var cardList = Array.prototype.slice.call(cardsSection.querySelectorAll(".card-panel[data-card-id]"));
        var allAreCollapsed = cardList.every(function (article) {
          return article.classList.contains("is-collapsed");
        });
        var nextCollapsed = !allAreCollapsed;
        cardList.forEach(function (article) {
          setCardCollapsed(article, nextCollapsed);
        });
        saveCollapsedCardsFromDom(cardsSection);
        updateCardsToggleAllButton(cardsSection);
      }
      return;
    }

    var closer = event.target.closest("[data-modal-close]");
    if (closer) {
      closeModal();
      return;
    }

    var toggle = event.target.closest("[data-chip-toggle]");
    if (toggle) {
      var chip = toggle.closest(".pocket-chip");
      var menu = chip && chip.querySelector(".chip-menu");
      if (menu) {
        var wasHidden = menu.hidden;
        closeAllChipMenus(false);
        if (wasHidden) {
          activeChipToggle = toggle;
          positionChipMenu(toggle, menu);
          toggle.setAttribute("aria-expanded", "true");
          var firstItem = menu.querySelector(".chip-menu-item");
          if (firstItem) firstItem.focus();
        }
      }
      return;
    }

    if (event.target.closest(".chip-menu-item") || !event.target.closest(".chip-menu")) {
      closeAllChipMenus(false);
    }

    var tab = event.target.closest(".tab[data-tab]");
    if (tab) {
      activateTab(tab, true);
      return;
    }

    var addRow = event.target.closest("[data-add-pocket-row]");
    if (addRow) {
      var scope = addRow.closest("fieldset") || document;
      cloneEmptyRow(scope.querySelector("[data-pocket-rows]"), "[data-pocket-row]");
      return;
    }

    var removeRow = event.target.closest("[data-remove-row]");
    if (removeRow) {
      var row = removeRow.closest("[data-pocket-row], [data-metadata-row]");
      var container = row.parentElement;
      if (container.querySelectorAll("[data-pocket-row], [data-metadata-row]").length > 1) {
        row.remove();
      } else {
        var select = row.querySelector("select");
        if (select) select.selectedIndex = 0;
        row.querySelectorAll("input").forEach(function (input) {
          input.value = "";
        });
      }
      return;
    }

    var addMeta = event.target.closest("[data-add-metadata-row]");
    if (addMeta) {
      var metaScope = addMeta.closest("fieldset") || document;
      cloneEmptyRow(metaScope.querySelector("[data-metadata-rows]"), "[data-metadata-row]");
      return;
    }

    var copyEmail = event.target.closest("[data-copy-email]");
    if (copyEmail) {
      var aliasInput = document.querySelector("[data-email-alias]");
      if (aliasInput) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(aliasInput.value).then(
            function () {
              showToast("Receipt address copied", "success");
            },
            function () {
              aliasInput.focus();
              aliasInput.select();
              showToast("Copy failed - copy manually", "error");
            }
          );
        } else {
          aliasInput.focus();
          aliasInput.select();
          showToast("Select and copy the address manually", "warning");
        }
      }
      return;
    }

    var pushQuick = event.target.closest("[data-push-quick]");
    if (pushQuick) {
      handlePushQuickToggle(pushQuick);
      return;
    }

    var pushEnable = event.target.closest("[data-push-enable]");
    if (pushEnable) {
      handlePushEnable(pushEnable);
      return;
    }

    var pushDisable = event.target.closest("[data-push-disable]");
    if (pushDisable) {
      handlePushDisable(pushDisable);
      return;
    }

    var pushTest = event.target.closest("[data-push-test]");
    if (pushTest) {
      handlePushTest(pushTest);
      return;
    }

    var suggest = event.target.closest("[data-metadata-suggest]");
    if (suggest) {
      var key = suggest.getAttribute("data-metadata-suggest");
      var form = suggest.closest("form");
      if (!form) return;
      var keyInputs = Array.prototype.slice.call(form.querySelectorAll('[name="metadata_keys"]'));
      var existingKey = keyInputs.find(function (input) {
        return input.value.trim() === key;
      });
      var targetRow = null;
      if (existingKey) {
        targetRow = existingKey.closest("[data-metadata-row]");
      } else {
        var emptyKey = keyInputs.find(function (input) { return !input.value.trim(); });
        if (emptyKey) {
          emptyKey.value = key;
          targetRow = emptyKey.closest("[data-metadata-row]");
        } else {
          var box = form.querySelector("[data-metadata-rows]");
          var extra = cloneEmptyRow(box, "[data-metadata-row]");
          if (extra) {
            extra.querySelector('[name="metadata_keys"]').value = key;
            targetRow = extra;
          }
        }
      }
      var valueInput = targetRow && targetRow.querySelector('[name="metadata_values"]');
      if (valueInput) valueInput.focus();
      return;
    }
  });

  document.addEventListener("input", function (event) {
    var customHex = event.target.closest("[data-custom-hex]");
    if (customHex) {
      var radio = customHex.parentElement.querySelector("[data-custom-swatch]");
      if (radio) {
        radio.checked = true;
        radio.value = customHex.value.trim();
      }
      return;
    }

    var transferForm = event.target.closest("[data-transfer-form]");
    if (transferForm) {
      updateTransferHints(transferForm, event.target);
      return;
    }

    var reconcileForm = event.target.closest("[data-reconcile-form]");
    if (reconcileForm && event.target.matches("[data-reconcile-target]")) {
      var targetInput = event.target;
      var currency = targetInput.getAttribute("data-currency") || "";
      var decimals = ZERO_DECIMAL[currency] ? 0 : 2;
      var current = parseFloat(reconcileForm.getAttribute("data-current")) || 0;
      current = current / (ZERO_DECIMAL[currency] ? 1 : 100);
      var target = parseLooseAmount(targetInput.value);
      var preview = reconcileForm.querySelector("[data-reconcile-preview]");
      if (!preview) return;
      if (isNaN(target)) {
        preview.hidden = true;
        return;
      }
      var delta = target - current;
      var sign = delta > 0 ? "+" : "";
      preview.textContent =
        "Adjustment: " + sign + delta.toFixed(decimals) + " " + currency;
      preview.hidden = false;
    }
  });

  document.addEventListener("change", function (event) {
    var autoSelect = event.target.closest("select[data-auto-submit]");
    if (autoSelect && autoSelect.form) {
      if (autoSelect.name === "card_id") {
        var pocketFilter = autoSelect.form.querySelector('select[name="pocket_id"]');
        if (pocketFilter) pocketFilter.value = "";
      }
      if (autoSelect.form.hasAttribute("hx-get") && window.htmx) {
        window.htmx.trigger(autoSelect.form, "submit");
      } else if (autoSelect.form.requestSubmit) {
        autoSelect.form.requestSubmit();
      } else {
        autoSelect.form.submit();
      }
      return;
    }

    var inboxSelect = event.target.closest(".inbox-form select[name=pocket_id]");
    if (inboxSelect) {
      var inboxForm = inboxSelect.closest(".inbox-form");
      var ccyEl = inboxForm && inboxForm.querySelector("[data-inbox-ccy]");
      var opt = inboxSelect.options[inboxSelect.selectedIndex];
      var nextCurrency = opt ? (opt.getAttribute("data-currency") || "") : "";
      if (ccyEl && opt) {
        ccyEl.textContent = nextCurrency;
      }
      var amountInput = inboxForm && inboxForm.querySelector("input[name=amount]");
      if (
        amountInput &&
        inboxSelect.dataset.initialCurrency &&
        nextCurrency !== inboxSelect.dataset.initialCurrency &&
        amountInput.value === amountInput.dataset.prefilled
      ) {
        amountInput.value = "";
      }
      return;
    }

    var transferForm = event.target.closest("[data-transfer-form]");
    if (transferForm) {
      updateTransferHints(transferForm, event.target);
    }
  });

  function handlePreloadIntent(event) {
    var link = event.target && event.target.closest ? event.target.closest(".rail-link, .bottomnav-item") : null;
    if (!link) return;
    var path = getBareTabPath(link);
    if (path) preloadTab(path);
  }

  document.addEventListener("pointerdown", handlePreloadIntent, { passive: true });
  document.addEventListener("touchstart", handlePreloadIntent, { passive: true });

  function cloneEmptyRow(container, selector) {
    var template = container && container.querySelector(selector);
    if (!template) return null;
    var clone = template.cloneNode(true);
    clone.querySelectorAll("input").forEach(function (input) {
      input.value = "";
    });
    var select = clone.querySelector("select");
    if (select) select.selectedIndex = 0;
    container.appendChild(clone);
    return clone;
  }

  document.addEventListener("click", function (event) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
    var navLink = event.target && event.target.closest ? event.target.closest(".rail-link, .bottomnav-item") : null;
    if (!navLink) return;
    var path = getBareTabPath(navLink);
    if (!path) return;
    var entry = tabCache.get(path);
    if (!entry) return;
    var now = Date.now();
    var hasFreshHtml = entry.html !== null && now - entry.ts < TAB_CACHE_TTL_MS;
    var hasPromise = !!entry.promise && now - entry.ts < TAB_CACHE_TTL_MS;
    if (!hasFreshHtml && !hasPromise) {
      tabCache.delete(path);
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    var href = navLink.href;
    var seq = ++tabNavSeq;
    if (hasFreshHtml) {
      if (!swapMainFromHtml(path, entry.html, true)) {
        window.location.assign(href);
      }
      return;
    }
    setNavigating(true);
    entry.promise.then(function (html) {
      setNavigating(false);
      if (seq !== tabNavSeq) return;
      if (!html || !swapMainFromHtml(path, html, true)) {
        window.location.assign(href);
      }
    });
  }, true);

  window.addEventListener("popstate", function (event) {
    if (event.state && event.state.pmTab) {
      var tabPath = event.state.pmTab;
      var entry = tabCache.get(tabPath);
      if (entry && entry.html !== null && Date.now() - entry.ts < TAB_CACHE_TTL_MS) {
        if (swapMainFromHtml(tabPath, entry.html, false)) return;
      }
      window.location.reload();
    }
  });

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      hiddenAt = Date.now();
    } else if (hiddenAt && Date.now() - hiddenAt > TAB_CACHE_TTL_MS) {
      clearTabCache();
      hiddenAt = 0;
    }
  });

  function base64UrlToUint8Array(base64String) {
    var padding = "=".repeat((4 - (base64String.length % 4)) % 4);
    var base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
    var rawData = window.atob(base64);
    var output = new Uint8Array(rawData.length);
    for (var i = 0; i < rawData.length; i++) {
      output[i] = rawData.charCodeAt(i);
    }
    return output;
  }

  function isStandalonePwa() {
    return (
      (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) ||
      window.navigator.standalone === true
    );
  }

  function setPushCount(card, count) {
    var el = card && card.querySelector("[data-push-count]");
    if (el && typeof count === "number") el.textContent = String(count);
  }

  function isIosNonStandalone() {
    var isIos =
      /iPhone|iPad|iPod/.test(navigator.userAgent) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    return isIos && !isStandalonePwa();
  }

  function getPushCount(card) {
    var el = card && card.querySelector("[data-push-count]");
    if (!el) return null;
    var parsed = parseInt(el.textContent, 10);
    return Number.isNaN(parsed) ? null : parsed;
  }

  function syncQuickPushButtons(isRegisteredHere, supported, iosNeedsInstall) {
    document.querySelectorAll("[data-push-quick]").forEach(function (btn) {
      var label = btn.querySelector("[data-push-quick-label]");
      if (iosNeedsInstall) {
        btn.hidden = false;
        btn.setAttribute("title", "Add to Home Screen on iPhone to enable alerts");
        if (label) label.textContent = "Enable alerts";
        return;
      }
      if (!supported || isRegisteredHere || Notification.permission === "denied") {
        btn.hidden = true;
        return;
      }
      btn.hidden = false;
      btn.setAttribute("title", "Enable push alerts on this device");
      if (label) label.textContent = "Enable alerts";
    });
  }

  var PENDING_PUSH_SUB_PREFIX = "pm.push.pendingSubscribe.v1:";
  var PENDING_PUSH_UNSUB_PREFIX = "pm.push.pendingUnsubscribe.v1:";
  var REGISTERED_PUSH_PREFIX = "pm.push.registered.v1:";
  var pushStateMem = {};
  var pushStateWriteFailed = {};

  function getPushScopeId(card, button) {
    var el = card || button || document.querySelector("[data-push-scope]");
    return (el && el.getAttribute("data-push-scope")) || "default";
  }

  function pendingSubKey(scopeId) {
    return PENDING_PUSH_SUB_PREFIX + scopeId;
  }

  function pendingUnsubKey(scopeId) {
    return PENDING_PUSH_UNSUB_PREFIX + scopeId;
  }

  function registeredKey(scopeId) {
    return REGISTERED_PUSH_PREFIX + scopeId;
  }

  function readPushState(key) {
    if (pushStateWriteFailed[key]) return pushStateMem[key] || "";
    try {
      return window.localStorage.getItem(key) || "";
    } catch (_err) {
      return pushStateMem[key] || "";
    }
  }

  function writePushState(key, value) {
    var next = value || "";
    pushStateMem[key] = next;
    try {
      if (next) {
        window.localStorage.setItem(key, next);
      } else {
        window.localStorage.removeItem(key);
      }
      pushStateWriteFailed[key] = false;
    } catch (_err) {
      pushStateWriteFailed[key] = true;
    }
  }

  function syncPushSettingsUi(root) {
    var scope = root || document;
    var card = scope.matches && scope.matches("[data-push-card]")
      ? scope
      : scope.querySelector("[data-push-card]");
    var quickBtns = document.querySelectorAll("[data-push-quick]");
    if (!card && !quickBtns.length) return;
    var configuredCard = card && card.getAttribute("data-push-configured") === "1" ? card : null;
    if (!configuredCard && !quickBtns.length) return;

    var iosNeedsInstall = isIosNonStandalone();
    var supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
    var hint = configuredCard && configuredCard.querySelector("[data-push-hint]");
    var status = configuredCard && configuredCard.querySelector("[data-push-status]");
    var enableBtn = configuredCard && configuredCard.querySelector("[data-push-enable]");
    var testBtn = configuredCard && configuredCard.querySelector("[data-push-test]");
    var disableBtn = configuredCard && configuredCard.querySelector("[data-push-disable]");
    if (hint) hint.hidden = !iosNeedsInstall;
    if (!supported) {
      if (status) status.textContent = "Push notifications are unavailable in this browser context.";
      if (enableBtn) enableBtn.hidden = true;
      if (testBtn) testBtn.hidden = true;
      if (disableBtn) disableBtn.hidden = true;
      syncQuickPushButtons(null, false, iosNeedsInstall);
      return;
    }
    navigator.serviceWorker.getRegistration("/").then(function (reg) {
      if (!reg) return null;
      return reg.pushManager.getSubscription();
    }).then(function (sub) {
      var scopeId = getPushScopeId(configuredCard, quickBtns[0]);
      var serverCount = getPushCount(configuredCard);
      var pendingSub = readPushState(pendingSubKey(scopeId));
      var pendingUnsub = readPushState(pendingUnsubKey(scopeId));
      var registeredEp = readPushState(registeredKey(scopeId));
      if (serverCount === 0 && registeredEp) {
        writePushState(registeredKey(scopeId), "");
        registeredEp = "";
      }
      var needsSubRetry = Boolean(sub && pendingSub && sub.endpoint === pendingSub);
      var isRegisteredHere = Boolean(
        sub && registeredEp && sub.endpoint === registeredEp && serverCount !== 0 && !needsSubRetry
      );
      if (configuredCard) {
        if (sub && needsSubRetry) {
          if (status) status.textContent = "Push registration incomplete; click Enable to retry.";
          if (enableBtn) enableBtn.hidden = false;
          if (testBtn) testBtn.hidden = true;
          if (disableBtn) disableBtn.hidden = false;
        } else if (isRegisteredHere) {
          if (status) status.textContent = "Notifications enabled on this device.";
          if (enableBtn) enableBtn.hidden = true;
          if (testBtn) testBtn.hidden = false;
          if (disableBtn) disableBtn.hidden = false;
        } else if (sub) {
          if (status) status.textContent = "Notifications are not enabled for this workspace on this device.";
          if (enableBtn) enableBtn.hidden = false;
          if (testBtn) testBtn.hidden = true;
          if (disableBtn) disableBtn.hidden = !pendingUnsub;
        } else if (pendingUnsub) {
          if (status) status.textContent = "Device unsubscribed locally; click Disable to finish server removal.";
          if (enableBtn) enableBtn.hidden = false;
          if (testBtn) testBtn.hidden = true;
          if (disableBtn) disableBtn.hidden = false;
        } else {
          if (status) status.textContent = Notification.permission === "denied"
            ? "Notifications are blocked in browser settings."
            : "Notifications are not enabled on this device.";
          if (enableBtn) enableBtn.hidden = false;
          if (testBtn) testBtn.hidden = true;
          if (disableBtn) disableBtn.hidden = true;
        }
      }
      syncQuickPushButtons(isRegisteredHere, true, iosNeedsInstall);
    }).catch(function () {
      // ignore service worker inspection failures
    });
  }

  function bytesEqual(a, b) {
    if (!a || !b || a.byteLength !== b.byteLength) return false;
    var va = a instanceof Uint8Array ? a : new Uint8Array(a);
    var vb = b instanceof Uint8Array ? b : new Uint8Array(b);
    for (var i = 0; i < va.length; i++) {
      if (va[i] !== vb[i]) return false;
    }
    return true;
  }

  function parseFetchError(res) {
    var fallback = "Subscribe failed (" + res.status + ")";
    var ct = (res.headers && res.headers.get && res.headers.get("content-type")) || "";
    return res.text().then(
      function (text) {
        if (!text) return fallback;
        if (ct.indexOf("text/html") !== -1) {
          var doc = new DOMParser().parseFromString(text, "text/html");
          var bodyText = (doc.body && doc.body.textContent ? doc.body.textContent : "").trim();
          return bodyText && bodyText.length < 200 ? bodyText : fallback;
        }
        if (ct.indexOf("application/json") !== -1) {
          try {
            var data = JSON.parse(text);
            if (typeof data.detail === "string" && data.detail.trim()) return data.detail.trim();
            if (typeof data.message === "string" && data.message.trim()) return data.message.trim();
          } catch (_err) {
            return fallback;
          }
          return fallback;
        }
        if (ct.indexOf("text/plain") !== -1) {
          var trimmed = text.trim();
          if (trimmed && trimmed.length < 200) return trimmed;
        }
        return fallback;
      },
      function () {
        return fallback;
      }
    );
  }

  function subscribeWithKey(readyReg, keyBytes) {
    return readyReg.pushManager.getSubscription().then(function (existing) {
      var opts = { userVisibleOnly: true, applicationServerKey: keyBytes };
      if (existing) {
        var existingKey = existing.options && existing.options.applicationServerKey;
        if (existingKey && !bytesEqual(existingKey, keyBytes)) {
          return existing.unsubscribe().catch(function () {}).then(function () {
            return readyReg.pushManager.subscribe(opts).then(function (nextSub) {
              return { subscription: nextSub, created: true };
            });
          });
        }
        return { subscription: existing, created: false };
      }
      return readyReg.pushManager.subscribe(opts).then(function (nextSub) {
        return { subscription: nextSub, created: true };
      }).catch(function (err) {
        if (err && err.name === "InvalidStateError") {
          return readyReg.pushManager.getSubscription().then(function (stale) {
            if (!stale) throw err;
            return stale.unsubscribe().catch(function () {}).then(function () {
              return readyReg.pushManager.subscribe(opts).then(function (nextSub) {
                return { subscription: nextSub, created: true };
              });
            });
          });
        }
        throw err;
      });
    });
  }

  function runPushEnable(button, vapidKey, card) {
    if (!("Notification" in window) || !("serviceWorker" in navigator) || !("PushManager" in window)) {
      showToast("Push notifications unavailable on this device", "warning");
      return;
    }
    button.disabled = true;
    var scopeId = getPushScopeId(card, button);
    var createdSub = null;
    var subscribedEndpoint = "";
    // Request permission first to preserve iOS transient user activation
    Notification.requestPermission().then(function (perm) {
      if (perm !== "granted") {
        throw new Error("Notification permission denied");
      }
      if (!vapidKey) {
        throw new Error("VAPID key is not configured");
      }
      var keyBytes = base64UrlToUint8Array(vapidKey);
      return navigator.serviceWorker.register("/sw.js").then(function () {
        return navigator.serviceWorker.ready;
      }).then(function (readyReg) {
        return subscribeWithKey(readyReg, keyBytes);
      });
    }).then(function (result) {
      var subscription = result.subscription;
      subscribedEndpoint = (subscription && subscription.endpoint) || "";
      if (result.created) {
        createdSub = subscription;
        writePushState(pendingSubKey(scopeId), subscribedEndpoint);
      }
      return fetch("/push/subscribe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify(subscription.toJSON())
      });
    }).then(function (res) {
      if (!res.ok) {
        return parseFetchError(res).then(function (msg) {
          var httpErr = new Error(msg);
          httpErr.httpRejected = true;
          throw httpErr;
        });
      }
      return res.json();
    }).then(function (data) {
      writePushState(pendingSubKey(scopeId), "");
      writePushState(registeredKey(scopeId), subscribedEndpoint);
      if (subscribedEndpoint && readPushState(pendingUnsubKey(scopeId)) === subscribedEndpoint) {
        writePushState(pendingUnsubKey(scopeId), "");
      }
      invalidateAllCaches();
      setPushCount(card, data.count);
      showToast("Push notifications enabled", "success");
      syncPushSettingsUi(document);
    }).catch(function (err) {
      var isHttpReject = Boolean(err && err.httpRejected);
      if (!isHttpReject && subscribedEndpoint && readPushState(registeredKey(scopeId)) !== subscribedEndpoint) {
        writePushState(pendingSubKey(scopeId), subscribedEndpoint);
      }
      var cleanup = createdSub && isHttpReject
        ? createdSub.unsubscribe().then(function () {
          writePushState(pendingSubKey(scopeId), "");
        }, function () {})
        : Promise.resolve();
      return cleanup.then(function () {
        showToast((err && err.message) || "Failed to enable notifications", "error");
        syncPushSettingsUi(document);
      });
    }).finally(function () {
      button.disabled = false;
    });
  }

  function runPushDisable(button, card) {
    button.disabled = true;
    var scopeId = getPushScopeId(card, button);
    var endpoint = "";
    var browserUnsubscribed = false;
    navigator.serviceWorker.getRegistration("/").then(function (reg) {
      if (!reg) return null;
      return reg.pushManager.getSubscription();
    }).then(function (sub) {
      if (!sub) {
        endpoint = readPushState(pendingUnsubKey(scopeId));
        return null;
      }
      endpoint = sub.endpoint || "";
      return sub.unsubscribe().then(function () {
        browserUnsubscribed = true;
        writePushState(registeredKey(scopeId), "");
        writePushState(pendingSubKey(scopeId), "");
        writePushState(pendingUnsubKey(scopeId), endpoint);
      });
    }).then(function () {
      if (!endpoint) {
        syncPushSettingsUi(document);
        return null;
      }
      return fetch("/push/unsubscribe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ endpoint: endpoint })
      }).then(function (res) {
        if (!res.ok) throw new Error("Server removal failed - retry");
        return res.json();
      }).then(function (data) {
        writePushState(registeredKey(scopeId), "");
        writePushState(pendingSubKey(scopeId), "");
        writePushState(pendingUnsubKey(scopeId), "");
        invalidateAllCaches();
        setPushCount(card, data.count);
        showToast("Push notifications disabled", "success");
        syncPushSettingsUi(document);
      });
    }).catch(function () {
      showToast(
        browserUnsubscribed || readPushState(pendingUnsubKey(scopeId))
          ? "Device unsubscribed; server removal failed - retry"
          : "Failed to disable notifications",
        "error"
      );
      syncPushSettingsUi(document);
    }).finally(function () {
      button.disabled = false;
    });
  }

  function handlePushEnable(button) {
    var card = button.closest("[data-push-card]");
    if (!card) return;
    runPushEnable(button, card.getAttribute("data-vapid-public-key") || "", card);
  }

  function handlePushDisable(button) {
    var card = button.closest("[data-push-card]");
    if (!card) return;
    runPushDisable(button, card);
  }

  function handlePushQuickToggle(button) {
    if (isIosNonStandalone()) {
      showToast(
        "Open Ledger from your Home Screen (Share -> Add to Home Screen) to enable alerts",
        "warning"
      );
      return;
    }
    var card = document.querySelector("[data-push-card]");
    runPushEnable(button, button.getAttribute("data-vapid-public-key") || "", card);
  }

  function handlePushTest(button) {
    button.disabled = true;
    fetch("/push/test", {
      method: "POST",
      credentials: "same-origin"
    }).then(function (res) {
      if (!res.ok) throw new Error("Test failed");
      return res.json();
    }).then(function (data) {
      if (data.delivered) {
        showToast("Test notification sent", "success");
      } else {
        showToast("No active device received the test notification", "warning");
      }
    }).catch(function () {
      showToast("Failed to send test notification", "error");
    }).finally(function () {
      button.disabled = false;
    });
  }

  function init() {
    activateAsyncStylesheets();
    applyCollapseState();
    syncPushSettingsUi(document);
    scheduleTabWarmup();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
