(() => {
const TICKER_PATTERN = /^[A-Za-z0-9][A-Za-z0-9.^=_-]{0,63}$/;
const PAGE_CACHE_LIMIT = 100;
const PAGE_CACHE_TTL_MS = 5 * 60 * 1000;

function normalizeQuery(value) {
    const trimmed = value.trim();
    return TICKER_PATTERN.test(trimmed) ? trimmed.toUpperCase() : "";
}

function createTickerSuggestionClient({
    fetchImpl = (...args) => globalThis.fetch(...args),
    now = () => performance.now(),
} = {}) {
    const cache = new Map();
    return async function search(query, signal) {
        const requestedAt = now();
        const cached = cache.get(query);
        if (cached) {
            cache.delete(query);
            if (requestedAt < cached.expiresAt) {
                cache.set(query, cached);
                return cached.items;
            }
        }

        const response = await fetchImpl(`/api/instruments/suggestions?q=${encodeURIComponent(query)}`, {
            signal, credentials: "same-origin", cache: "no-store",
        });
        if (!response.ok) return [];
        const data = await response.json();
        if (signal.aborted || data?.query !== query || !Array.isArray(data.items)) return [];
        const items = data.items.filter((item) =>
            typeof item?.ticker === "string"
            && TICKER_PATTERN.test(item.ticker)
            && item.ticker.startsWith(query)
            && ["stock", "etf"].includes(item.asset_type)
        ).slice(0, 10);

        const ttl = Math.min(PAGE_CACHE_TTL_MS, data.fresh_for_seconds * 1000);
        if (items.length && data.stale === false && Number.isFinite(ttl) && now() < requestedAt + ttl) {
            cache.delete(query);
            cache.set(query, { items, expiresAt: requestedAt + ttl });
            if (cache.size > PAGE_CACHE_LIMIT) cache.delete(cache.keys().next().value);
        }
        return items;
    };
}

function createTickerSuggestionController({
    tickerInput, qtyInput, list, search, onSelect, debounceMs = 250,
}) {
    const listeners = new AbortController();
    let focused = false;
    let composing = false;
    let version = 0;
    let timer;
    let pending;
    let items = [];
    let activeIndex = -1;

    tickerInput.setAttribute("aria-controls", list.id);

    function close() {
        version += 1;
        clearTimeout(timer);
        pending?.abort();
        pending = null;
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
        tickerInput.value = item.ticker;
        close();
        onSelect();
        if (moveToQuantity) qtyInput.focus();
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
            if (version === requestedVersion && focused && !composing && results.length
                && normalizeQuery(tickerInput.value) === query) {
                render(results);
            }
        } catch {
            // Direct ticker entry remains available if suggestions cannot load.
        } finally {
            if (version === requestedVersion) pending = null;
        }
    }

    function schedule() {
        close();
        if (!focused || composing) return;
        const query = normalizeQuery(tickerInput.value);
        if (!query) return;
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
    listen("blur", () => { focused = false; close(); });
    listen("input", (event) => { if (event.isComposing) close(); else schedule(); });
    listen("compositionstart", () => { composing = true; close(); });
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
