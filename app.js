// Set your Google Analytics 4 Measurement ID (e.g. "G-XXXXXXXXXX").
// Leave blank ("") to disable analytics completely with zero network requests.
const GA_MEASUREMENT_ID = "G-F0ZVVTGTLM";

(() => {
  const gridEl = document.getElementById("productGrid");
  const searchInput = document.getElementById("searchInput");
  const clearBtn = document.getElementById("clearSearch");
  const featuredToggle = document.getElementById("featuredToggle");
  const resultsCountEl = document.getElementById("resultsCount");
  const emptyStateEl = document.getElementById("emptyState");
  const resetFiltersBtn = document.getElementById("resetFilters");

  let allProducts = [];
  let onlyFeatured = false;
  let gaEnabled = false;

  function initAnalytics() {
    const id = String(GA_MEASUREMENT_ID || "").trim();
    if (!/^G-[A-Z0-9]+$/i.test(id)) {
      return;
    }

    window.dataLayer = window.dataLayer || [];
    if (typeof window.gtag !== "function") {
      window.gtag = function () {
        window.dataLayer.push(arguments);
      };
    }

    const script = document.createElement("script");
    script.async = true;
    script.src = `https://www.googletagmanager.com/gtag/js?id=${encodeURIComponent(id)}`;
    document.head.appendChild(script);

    window.gtag("js", new Date());
    window.gtag("config", id);
    gaEnabled = true;
  }

  function trackAmazonClick(product) {
    if (!gaEnabled || typeof window.gtag !== "function") {
      return;
    }
    window.gtag("event", "amazon_click", {
      product_number: formatBadgeNumber(product.number),
      product_title: String(product.title || "").trim(),
      transport_type: "beacon",
    });
  }

  const FALLBACK_IMAGE =
    "data:image/svg+xml;utf8," +
    encodeURIComponent(
      `<svg xmlns="http://www.w3.org/2000/svg" width="400" height="400" viewBox="0 0 400 400">
        <rect width="400" height="400" fill="#f3f4f6"/>
        <text x="50%" y="50%" dominant-baseline="middle" text-anchor="middle"
          font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif"
          font-size="20" font-weight="600" fill="#9ca3af">Product Image</text>
      </svg>`
    );

  // Format "1" or "#01" -> "#01"
  function formatBadgeNumber(raw) {
    const clean = String(raw ?? "").trim().replace(/^#/, "");
    return clean ? `#${clean}` : "#";
  }

  // Strip "#" and leading zeros for flexible number matching ("#01", "01", "1" -> "1")
  function normalizeNumber(raw) {
    const clean = String(raw ?? "").trim().replace(/^#/, "");
    if (/^\d+$/.test(clean)) {
      return String(parseInt(clean, 10));
    }
    return clean.toLowerCase();
  }

  function createProductCard(product) {
    const card = document.createElement("a");
    card.className = product.featured ? "product-card is-featured" : "product-card";
    card.href = product.amazon_url;
    card.target = "_blank";
    card.rel = "nofollow sponsored noopener noreferrer";
    card.setAttribute(
      "aria-label",
      `${formatBadgeNumber(product.number)} ${product.title} — Check Price on Amazon`
    );

    const media = document.createElement("div");
    media.className = "card-media";

    const img = document.createElement("img");
    img.src = product.image_url || FALLBACK_IMAGE;
    img.alt = product.title;
    img.loading = "lazy";
    img.decoding = "async";
    img.addEventListener("error", () => {
      if (img.src !== FALLBACK_IMAGE) {
        img.src = FALLBACK_IMAGE;
      }
    });

    const badgeRow = document.createElement("div");
    badgeRow.className = "badge-row";

    const numBadge = document.createElement("span");
    numBadge.className = "number-badge";
    numBadge.textContent = formatBadgeNumber(product.number);
    badgeRow.appendChild(numBadge);

    if (product.featured) {
      const featBadge = document.createElement("span");
      featBadge.className = "featured-badge";
      featBadge.textContent = "★ Top Pick";
      badgeRow.appendChild(featBadge);
    }

    media.appendChild(img);
    media.appendChild(badgeRow);

    const body = document.createElement("div");
    body.className = "card-body";

    const title = document.createElement("h2");
    title.className = "card-title";
    title.textContent = product.title;

    const cta = document.createElement("span");
    cta.className = "cta-button";
    cta.innerHTML =
      'Check Price on Amazon <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="7" y1="17" x2="17" y2="7"></line><polyline points="7 7 17 7 17 17"></polyline></svg>';

    body.appendChild(title);
    body.appendChild(cta);

    card.appendChild(media);
    card.appendChild(body);
    card.addEventListener("click", () => trackAmazonClick(product));
    return card;
  }

  function filterProducts(query) {
    const trimmed = query.trim().toLowerCase();
    const strippedHash = trimmed.replace(/^#/, "");
    const normalizedQueryNum = normalizeNumber(trimmed);
    const terms = trimmed.split(/\s+/).filter(Boolean);

    let list = onlyFeatured ? allProducts.filter((p) => Boolean(p.featured)) : allProducts;

    if (!strippedHash) {
      return list;
    }

    const scored = [];
    for (const product of list) {
      const rawNum = String(product.number ?? "").trim().replace(/^#/, "").toLowerCase();
      const normNum = normalizeNumber(rawNum);
      const titleLower = String(product.title ?? "").toLowerCase();

      const exactNumMatch =
        normNum === normalizedQueryNum || rawNum === strippedHash;
      const partialNumMatch = strippedHash.length > 0 && rawNum.includes(strippedHash);
      const titleMatch = terms.every((term) => {
        const cleanTerm = term.replace(/^#/, "");
        return (
          titleLower.includes(term) ||
          (cleanTerm && rawNum.includes(cleanTerm)) ||
          (cleanTerm && normNum === normalizeNumber(term))
        );
      });

      if (exactNumMatch) {
        scored.push({ product, score: 3 });
      } else if (partialNumMatch) {
        scored.push({ product, score: 2 });
      } else if (titleMatch) {
        scored.push({ product, score: 1 });
      }
    }

    // Bubble exact number matches to the top while preserving original order for ties
    scored.sort((a, b) => b.score - a.score);
    return scored.map((item) => item.product);
  }

  function render() {
    const query = searchInput.value;
    clearBtn.hidden = query.length === 0;

    const filtered = filterProducts(query);
    gridEl.innerHTML = "";

    if (filtered.length === 0) {
      emptyStateEl.hidden = false;
      resultsCountEl.textContent = "0 products found";
      return;
    }

    emptyStateEl.hidden = true;
    const label = filtered.length === 1 ? "product" : "products";
    resultsCountEl.textContent = query.trim()
      ? `Found ${filtered.length} ${label}`
      : `${filtered.length} ${onlyFeatured ? "featured " : ""}${label}`;

    const fragment = document.createDocumentFragment();
    for (const product of filtered) {
      fragment.appendChild(createProductCard(product));
    }
    gridEl.appendChild(fragment);
  }

  // Allow direct deep-linking from Shorts comments like ?q=07 or #07
  function applyInitialQueryFromUrl() {
    const params = new URLSearchParams(window.location.search);
    const paramQuery = params.get("q");
    const hashQuery = window.location.hash ? decodeURIComponent(window.location.hash.slice(1)) : "";
    const initial = paramQuery || hashQuery;
    if (initial) {
      searchInput.value = initial;
    }
  }

  function clearUrlQuery() {
    if (window.location.search || window.location.hash) {
      window.history.replaceState(null, "", window.location.pathname);
    }
  }

  async function init() {
    initAnalytics();
    applyInitialQueryFromUrl();

    try {
      const response = await fetch("products.json", { cache: "no-cache" });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (!Array.isArray(data)) {
        throw new Error("products.json must contain a JSON array");
      }
      allProducts = data;
      render();
    } catch (err) {
      console.error("Failed to load products.json:", err);
      resultsCountEl.textContent = "Unable to load products";
      emptyStateEl.hidden = false;
      emptyStateEl.querySelector(".empty-title").textContent = "Could not load products.json";
      emptyStateEl.querySelector(".empty-subtitle").textContent =
        "If previewing locally, run a local HTTP server instead of opening index.html directly via file://.";
      resetFiltersBtn.hidden = true;
    }
  }

  searchInput.addEventListener("input", render);

  clearBtn.addEventListener("click", () => {
    searchInput.value = "";
    clearUrlQuery();
    searchInput.focus();
    render();
  });

  featuredToggle.addEventListener("click", () => {
    onlyFeatured = !onlyFeatured;
    featuredToggle.setAttribute("aria-pressed", String(onlyFeatured));
    render();
  });

  resetFiltersBtn.addEventListener("click", () => {
    searchInput.value = "";
    onlyFeatured = false;
    featuredToggle.setAttribute("aria-pressed", "false");
    clearUrlQuery();
    render();
  });

  window.addEventListener("hashchange", () => {
    applyInitialQueryFromUrl();
    render();
  });

  init();
})();
