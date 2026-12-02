const assert = require("node:assert/strict");
const test = require("node:test");
const { setTimeout: tick } = require("node:timers/promises");
const { createTickerSuggestionClient, createTickerSuggestionController } = require("../ticker-suggestions.js");

const suggestion = (ticker, fields = {}) => ({ ticker, name: ticker, asset_type: "stock", ...fields });

class Element extends EventTarget {
    constructor(doc) {
        super();
        this.ownerDocument = doc;
        this.children = [];
        this.attributes = new Map();
        this.value = "";
    }
    setAttribute(name, value) { this.attributes.set(name, value); }
    getAttribute(name) { return this.attributes.get(name); }
    removeAttribute(name) { this.attributes.delete(name); }
    replaceChildren(...children) { this.children = children; }
    append(...children) { this.children.push(...children); }
    scrollIntoView() { this.scrolled = true; }
    fire(type, fields = {}) {
        const event = Object.assign(new Event(type, { cancelable: true }), fields);
        this.dispatchEvent(event);
        return event;
    }
    focus() {
        if (this.ownerDocument.activeElement === this) return;
        this.ownerDocument.activeElement?.fire("blur");
        this.ownerDocument.activeElement = this;
        this.fire("focus");
    }
    blur() {
        this.ownerDocument.activeElement = null;
        this.fire("blur");
    }
}

function controls(t, search, options = {}) {
    const doc = { createElement: () => new Element(doc) };
    const tickerInput = doc.createElement();
    const qtyInput = doc.createElement();
    const list = doc.createElement();
    list.id = "ticker-results-1";
    list.hidden = true;
    const confirmed = [];
    const controller = createTickerSuggestionController({
        tickerInput, qtyInput, list, search, debounceMs: 0,
        onSelect: () => confirmed.push(tickerInput.value),
        ...options,
    });
    t.after(() => controller.destroy());
    return {
        doc, tickerInput, qtyInput, list, confirmed, controller,
        type(value, fields) {
            tickerInput.focus();
            tickerInput.value = value;
            tickerInput.fire("input", fields);
        },
        key: (key, fields) => tickerInput.fire("keydown", { key, ...fields }),
    };
}

test("SEC 후보의 유형이 미확인이어도 표시하고 티커로 선택할 수 있다", async (t) => {
    const candidate = {
        ticker: "DIS", name: "Walt Disney Co", exchange: "NYSE", asset_type: null,
        classification_pending: true,
    };
    const client = createTickerSuggestionClient({
        fetchImpl: async (url) => ({ ok: true, json: async () => ({
            query: new URL(url, "https://example.test").searchParams.get("q"),
            items: [candidate], stale: false, fresh_for_seconds: 60,
        }) }),
    });
    const c = controls(t, client.search, client);
    c.type("DI");
    await tick();
    assert.equal(c.list.children[0].children[0].textContent, "DIS");
    c.type("disney");
    await tick();
    assert.equal(c.list.children[0].children[1].textContent, "유형 확인 필요 · NYSE");
    assert.equal(c.list.children[0].children[2].textContent, "Walt Disney Co");
    assert.equal(c.key("Tab").defaultPrevented, true);
    assert.deepEqual(c.confirmed, ["DIS"]);
});

test("증여일이 다른 검색은 캐시를 공유하지 않는다", async () => {
    const calls = [];
    const client = createTickerSuggestionClient({
        fetchImpl: async (url) => {
            calls.push(url);
            return { ok: true, json: async () => ({
                query: "IN", items: [suggestion("INTC")], stale: false, fresh_for_seconds: 60,
                has_more: true, yahoo_available: true,
            }) };
        },
    });
    const signal = new AbortController().signal;
    assert.deepEqual(await client.search("IN", signal, "2026-09-01"), [suggestion("INTC")]);
    await client.search("IN", signal, "2026-09-01");
    await client.search("IN", signal, "2026-11-01");
    assert.deepEqual(calls, [
        "/api/instruments/suggestions?q=IN&gift_date=2026-09-01",
        "/api/instruments/suggestions?q=IN&gift_date=2026-11-01",
    ]);
});

test("종목 후보만 표시하고 날짜가 맞는 상장폐지 후보의 ID를 넘긴다", async (t) => {
    const giftDateInput = new Element({});
    giftDateInput.value = "2026-09-01";
    const calls = [];
    const selected = [];
    const delisted = suggestion("INT", {
        listing_id: "old-listing", listing_status: "delisted", delisted_on: "2026-10-01",
    });
    const client = createTickerSuggestionClient({
        fetchImpl: async (url) => {
            calls.push(url);
            return { ok: true, json: async () => ({
                query: "IN", has_more: true, yahoo_available: true,
                items: url.includes("2026-09-01") ? [delisted, suggestion("INTC")] : [suggestion("INTC")],
            }) };
        },
    });
    const c = controls(t, client.search, { ...client, giftDateInput, onSelect: (item) => selected.push(item) });
    c.type("IN");
    await tick();
    assert.match(c.list.children[0].children[1].textContent, /상장폐지 2026-10-01/);
    assert.deepEqual(c.list.children.map((row) => row.children[0].textContent), ["INT", "INTC"]);
    c.key("ArrowDown");
    c.key("ArrowDown");
    assert.equal(c.list.children[0].getAttribute("aria-selected"), "true");
    c.list.children[0].fire("pointerdown", { button: 0, pointerType: "touch" });
    c.list.children[0].fire("click");
    assert.equal(selected[0].listing_id, "old-listing");
    assert.equal(c.tickerInput.value, "INT");
    c.type("IN");
    giftDateInput.value = "2026-11-01";
    giftDateInput.fire("change");
    await tick();
    assert.deepEqual(c.list.children.map((row) => row.children[0].textContent), ["INTC"]);
    assert.deepEqual(calls, [
        "/api/instruments/suggestions?q=IN&gift_date=2026-09-01",
        "/api/instruments/suggestions?q=IN&gift_date=2026-11-01",
    ]);
});

test("정확히 일치하는 첫 후보가 기본 선택이며 방향키와 Tab으로 확정 후 수량에 포커스한다", async (t) => {
    const c = controls(t, async (query) => {
        assert.equal(query, "A");
        return [suggestion("A"), suggestion("AAPL")];
    });
    c.type(" a ");
    await tick();
    assert.equal(c.tickerInput.getAttribute("aria-controls"), c.list.id);
    assert.equal(c.tickerInput.getAttribute("aria-expanded"), "true");
    assert.equal(c.tickerInput.getAttribute("aria-activedescendant"), c.list.children[0].id);
    assert.equal(c.list.children[0].getAttribute("aria-selected"), "true");
    assert.equal(c.key("Tab", { shiftKey: true }).defaultPrevented, false);
    c.key("ArrowDown");
    assert.equal(c.list.children[0].getAttribute("aria-selected"), "false");
    assert.equal(c.list.children[1].getAttribute("aria-selected"), "true");
    assert.equal(c.list.children[1].scrolled, true);
    assert.equal(c.key("Tab").defaultPrevented, true);
    assert.equal(c.tickerInput.value, "AAPL");
    assert.equal(c.doc.activeElement, c.qtyInput);
    assert.equal(c.list.hidden, true);
    assert.equal(c.tickerInput.getAttribute("aria-activedescendant"), undefined);
    assert.deepEqual(c.confirmed, ["AAPL"]);
});

test("Enter는 열린 목록에서만 제출을 막으며 Esc는 후보를 선택하지 않고 닫는다", async (t) => {
    const c = controls(t, async () => [suggestion("A")]);
    c.type("a");
    await tick();
    assert.equal(c.key("Enter").defaultPrevented, true);
    assert.equal(c.doc.activeElement, c.tickerInput);
    assert.deepEqual(c.confirmed, ["A"]);
    assert.equal(c.key("Enter").defaultPrevented, false);
    c.type("a");
    await tick();
    c.key("Escape");
    assert.equal(c.list.hidden, true);
    assert.equal(c.key("Tab").defaultPrevented, false);
    assert.deepEqual(c.confirmed, ["A"]);
});

test("이전 접두사의 응답은 입력 변경, 포커스 이탈, 행 삭제 후 목록을 열지 못한다", async (t) => {
    const requests = new Map();
    const search = (query, signal) => new Promise((resolve) => requests.set(query, { resolve, signal }));
    const c = controls(t, search);
    c.type("A");
    await tick();
    c.type("AA");
    await tick();
    c.type("AAP");
    await tick();
    assert.equal(requests.get("A").signal.aborted, true);
    assert.equal(requests.get("AA").signal.aborted, true);
    requests.get("AAP").resolve([suggestion("AAP"), suggestion("AAPL")]);
    requests.get("A").resolve([suggestion("A")]);
    requests.get("AA").resolve([suggestion("AA")]);
    await tick();
    assert.deepEqual(c.list.children.map((option) => option.children[0].textContent), ["AAP", "AAPL"]);
    c.type("AAPL");
    await tick();
    c.qtyInput.focus();
    assert.equal(requests.get("AAPL").signal.aborted, true);
    requests.get("AAPL").resolve([suggestion("AAPL")]);
    await tick();
    assert.equal(c.list.hidden, true);
    c.type("ISF");
    await tick();
    c.controller.destroy();
    requests.get("ISF").resolve([suggestion("ISF.L")]);
    c.type("QQQ");
    await tick();
    assert.equal(requests.get("ISF").signal.aborted, true);
    assert.equal(requests.has("QQQ"), false);
    assert.equal(c.list.hidden, true);
});

test("IME 조합 중에도 검색하며 실패해도 입력값과 기본 키 동작을 유지한다", async (t) => {
    const calls = [];
    const c = controls(t, async (query) => {
        calls.push(query);
        throw new Error("offline");
    });
    c.tickerInput.focus();
    c.tickerInput.fire("compositionstart");
    c.type("인", { isComposing: true });
    await tick();
    assert.equal(c.key("Enter", { isComposing: true }).defaultPrevented, false);
    assert.deepEqual(calls, ["인"]);
    c.tickerInput.fire("compositionend");
    await tick();
    assert.deepEqual(calls, ["인"]);
    assert.equal(c.list.hidden, true);
    assert.equal(c.key("Tab").defaultPrevented, false);
    assert.equal(c.tickerInput.value, "인");
});

test("포인터가 티커 입력의 포커스를 유지하고 서버 문자열은 텍스트로 표시한다", async (t) => {
    const name = '<img src=x onerror="alert(1)">';
    const c = controls(t, async () => [suggestion("ISF.L", { name, exchange: "London", asset_type: "etf" })]);
    c.type("ISF");
    await tick();
    const [option] = c.list.children;
    assert.equal(option.children[1].textContent, "ETF · London");
    assert.equal(option.children[2].textContent, name);
    assert.deepEqual(option.children[2].children, []);
    assert.equal(option.fire("pointerdown", { button: 0, pointerType: "touch" }).defaultPrevented, true);
    option.fire("click");
    assert.deepEqual(c.confirmed, ["ISF.L"]);
    assert.equal(c.doc.activeElement, c.tickerInput);
    assert.equal(c.list.hidden, true);
});

test("정상 후보를 페이지 내에서 공유하며 5분과 서버 유효 시간 중 짧은 쪽을 적용한다", async () => {
    const calls = [];
    let time = 0;
    const { search } = createTickerSuggestionClient({
        now: () => time,
        fetchImpl: async (url, options) => {
            const query = new URL(url, "https://example.test").searchParams.get("q");
            calls.push(query);
            assert.equal(options.cache, "no-store");
            return {
                ok: true,
                json: async () => ({
                    query, items: [suggestion(query)], stale: false, fresh_for_seconds: query === "ISF." ? 2 : 86400,
                }),
            };
        },
    });
    const signal = new AbortController().signal;
    await search("ISF.", signal);
    await search("A=", signal);
    time = 1_999;
    await search("ISF.", signal);
    time = 2_000;
    await search("ISF.", signal);
    time = 299_999;
    await search("A=", signal);
    time = 300_000;
    await search("A=", signal);
    assert.deepEqual(calls, ["ISF.", "A=", "ISF.", "A="]);
});

test("페이지 캐시는 100개를 넘으면 오래 쓰지 않은 키를 제거하고 오래된 서버 대체 응답은 저장하지 않는다", async () => {
    const calls = [];
    const { search } = createTickerSuggestionClient({
        now: () => 0,
        fetchImpl: async (url) => {
            const query = url.split("=")[1];
            calls.push(query);
            return {
                ok: true,
                json: async () => ({
                    query, items: [suggestion(query)], stale: query === "OLD", fresh_for_seconds: 300,
                }),
            };
        },
    });
    const signal = new AbortController().signal;
    for (let i = 0; i < 100; i++) await search(`A${i}`, signal);
    await search("A0", signal);
    await search("A100", signal);
    await search("A0", signal);
    await search("A1", signal);
    await search("OLD", signal);
    await search("OLD", signal);
    assert.deepEqual(calls.slice(100), ["A100", "A1", "OLD", "OLD"]);
});

test("다른 행의 검색 결과가 페이지 캐시에 있으면 대기 없이 후보를 연다", async (t) => {
    let fetches = 0;
    const { search, getCached } = createTickerSuggestionClient({
        fetchImpl: async () => {
            fetches += 1;
            return {
                ok: true,
                json: async () => ({
                    query: "IN", items: [suggestion("INTC")], stale: false, fresh_for_seconds: 300,
                }),
            };
        },
    });
    const first = controls(t, search, { getCached });
    const second = controls(t, search, { getCached, debounceMs: 1000 });
    first.type("IN");
    await tick();
    second.type("in");
    assert.equal(second.list.hidden, false);
    assert.equal(second.list.children[0].children[0].textContent, "INTC");
    assert.equal(fetches, 1);
});

test("한글 조합 중 이름 후보를 표시하고 확정 후 Tab으로 티커와 수량에 연결한다", async (t) => {
    const calls = [];
    const { search, getCached } = createTickerSuggestionClient({
        fetchImpl: async (url) => {
            const query = new URL(url, "https://example.test").searchParams.get("q");
            calls.push(query);
            return {
                ok: true,
                json: async () => ({
                    query,
                    items: [
                        suggestion("INTC", { name: "인텔", exchange: "NASDAQ" }),
                        suggestion("INT", { name: "코기 인텔 2배 ETF", asset_type: "etf" }),
                    ],
                    stale: false, fresh_for_seconds: 300,
                }),
            };
        },
    });
    const c = controls(t, search, { getCached });
    c.tickerInput.focus();
    c.tickerInput.fire("compositionstart");
    c.type("인", { isComposing: true });
    await tick();
    assert.equal(c.list.hidden, false);
    c.type("인ㅌ", { isComposing: true });
    assert.equal(c.list.hidden, false);
    c.type("인텔".normalize("NFD"), { isComposing: true });
    await tick();
    assert.deepEqual(calls, ["인", "인텔"]);
    assert.equal(c.key("ArrowDown").defaultPrevented, false);
    assert.equal(c.key("Enter").defaultPrevented, false);
    assert.deepEqual(c.confirmed, []);
    c.tickerInput.fire("compositionend");
    await tick();
    assert.deepEqual(calls, ["인", "인텔"]);
    assert.deepEqual(c.list.children.map((option) => option.children[2].textContent), ["인텔", "코기 인텔 2배 ETF"]);
    assert.equal(c.key("Tab").defaultPrevented, true);
    assert.deepEqual(c.confirmed, ["INTC"]);
    assert.equal(c.doc.activeElement, c.qtyInput);
});

test("한글 조합 중에도 클릭으로 종목을 선택할 수 있다", async (t) => {
    const c = controls(t, async () => [suggestion("NET", { name: "클라우드플레어" })]);
    c.tickerInput.focus();
    c.tickerInput.fire("compositionstart");
    c.type("클라우드", { isComposing: true });
    await tick();
    c.list.children[0].fire("click");
    assert.deepEqual(c.confirmed, ["NET"]);
    assert.equal(c.doc.activeElement, c.tickerInput);
    assert.equal(c.list.hidden, true);
});

test("여러 단어 영문 회사명으로도 티커 후보를 받아 확정한다", async (t) => {
    const { search } = createTickerSuggestionClient({
        fetchImpl: async (url) => {
            const query = new URL(url, "https://example.test").searchParams.get("q");
            assert.equal(query, "ADVANCED MICRO");
            return {
                ok: true,
                json: async () => ({
                    query, items: [suggestion("AMD", { name: "에이엠디" })],
                    stale: false, fresh_for_seconds: 300,
                }),
            };
        },
    });
    const c = controls(t, search);
    c.type(" advanced   micro ");
    await tick();
    assert.equal(c.list.children[0].children[0].textContent, "AMD");
    assert.equal(c.key("Tab").defaultPrevented, true);
    assert.deepEqual(c.confirmed, ["AMD"]);
});
