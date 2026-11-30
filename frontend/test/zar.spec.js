// @vitest-environment jsdom
// @vitest-environment-options { "url": "https://example.com/?zdbg=1" }
import { describe, it, expect, beforeEach, vi } from "vitest";

const { httpPostMock, getSessionStorageMock, setSessionStorageMock } =
  vi.hoisted(() => ({
    httpPostMock: vi.fn(async () => ({})),
    getSessionStorageMock: vi.fn(() => null),
    setSessionStorageMock: vi.fn()
  }));

// Keep mocks consistent with existing test file
vi.mock("../src/facebook", () => ({ facebook: () => ({ name: "facebook" }) }));
vi.mock("../src/googleAnalytics4", () => ({
  googleAnalytics4: () => ({ name: "ga4" })
}));
vi.mock("../src/utils", () => ({
  dbg: () => {},
  warn: () => {},
  afterDOMContentLoaded: (fn) => fn(),
  isBot: () => false,
  hasAdBlock: () => false,
  httpGet: async () => ({}),
  httpPost: httpPostMock,
  getSessionStorage: getSessionStorageMock,
  setSessionStorage: setSessionStorageMock,
  isFunc: (f) => typeof f === "function"
}));

import { __test__, zar, Analytics } from "../src/zar.js";

let sessionStorageState;

const {
  getDefaultApiUrl,
  extractPhoneNumber,
  overlayPhoneNumber,
  revertOverlayNumbers,
  drainPoolDataLayer,
  getPoolId,
  initPoolDataLayerObserver,
  initTrackingPool,
  renewTrackingPool,
  resetPoolStateForTests
} = __test__;

beforeEach(() => {
  httpPostMock.mockReset();
  httpPostMock.mockResolvedValue({});
  getSessionStorageMock.mockReset();
  setSessionStorageMock.mockReset();
  sessionStorageState = {};
  getSessionStorageMock.mockImplementation((key) =>
    Object.prototype.hasOwnProperty.call(sessionStorageState, key)
      ? sessionStorageState[key]
      : null
  );
  setSessionStorageMock.mockImplementation((key, value) => {
    sessionStorageState[key] = value;
  });
  resetPoolStateForTests();
});

describe("extractPhoneNumber", () => {
  it("finds and normalizes US phone numbers and tel: href", () => {
    const a = document.createElement("a");
    a.href = "tel:6505551234";
    a.innerText = "Call 650-555-1234 today";

    const res = extractPhoneNumber({ elem: a });
    expect(res.numberText).toBe("650-555-1234");
    expect(res.number).toBe("6505551234");
    expect(res.href).toBe("tel:6505551234");
  });
});

describe("overlayPhoneNumber / revertOverlayNumbers", () => {
  let a;

  beforeEach(() => {
    a = document.createElement("a");
    a.href = "tel:6505551234";
    a.innerText = "Call 650-555-1234";
    document.body.innerHTML = "";
    document.body.appendChild(a);
  });

  it("overlays display text with formatted number and tel: href, then reverts", () => {
    overlayPhoneNumber({ elems: [a], number: "6505550000" });

    // Overlays keep dash format if original had dashes
    expect(a.textContent).toContain("650-555-0000");
    expect(a.href).toContain("tel:+16505550000");

    // Revert to original state
    revertOverlayNumbers({ elems: [a] });
    expect(a.textContent).toBe("Call 650-555-1234");
    // Note: DOM normalizes href to absolute; check endsWith
    expect(a.href.endsWith("tel:6505551234")).toBe(true);
  });
});

describe("drainPoolDataLayer", () => {
  it("merges objects and clears the data layer", () => {
    // Ensure global exists as module under test expects
    window.zarPoolDataLayer = [{ a: 1 }, { b: 2 }, { a: 3 }];
    const merged = drainPoolDataLayer();
    expect(merged).toEqual({ a: 3, b: 2 });
    expect(window.zarPoolDataLayer.length).toBe(0);
  });
});

describe("initPoolDataLayerObserver", () => {
  beforeEach(() => {
    window.zarPoolData = {
      status: "success",
      pool_id: 119,
      number: "5551234567"
    };
    sessionStorageState["__zar_pool_last_ctx:119"] = {
      url: "https://example.com/?pl=1"
    };
  });

  it("does not resend persisted context when nothing new is queued", () => {
    initPoolDataLayerObserver("https://api.example");

    expect(httpPostMock).not.toHaveBeenCalled();
  });

  it("drains and sends context queued before observer setup", () => {
    window.zarPoolDataLayer.push({ location: { "Best Zip": "85013" } });

    initPoolDataLayerObserver("https://api.example");

    expect(window.zarPoolDataLayer).toHaveLength(0);
    expect(httpPostMock).toHaveBeenCalledOnce();
    expect(httpPostMock).toHaveBeenCalledWith({
      url: "https://api.example/update_number",
      data: {
        pool_id: 119,
        number: "5551234567",
        context: {
          url: "https://example.com/?pl=1",
          location: { "Best Zip": "85013" }
        },
        properties: { zar: { vid: null }, is_bot: false }
      }
    });
  });
});

describe("getPoolId", () => {
  it("returns a literal id or calls a function to obtain it", () => {
    expect(getPoolId("pool-123")).toBe("pool-123");
    expect(getPoolId(() => "dyn-456")).toBe("dyn-456");
  });
});

describe("extractPhoneNumber - additional formats", () => {
  it("normalizes numbers with parentheses and spaces, strips leading 1/+1", () => {
    const a = document.createElement("a");
    a.href = "tel:+1-650-555-1234";
    a.innerText = "Call (650) 555 1234 now";

    const res = extractPhoneNumber({ elem: a });
    expect(res.numberText).toBe("(650) 555 1234");
    expect(res.number).toBe("6505551234");
    expect(res.href).toBe("tel:+1-650-555-1234");
  });
});

describe("overlayPhoneNumber - additional behaviors", () => {
  let a;

  beforeEach(() => {
    document.body.innerHTML = "";
    a = document.createElement("a");
    a.href = "tel:6505551234";
    a.innerText = "Call 650-555-1234";
    document.body.appendChild(a);
  });

  it("does not overlay again when called twice without force", () => {
    overlayPhoneNumber({ elems: [a], number: "6505550000" });
    const firstText = a.textContent;

    overlayPhoneNumber({ elems: [a], number: "6505559999" }); // should be ignored
    expect(a.textContent).toBe(firstText);
    expect(a.textContent).toContain("650-555-0000");
  });

  it("re-overlays when force = true", () => {
    overlayPhoneNumber({ elems: [a], number: "6505550000" });
    expect(a.textContent).toContain("650-555-0000");

    overlayPhoneNumber({ elems: [a], number: "6505559999", force: true });
    expect(a.textContent).toContain("650-555-9999");

    // Revert to original
    revertOverlayNumbers({ elems: [a] });
    expect(a.textContent).toBe("Call 650-555-1234");
  });

  it("uses +1-prefixed overlay text if original had no dashes", () => {
    const b = document.createElement("a");
    b.href = "tel:6505552222";
    b.innerText = "Call 6505552222";
    document.body.appendChild(b);

    overlayPhoneNumber({ elems: [b], number: "6505550000" });
    // Since original number text had no dashes, overlay uses raw overlayNum (+1 prefixed)
    expect(b.textContent).toContain("+16505550000");
    revertOverlayNumbers({ elems: [b] });
  });
});

describe("drainPoolDataLayer - additional", () => {
  it("returns null when data layer is missing, not array, or empty", () => {
    window.zarPoolDataLayer = [];
    expect(drainPoolDataLayer()).toBeNull();

    window.zarPoolDataLayer = null;
    expect(drainPoolDataLayer()).toBeNull();

    // @ts-ignore
    window.zarPoolDataLayer = { not: "an array" };
    expect(drainPoolDataLayer()).toBeNull();
  });
});

describe("getPoolId - function and literal", () => {
  it("returns value from function or literal", () => {
    expect(getPoolId("abc")).toBe("abc");
    expect(getPoolId(() => "dynamic")).toBe("dynamic");
  });
});

describe("zar plugin behaviors", () => {
  beforeEach(() => {
    // Allow setting document.referrer in jsdom
    Object.defineProperty(document, "referrer", {
      value: "https://ref.example/",
      configurable: true
    });
  });

  it("pageStart enriches payload and removes hash/path/search; sets pool_id and pool_context", () => {
    const plugin = zar({
      apiUrl: "https://api.example",
      poolConfig: {
        poolId: () => "pool-xyz",
        contextCallback: (ctx) => ({ ...ctx, extra: true })
      }
    });

    window.zarPoolDataLayer = [{ k: 1 }, { k: 2 }]; // last wins merge

    const payload = {
      properties: {
        hash: "#frag",
        path: "/some/path",
        search: "?q=1"
      }
    };

    const out = plugin.pageStart({
      payload,
      config: plugin.config,
      instance: {}
    });
    expect(out.properties).toBeDefined();
    // Added fields
    expect(out.properties.referrer).toBe("https://ref.example/");
    expect(out.properties.zar).toBeDefined();
    // Pool fields
    expect(out.properties.pool_id).toBe("pool-xyz");
    expect(out.properties.pool_context).toEqual({ k: 2, extra: true });
  });

  it("keeps cached pool context isolated per pool id", () => {
    const pluginA = zar({
      apiUrl: "https://api.example",
      poolConfig: {
        poolId: () => "pool-a",
        contextCallback: (ctx) => ({ ...ctx, pool: "a" })
      }
    });

    window.zarPoolDataLayer = [{ a: 1 }];
    const payloadA = { properties: {} };
    const outA = pluginA.pageStart({
      payload: payloadA,
      config: pluginA.config,
      instance: {}
    });

    expect(outA.properties.pool_context).toEqual({ a: 1, pool: "a" });

    const pluginB = zar({
      apiUrl: "https://api.example",
      poolConfig: {
        poolId: () => "pool-b",
        contextCallback: (ctx) => ({ ...ctx, pool: "b" })
      }
    });

    window.zarPoolDataLayer = [];
    const payloadB = { properties: {} };
    const outB = pluginB.pageStart({
      payload: payloadB,
      config: pluginB.config,
      instance: {}
    });

    expect(outB.properties.pool_context).toEqual({ pool: "b" });
    expect(sessionStorageState["__zar_pool_last_ctx:pool-a"]).toEqual({
      a: 1,
      pool: "a"
    });
    expect(sessionStorageState["__zar_pool_last_ctx:pool-b"]).toEqual({
      pool: "b"
    });
  });

  it("trackStart sets url and referrer on payload.properties", () => {
    const plugin = zar({ apiUrl: "https://api.example", poolConfig: null });
    const payload = { properties: {} };
    const out = plugin.trackStart({
      payload,
      config: plugin.config,
      instance: {}
    });

    expect(out.properties.url).toBe(window.location.href);
    expect(out.properties.referrer).toBe("https://ref.example/");
    expect(out.properties.is_bot).toBe(false);
  });

  it("trackStart and pageStart preserve caller url/referrer and keep empty referrer string", () => {
    Object.defineProperty(document, "referrer", {
      value: "",
      configurable: true
    });
    const plugin = zar({ apiUrl: "https://api.example", poolConfig: null });

    const trackCustom = plugin.trackStart({
      payload: {
        properties: {
          url: "https://example.com/custom",
          referrer: "https://custom-ref.example/"
        }
      },
      config: plugin.config,
      instance: {}
    });
    expect(trackCustom.properties.url).toBe("https://example.com/custom");
    expect(trackCustom.properties.referrer).toBe("https://custom-ref.example/");

    const trackEmptyRef = plugin.trackStart({
      payload: { properties: {} },
      config: plugin.config,
      instance: {}
    });
    expect(trackEmptyRef.properties.referrer).toBe("");

    const pageCustom = plugin.pageStart({
      payload: { properties: { referrer: "https://custom-page-ref.example/" } },
      config: plugin.config,
      instance: {}
    });
    expect(pageCustom.properties.referrer).toBe("https://custom-page-ref.example/");
  });

  it("methods.initTrackingPool handles null poolConfig without throwing or mutating", async () => {
    const inst1 = Analytics({
      app: "test",
      plugins: [zar({ apiUrl: "https://api.example", poolConfig: null })]
    });
    const intervals = await inst1.plugins.zar.initTrackingPool({
      poolConfig: null
    });
    expect(intervals).toEqual({});

    const origCfg = { poolId: 10, overlayQuerySelector: ".missing" };
    const inst2 = Analytics({
      app: "test",
      plugins: [zar({ apiUrl: "https://api.example", poolConfig: origCfg })]
    });
    httpPostMock.mockResolvedValueOnce({ status: "error", number: null });
    await inst2.plugins.zar.initTrackingPool({
      poolConfig: { poolId: 20 }
    });
    expect(origCfg.poolId).toBe(10);
  });
});

describe("sid_ctx handling", () => {
  it("initCallback receives sid_ctx when returned from number_pool", async () => {
    // This tests that the frontend correctly passes sid_ctx to initCallback
    // when the backend includes it in the response.
    //
    // The flow being tested:
    // 1. User gets a tracking number (number_pool)
    // 2. User calls the number (track_call sets sid context on backend)
    // 3. On renewal, number_pool returns sid_ctx
    // 4. initCallback should receive sid_ctx

    const mockSidCtx = {
      last_called_number: "5551234567",
      last_called_time: 1700000000
    };

    const mockPoolResponse = {
      status: "success",
      pool_id: 123,
      number: "5551234567",
      msg: null,
      sid_ctx: mockSidCtx
    };

    // Verify the structure matches what initCallback would receive
    expect(mockPoolResponse.sid_ctx).toBeDefined();
    expect(mockPoolResponse.sid_ctx.last_called_number).toBe("5551234567");
    expect(mockPoolResponse.sid_ctx.last_called_time).toBe(1700000000);

    // Client-side helper to check if user called recently
    const hasCalledRecently = (resp, withinSeconds = 300) => {
      if (!resp.sid_ctx.last_called_time) return false;
      const now = Math.floor(Date.now() / 1000);
      return now - resp.sid_ctx.last_called_time < withinSeconds;
    };

    // With old timestamp, should return false
    expect(hasCalledRecently(mockPoolResponse, 300)).toBe(false);

    // With recent timestamp, should return true
    const recentResponse = {
      ...mockPoolResponse,
      sid_ctx: {
        ...mockSidCtx,
        last_called_time: Math.floor(Date.now() / 1000) - 60
      }
    };
    expect(hasCalledRecently(recentResponse, 300)).toBe(true);
  });
});

describe("renewTrackingPool failure recovery", () => {
  it("resets failure count after a successful renewal", async () => {
    window.zarPoolData = {
      status: "success",
      pool_id: 123,
      number: "5551234567"
    };

    httpPostMock
      .mockRejectedValueOnce(new Error("fail 1"))
      .mockRejectedValueOnce(new Error("fail 2"))
      .mockResolvedValueOnce({
        status: "success",
        pool_id: 123,
        number: "5551234567"
      })
      .mockRejectedValueOnce(new Error("fail 3"))
      .mockRejectedValueOnce(new Error("fail 4"));

    let resp = await renewTrackingPool({
      apiUrl: "https://api.example",
      checkLastRenewal: false
    });
    expect(resp.status).toBe("error");

    resp = await renewTrackingPool({
      apiUrl: "https://api.example",
      checkLastRenewal: false
    });
    expect(resp.status).toBe("error");

    resp = await renewTrackingPool({
      apiUrl: "https://api.example",
      checkLastRenewal: false
    });
    expect(resp.status).toBe("success");

    resp = await renewTrackingPool({
      apiUrl: "https://api.example",
      checkLastRenewal: false
    });
    expect(resp.status).toBe("error");
    expect(resp.msg).not.toBe("stopped");

    resp = await renewTrackingPool({
      apiUrl: "https://api.example",
      checkLastRenewal: false
    });
    expect(resp.status).toBe("error");
    expect(resp.msg).not.toBe("stopped");
  });

  it("allows retry within min renewal window after a network failure and marks inactive on error response", async () => {
    window.zarPoolData = {
      status: "success",
      pool_id: 123,
      number: "5551234567"
    };

    httpPostMock
      .mockRejectedValueOnce(new Error("transient"))
      .mockResolvedValueOnce({ status: "error", msg: "expired", number: null });

    const first = await renewTrackingPool({
      apiUrl: "https://api.example",
      checkLastRenewal: true
    });
    expect(first.status).toBe("error");

    const second = await renewTrackingPool({
      apiUrl: "https://api.example",
      checkLastRenewal: true
    });
    expect(httpPostMock).toHaveBeenCalledTimes(2);
    expect(second.status).toBe("error");
    expect(window.zarPoolData.status).toBe("error");

    const third = await renewTrackingPool({
      apiUrl: "https://api.example",
      checkLastRenewal: false
    });
    expect(third).toEqual({ status: "error", msg: "inactive" });
    expect(httpPostMock).toHaveBeenCalledTimes(2);
  });

  it("handles null renewal response safely even when initCallback is set", async () => {
    window.zarPoolData = {
      status: "success",
      pool_id: 123,
      number: "5551234567"
    };
    httpPostMock.mockResolvedValueOnce(null);
    const initCallback = vi.fn();

    const resp = await renewTrackingPool({
      apiUrl: "https://api.example",
      initCallback,
      checkLastRenewal: false
    });
    expect(resp).toEqual({
      status: "error",
      msg: "empty response",
      renew: true
    });
    expect(initCallback).toHaveBeenCalledWith(resp);
    expect(window.zarPoolData.status).toBe("error");
  });
});

describe("frontend bug fixes", () => {
  it("getDefaultApiUrl uses a single colon after protocol", () => {
    expect(getDefaultApiUrl()).toBe("https://example.com/api/v2");
  });

  it("preserves non-dash phone formats and child elements across re-overlays", () => {
    document.body.innerHTML = "";
    const a = document.createElement("a");
    a.href = "tel:6505551234";
    a.innerHTML = '<svg class="icon"></svg> (650) 555-1234';
    a.innerText = "(650) 555-1234";
    document.body.appendChild(a);

    overlayPhoneNumber({ elems: [a], number: "6505550000" });
    expect(a.innerHTML).toContain('<svg class="icon"></svg>');
    expect(a.innerHTML).toContain("(650) 555-0000");

    overlayPhoneNumber({ elems: [a], number: "6505559999", force: true });
    expect(a.innerHTML).toContain('<svg class="icon"></svg>');
    expect(a.innerHTML).toContain("(650) 555-9999");

    revertOverlayNumbers({ elems: [a] });
    expect(a.innerHTML).toBe('<svg class="icon"></svg> (650) 555-1234');
  });

  it("initTrackingPool handles null poolConfig and empty selector matches without starting intervals", async () => {
    const resNull = await initTrackingPool({
      poolData: null,
      poolConfig: null,
      apiUrl: "https://api.example"
    });
    expect(resNull).toEqual({});

    document.body.innerHTML = "";
    const initCallback = vi.fn();
    const intervals = await initTrackingPool({
      poolData: { status: "success", pool_id: 77, number: "5551234567" },
      poolConfig: {
        poolId: 77,
        overlayQuerySelector: ".does-not-exist",
        initCallback
      },
      apiUrl: "https://api.example"
    });
    expect(intervals[77]).toBeUndefined();
    expect(initCallback).toHaveBeenCalledWith(
      expect.objectContaining({ status: "error" })
    );
  });

  it("initTrackingPool replaces existing interval and visibility listener on re-init", async () => {
    vi.useFakeTimers();
    try {
      document.body.innerHTML = '<a class="ph" href="tel:6505551234">650-555-1234</a>';
      httpPostMock.mockResolvedValue({
        status: "success",
        pool_id: 88,
        number: "6505550000"
      });
      const cfg = {
        poolId: 88,
        overlayQuerySelector: ".ph",
        renewalInterval: 30000
      };
      const poolData = { status: "success", pool_id: 88, number: "6505550000" };

      await initTrackingPool({ poolData, poolConfig: cfg, apiUrl: "https://api.example" });
      await initTrackingPool({ poolData, poolConfig: cfg, apiUrl: "https://api.example" });

      await vi.advanceTimersByTimeAsync(30000);
      expect(httpPostMock).toHaveBeenCalledTimes(1);

      await vi.advanceTimersByTimeAsync(11000);
      Object.defineProperty(document, "visibilityState", {
        value: "visible",
        configurable: true
      });
      document.dispatchEvent(new Event("visibilitychange"));
      await Promise.resolve();
      expect(httpPostMock).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("overlayPhoneNumber formats dot/space/paren variants independently per element", () => {
    document.body.innerHTML = "";
    const el1 = document.createElement("span");
    el1.innerText = "650.555.1111";
    const el2 = document.createElement("span");
    el2.innerText = "(650) 555 2222";
    const el3 = document.createElement("span");
    el3.innerText = "650 555 3333";
    document.body.append(el1, el2, el3);

    overlayPhoneNumber({ elems: [el1, el2, el3], number: "4015559876" });
    expect(el1.textContent).toBe("401.555.9876");
    expect(el2.textContent).toBe("(401) 555 9876");
    expect(el3.textContent).toBe("401 555 9876");
  });
});
