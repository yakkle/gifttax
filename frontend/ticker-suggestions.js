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
    const cacheKey = (query, { giftDate = "", page = 1, source = "" } = {}) =>
        JSON.stringify([query, giftDate, page, source]);
    function getCachedPage(query, options, requestedAt = now()) {
        const key = cacheKey(query, options);
        const cached = cache.get(key);
        if (!cached) return null;
        cache.delete(key);
        if (requestedAt >= cached.expiresAt) return null;
        cache.set(key, cached);
        return cached.data;
    }

    async function searchPage(query, signal, { giftDate = "", page = 1, source = "" } = {}) {
        const options = { giftDate, page, source };
        const requestedAt = now();
        const cached = getCachedPage(query, options, requestedAt);
        if (cached) return cached;

        const request = [`q=${encodeURIComponent(query)}`];
        if (giftDate) request.push(`gift_date=${encodeURIComponent(giftDate)}`);
        if (page > 1) request.push(`page=${page}`);
        if (source) request.push(`source=${source}`);
        const response = await fetchImpl(`/api/instruments/suggestions?${request.join("&")}`, {
            signal, credentials: "same-origin", cache: "no-store",
        });
        if (!response.ok) return null;
        const data = await response.json();
        if (signal.aborted || data?.query !== query || !Array.isArray(data.items)) return null;
        const shortTicker = query.length < 3 && TICKER_PATTERN.test(query);
        const items = data.items.filter((item) =>
            typeof item?.ticker === "string"
            && TICKER_PATTERN.test(item.ticker)
            && (item.listing_id || !shortTicker || item.ticker.startsWith(query))
            && ["stock", "etf"].includes(item.asset_type)
        ).slice(0, 10);
        const result = {
            items, hasMore: data.has_more === true,
            yahooAvailable: data.yahoo_available === true,
        };

        const ttl = Math.min(PAGE_CACHE_TTL_MS, data.fresh_for_seconds * 1000);
        if (items.length && data.stale === false && Number.isFinite(ttl) && now() < requestedAt + ttl) {
            const key = cacheKey(query, options);
            cache.delete(key);
            cache.set(key, { data: result, expiresAt: requestedAt + ttl });
            if (cache.size > PAGE_CACHE_LIMIT) cache.delete(cache.keys().next().value);
        }
        return result;
    }
    return {
        getCachedPage, searchPage,
        getCached: (query) => getCachedPage(query)?.items ?? null,
        search: async (query, signal) => (await searchPage(query, signal))?.items ?? [],
    };
}

function createTickerSuggestionController({
    tickerInput, qtyInput, list, search, onSelect, getCached = () => null, debounceMs = 150,
    searchPage, getCachedPage, giftDateInput = null,
}) {
    const listeners = new AbortController();
    let focused = false;
    let composing = false;
    let version = 0;
    let timer;
    let pending;
    let scheduledQuery = "";
    let items = [];
    let matches = [];
    let loadedPage = 1;
    let hasMore = false;
    let yahooAvailable = false;
    let activeIndex = -1;
    const giftDate = () => giftDateInput?.value || "";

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
        matches = [];
        loadedPage = 1;
        hasMore = false;
        yahooAvailable = false;
        activeIndex = -1;
        list.hidden = true;
        list.replaceChildren();
        tickerInput.setAttribute("aria-expanded", "false");
        tickerInput.removeAttribute("aria-activedescendant");
    }

    function select(index, moveToQuantity = false) {
        const item = items[index];
        if (!item) return;
        if (item.action) {
            const options = item.action === "page" ? { page: loadedPage + 1 } : { source: "yahoo" };
            void load(currentQuery(), version, { ...options, giftDate: giftDate() });
            return;
        }
        const wasComposing = composing;
        if (wasComposing) tickerInput.blur();
        tickerInput.value = item.ticker;
        close();
        onSelect(item);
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
            if (item.action) option.className += " ticker-suggestion-action";
            const ticker = doc.createElement("strong");
            ticker.textContent = item.action === "page" ? "더 보기"
                : item.action === "yahoo" ? "Yahoo 후보 더 찾기" : item.ticker;
            const meta = doc.createElement("span");
            meta.className = "ticker-suggestion-meta";
            const kind = item.asset_type === "etf" ? "ETF" : "주식";
            const listing = {
                checking: "확인 중", delisting_pending: "상장폐지 예정", delisted: "상장폐지",
            }[item.listing_status];
            meta.textContent = [
                kind, item.exchange,
                listing && item.delisted_on ? `${listing} ${item.delisted_on}` : listing,
                item.history_unverified && "이력 확인 필요",
                typeof item.evidence_url === "string"
                    && item.evidence_url.startsWith("https://disclosure2dl.edinet-fsa.go.jp/") && "EDINET 가공",
            ].filter(Boolean).join(" · ");
            option.append(ticker);
            if (!item.action) option.append(meta);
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

    function showPage(result, options = {}) {
        const append = options.page > 1 || options.source === "yahoo";
        const identity = (item) => item.listing_id || item.ticker;
        const have = new Set(matches.map(identity));
        const tickers = new Set(matches.map((item) => item.ticker));
        const incoming = append ? result.items.filter((item) =>
            !have.has(identity(item)) && (options.source !== "yahoo" || !tickers.has(item.ticker))
        ) : result.items;
        const firstNew = append ? matches.length : 0;
        matches = append ? [...matches, ...incoming] : incoming;
        if (options.source === "yahoo") {
            yahooAvailable = false;
        } else {
            loadedPage = options.page || 1;
            hasMore = result.hasMore;
            if (!append) yahooAvailable = result.yahooAvailable;
        }
        if (matches.length) {
            render([
                ...matches,
                ...(hasMore ? [{ action: "page" }] : []),
                ...(yahooAvailable ? [{ action: "yahoo" }] : []),
            ]);
            if (append && incoming.length) highlight(firstNew, true);
        }
    }

    async function load(query, requestedVersion, options) {
        pending?.abort();
        const controller = new AbortController();
        pending = controller;
        try {
            const results = searchPage
                ? await searchPage(query, controller.signal, options)
                : { items: await search(query, controller.signal) };
            if (results && pending === controller && version === requestedVersion && focused
                && currentQuery() === query && giftDate() === options.giftDate) {
                showPage(results, options);
            }
        } catch {
            // Direct ticker entry remains available if suggestions cannot load.
        } finally {
            if (pending === controller) pending = null;
        }
    }

    function schedule() {
        const query = focused ? currentQuery() : "";
        const options = { giftDate: giftDate() };
        const key = JSON.stringify([query, options.giftDate]);
        if (query && key === scheduledQuery) return;
        close();
        if (!query) return;
        scheduledQuery = key;
        const cached = getCachedPage ? getCachedPage(query, options) : getCached(query);
        if (cached) {
            showPage(getCachedPage ? cached : { items: cached }, options);
            return;
        }
        const requestedVersion = version;
        timer = setTimeout(() => { void load(query, requestedVersion, options); }, debounceMs);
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
    giftDateInput?.addEventListener("change", schedule, { signal: listeners.signal });
    return { destroy() { listeners.abort(); close(); } };
}

if (typeof module !== "undefined" && module.exports) {
    module.exports = { createTickerSuggestionClient, createTickerSuggestionController };
} else {
    globalThis.GiftTickerSuggestions = { createTickerSuggestionClient, createTickerSuggestionController };
}
})();
