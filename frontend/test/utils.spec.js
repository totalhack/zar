// @vitest-environment jsdom
// @vitest-environment-options { "url": "https://example.com/" }
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import {
  httpGet,
  httpPost,
  getSessionStorage,
  setSessionStorage,
  isBot
} from "../src/utils.js";
import { googleAnalytics4, gtag } from "../src/googleAnalytics4.js";
import { Analytics } from "../src/analyticsLite.js";

describe("utils.js", () => {
  const OriginalXHR = globalThis.XMLHttpRequest;

  afterEach(() => {
    globalThis.XMLHttpRequest = OriginalXHR;
    vi.restoreAllMocks();
    sessionStorage.clear();
  });

  function mockXHR(behavior) {
    let lastInstance = null;
    class FakeXHR {
      constructor() {
        this.headers = {};
        this.timeout = 0;
        lastInstance = this;
      }
      open(method, url) {
        this.method = method;
        this.url = url;
      }
      setRequestHeader(k, v) {
        this.headers[k] = v;
      }
      send(data) {
        this.sentData = data;
        behavior(this);
      }
    }
    globalThis.XMLHttpRequest = FakeXHR;
    return () => lastInstance;
  }

  it("resolves null on empty 204 JSON responses and rejects on invalid JSON or timeout", async () => {
    mockXHR((xhr) => {
      xhr.status = 204;
      xhr.response = "";
      xhr.onload();
    });
    expect(await httpPost({ url: "https://api.example/track", data: { a: 1 } })).toBeNull();

    mockXHR((xhr) => {
      xhr.status = 200;
      xhr.response = "not-json";
      xhr.onload();
    });
    await expect(httpGet({ url: "https://api.example/bad" })).rejects.toEqual({
      status: 200,
      message: "Invalid JSON"
    });

    mockXHR((xhr) => {
      xhr.ontimeout();
    });
    await expect(httpGet({ url: "https://api.example/slow" })).rejects.toEqual({
      status: 0,
      message: "Timeout"
    });
  });

  it("formatParams omits null and undefined query params", async () => {
    const getLast = mockXHR((xhr) => {
      xhr.status = 200;
      xhr.response = JSON.stringify({ ok: true });
      xhr.onload();
    });
    await httpGet({
      url: "https://api.example/stats",
      params: { key: null, missing: undefined, with_contexts: false }
    });
    expect(getLast().url).toBe("https://api.example/stats?with_contexts=false");
  });

  it("guards corrupted JSON and QuotaExceededError in sessionStorage", () => {
    sessionStorage.setItem("bad_json", "{broken");
    expect(getSessionStorage("bad_json")).toBeUndefined();

    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("QuotaExceededError", "QuotaExceededError");
    });
    expect(() => setSessionStorage("quota_key", { ok: 1 })).not.toThrow();
    expect(getSessionStorage("quota_key")).toEqual({ ok: 1 });
  });

  it("detects bots using pre-compiled regex", () => {
    Object.defineProperty(navigator, "userAgent", {
      value: "Mozilla/5.0 (compatible; Googlebot/2.1)",
      configurable: true
    });
    expect(isBot()).toBe(true);

    Object.defineProperty(navigator, "userAgent", {
      value: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
      configurable: true
    });
    expect(isBot()).toBe(false);
  });
});

describe("googleAnalytics4.js", () => {
  beforeEach(() => {
    document.head.innerHTML = "";
    delete window.dataLayer;
  });

  it("initializes dataLayer safely even if #ga-gtag already exists and skips empty set", () => {
    const existing = document.createElement("script");
    existing.id = "ga-gtag";
    document.head.appendChild(existing);

    const plugin = googleAnalytics4({ trackingId: "G-TEST123" });
    plugin.initialize({ config: plugin.config, instance: {} });
    expect(Array.isArray(window.dataLayer)).toBe(true);
    expect(() => gtag("event", "click", { a: 1 })).not.toThrow();

    document.head.innerHTML = "";
    delete window.dataLayer;
    plugin.initialize({ config: plugin.config, instance: {} });
    const cmds = window.dataLayer.map((args) => args[0]);
    expect(cmds).toEqual(["js", "config"]);
  });
});

describe("analyticsLite.js", () => {
  it("runs plugin page/track calls in parallel and warns on plugin errors", async () => {
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    const order = [];
    let releaseSlow;
    const slowPromise = new Promise((r) => {
      releaseSlow = r;
    });

    const slowPlugin = {
      name: "slow",
      initialize: () => {
        throw new Error("init boom");
      },
      page: async () => {
        order.push("slow-start");
        await slowPromise;
        order.push("slow-end");
      }
    };
    const fastPlugin = {
      name: "fast",
      page: async () => {
        order.push("fast-done");
      }
    };

    const analytics = Analytics({ app: "test", plugins: [slowPlugin, fastPlugin] });
    expect(warnSpy).toHaveBeenCalled();

    const pending = analytics.page();
    await Promise.resolve();
    expect(order).toEqual(["slow-start", "fast-done"]);

    releaseSlow();
    await pending;
    expect(order).toEqual(["slow-start", "fast-done", "slow-end"]);
    warnSpy.mockRestore();
  });
});
