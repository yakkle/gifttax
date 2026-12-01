(() => {
const TICKER_PATTERN = /^[A-Za-z0-9][A-Za-z0-9.^=_-]{0,63}$/;
const NAME_PATTERN = /^[A-Za-z0-9가-힣][A-Za-z0-9가-힣 &,().+'_-]{0,63}$/u;
const HANGUL_PATTERN = /[가-힣]/u;
const TRAILING_JAMO = /[\u1100-\u11FF\u3130-\u318F]+$/u;
const ENGLISH_NAME = /[A-Za-z]/;
const PAGE_CACHE_LIMIT = 100;
const PAGE_CACHE_TTL_MS = 5 * 60 * 1000;

function normalizeQuery(value) {
    const trimmed = value.normalize("NFC").trim();
    if (TICKER_PATTERN.test(trimmed)) return trimmed.toUpperCase();
    const name = trimmed.replace(/\s+/gu, " ");
    const isName = HANGUL_PATTERN.test(name)
        || (ENGLISH_NAME.test(name) && name.replace(/[^A-Za-z0-9]/g, "").length >= 3);
    return isName && NAME_PATTERN.test(name) ? name.toUpperCase() : "";
}

function createTickerSuggestionClient({
    fetchImpl = (...args) => globalThis.fetch(...args),
    now = () => performance.now(),
} = {}) {
    const cache = new Map();
    function getCached(query, requestedAt = now()) {
        const cached = cache.get(query);
        if (!cached) return null;
        cache.delete(query);
        if (requestedAt >= cached.expiresAt) return null;
        cache.set(query, cached);
        return cached.items;
    }

    async function search(query, signal) {
        const requestedAt = now();
        const cached = getCached(query, requestedAt);
        if (cached) return cached;

        const response = await fetchImpl(`/api/instruments/suggestions?q=${encodeURIComponent(query)}`, {
            signal, credentials: "same-origin", cache: "no-store",
        });
        if (!response.ok) return [];
        const data = await response.json();
        if (signal.aborted || data?.query !== query || !Array.isArray(data.items)) return [];
        const shortTicker = query.length < 3 && TICKER_PATTERN.test(query);
        const items = data.items.filter((item) =>
            typeof item?.ticker === "string"
            && TICKER_PATTERN.test(item.ticker)
            && (!shortTicker || item.ticker.startsWith(query))
            && ["stock", "etf"].includes(item.asset_type)
        ).slice(0, 10);

        const ttl = Math.min(PAGE_CACHE_TTL_MS, data.fresh_for_seconds * 1000);
        if (items.length && data.stale === false && Number.isFinite(ttl) && now() < requestedAt + ttl) {
            cache.delete(query);
            cache.set(query, { items, expiresAt: requestedAt + ttl });
            if (cache.size > PAGE_CACHE_LIMIT) cache.delete(cache.keys().next().value);
        }
        return items;
    }
    return { getCached, search };
}

function createTickerSuggestionController({
    tickerInput, qtyInput, list, search, onSelect, getCached = () => null, debounceMs = 150,
}) {
    const listeners = new AbortController();
    let focused = false;
    let composing = false;
    let version = 0;
    let timer;
    let pending;
    let scheduledQuery = "";
    let items = [];
    let activeIndex = -1;

    tickerInput.setAttribute("aria-controls", list.id);

    function currentQuery() {
        const value = tickerInput.value.normalize("NFC");
        return normalizeQuery(composing ? value.replace(TRAILING_JAMO, "") : value);
    }

    function close() {
        version += 1;
        clearTimeout(timer);
        pending?.abort();
        pending = null;
        scheduledQuery = "";
        items = [];
        activeIndex = -1;
        list.hidden = true;
        list.replaceChildren();
        tickerInput.setAttribute("aria-expanded", "false");
        tickerInput.removeAttribute("aria-activedescendant");
    }

    function select(index, moveToQuantity = false) {
        const item = items[index];
        if (!item) return;
        const wasComposing = composing;
        if (wasComposing) tickerInput.blur();
        tickerInput.value = item.ticker;
        close();
        onSelect();
        if (moveToQuantity) qtyInput.focus();
        else if (wasComposing) tickerInput.focus({ preventScroll: true });
    }

    function highlight(index, scroll = false) {
        list.children[activeIndex]?.setAttribute("aria-selected", "false");
        activeIndex = index;
        const option = list.children[index];
        option.setAttribute("aria-selected", "true");
        tickerInput.setAttribute("aria-activedescendant", option.id);
        if (scroll) option.scrollIntoView({ block: "nearest" });
    }

    function render(results) {
        items = results;
        const doc = list.ownerDocument;
        list.replaceChildren(...items.map((item, index) => {
            const option = doc.createElement("li");
            option.id = `${list.id}-${index}`;
            option.className = "ticker-suggestion";
            option.setAttribute("role", "option");
            option.setAttribute("aria-selected", "false");
            const ticker = doc.createElement("strong");
            ticker.textContent = item.ticker;
            const meta = doc.createElement("span");
            meta.className = "ticker-suggestion-meta";
            const kind = item.asset_type === "etf" ? "ETF" : "주식";
            meta.textContent = typeof item.exchange === "string" && item.exchange
                ? `${kind} · ${item.exchange}` : kind;
            option.append(ticker, meta);
            if (typeof item.name === "string" && item.name) {
                const name = doc.createElement("span");
                name.className = "ticker-suggestion-name";
                name.textContent = item.name;
                option.append(name);
            }
            // Keep focus on the combobox until a click or tap confirms the option.
            option.addEventListener("pointerdown", (event) => {
                if (event.button === 0) event.preventDefault();
            });
            option.addEventListener("click", () => {
                if (items === results) select(index);
            });
            return option;
        }));
        list.hidden = false;
        list.scrollTop = 0;
        tickerInput.setAttribute("aria-expanded", "true");
        highlight(0);
    }

    async function load(query, requestedVersion) {
        const controller = new AbortController();
        pending = controller;
        try {
            const results = await search(query, controller.signal);
            if (version === requestedVersion && focused && results.length && currentQuery() === query) {
                render(results);
            }
        } catch {
            // Direct ticker entry remains available if suggestions cannot load.
        } finally {
            if (version === requestedVersion) pending = null;
        }
    }

    function schedule() {
        const query = focused ? currentQuery() : "";
        if (query && query === scheduledQuery) return;
        close();
        if (!query) return;
        scheduledQuery = query;
        const cached = getCached(query);
        if (cached) {
            render(cached);
            return;
        }
        const requestedVersion = version;
        timer = setTimeout(() => { void load(query, requestedVersion); }, debounceMs);
    }

    function keydown(event) {
        if (composing || event.isComposing || event.keyCode === 229) return;
        if (event.key === "Escape") {
            if (items.length) event.preventDefault();
            close();
            return;
        }
        if (!items.length || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            const direction = event.key === "ArrowDown" ? 1 : -1;
            highlight((activeIndex + direction + items.length) % items.length, true);
        } else if (event.key === "Tab" || event.key === "Enter") {
            event.preventDefault();
            select(activeIndex, event.key === "Tab");
        }
    }

    const listen = (type, handler) => tickerInput.addEventListener(type, handler, { signal: listeners.signal });
    listen("focus", () => { focused = true; });
    listen("blur", () => { focused = false; composing = false; close(); });
    listen("input", schedule);
    listen("compositionstart", () => { composing = true; });
    listen("compositionend", () => { composing = false; schedule(); });
    listen("keydown", keydown);
    return { destroy() { listeners.abort(); close(); } };
}

if (typeof module !== "undefined" && module.exports) {
    module.exports = { createTickerSuggestionClient, createTickerSuggestionController };
} else {
    globalThis.GiftTickerSuggestions = { createTickerSuggestionClient, createTickerSuggestionController };
}
})();
