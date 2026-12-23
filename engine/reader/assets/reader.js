/* ChatWith Government — Agency-Agnostic Zero-Account Search, Category Filter & Theme Toggle */
(function () {
  "use strict";

  var root = document.documentElement;
  var themeBtn = document.getElementById("theme-toggle");

  function applyTheme(mode) {
    if (mode === "dark" || mode === "light") {
      root.setAttribute("data-theme", mode);
      try {
        window.localStorage.setItem("cw-theme", mode);
      } catch (_) {}
      if (themeBtn) {
        themeBtn.textContent = mode === "dark" ? "Light mode" : "Dark mode";
        themeBtn.setAttribute("aria-pressed", mode === "dark" ? "true" : "false");
      }
    }
  }

  try {
    var saved = window.localStorage.getItem("cw-theme");
    if (saved === "dark" || saved === "light") {
      applyTheme(saved);
    }
  } catch (_) {}

  if (themeBtn) {
    themeBtn.addEventListener("click", function () {
      var current = root.getAttribute("data-theme");
      if (!current) {
        current = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
          ? "dark"
          : "light";
      }
      applyTheme(current === "dark" ? "light" : "dark");
    });
  }

  var searchInput = document.getElementById("record-search");
  var categoryFilter = document.getElementById("category-filter");
  var statusEl = document.getElementById("search-status");
  var emptyEl = document.getElementById("search-empty");
  var cards = Array.prototype.slice.call(document.querySelectorAll("[data-record-card]"));

  function updateFilter() {
    if (!cards.length) return;
    var q = searchInput ? searchInput.value.trim().toLowerCase() : "";
    var cat = categoryFilter ? categoryFilter.value : "all";
    var shown = 0;

    cards.forEach(function (card) {
      var hay = (card.getAttribute("data-search-text") || "").toLowerCase();
      var cardCat = card.getAttribute("data-category") || "";
      var matchQuery = !q || hay.indexOf(q) !== -1;
      var matchCat = cat === "all" || cardCat === cat;
      var visible = matchQuery && matchCat;
      card.hidden = !visible;
      if (visible) shown += 1;
    });

    if (statusEl) {
      statusEl.textContent =
        "Showing " + shown + " of " + cards.length + " indexed records in this browser (no account required).";
    }
    if (emptyEl) {
      emptyEl.hidden = shown > 0;
    }
  }

  if (searchInput) {
    searchInput.addEventListener("input", updateFilter);
  }
  if (categoryFilter) {
    categoryFilter.addEventListener("change", updateFilter);
  }
  updateFilter();
})();
