export var urlParams = new URLSearchParams(window.location.search);
var DEBUG = urlParams.get("zdbg");
var zarGlobal = {};
const undef = "undefined";

export function dbg() {
  if (DEBUG != 1) return;
  console.debug(...arguments);
}

export function warn(msg) {
  console.warn(msg);
  if (window.Rollbar) {
    window.Rollbar.warning(msg);
  }
}

export function isFunc(value) {
  return (
    value &&
    (Object.prototype.toString.call(value) === "[object Function]" ||
      "function" === typeof value ||
      value instanceof Function)
  );
}

var BOT_REGEX = /bot|spider|crawl|mediapartners|Google-Read-Aloud|semrush/i;

export function isBot() {
  try {
    return BOT_REGEX.test(navigator.userAgent || "");
  } catch (e) {
    return false;
  }
}

export function afterDOMContentLoaded(func) {
  if (
    document.readyState === "complete" ||
    document.readyState === "loaded" ||
    document.readyState === "interactive"
  ) {
    func();
  } else {
    window.addEventListener("DOMContentLoaded", func);
  }
}

// Copied from analytics-utils to keep bundle size down

var supportsSessionStorage = hasSessionStorage();

function hasSessionStorage() {
  if (typeof supportsSessionStorage !== undef) {
    return supportsSessionStorage;
  }
  supportsSessionStorage = true;
  try {
    sessionStorage.setItem(undef, undef);
    sessionStorage.removeItem(undef);
  } catch (e) {
    supportsSessionStorage = false;
  }
  return supportsSessionStorage;
}

export function getSessionStorage(key) {
  // Get from SS if supported, fall back to global
  var value;
  var globalValue = zarGlobal[key];
  if (supportsSessionStorage) {
    try {
      value = sessionStorage.getItem(key);
      if (!value && globalValue) {
        value = globalValue;
        // Restore session storage
        sessionStorage.setItem(key, value);
      }
    } catch (e) {
      value = globalValue;
    }
  } else {
    value = globalValue;
  }
  if (!value) return undefined;
  try {
    return JSON.parse(value);
  } catch (e) {
    return undefined;
  }
}

export function setSessionStorage(key, value) {
  // Set both SS (if supported) and global
  var value_str = JSON.stringify(value);
  if (supportsSessionStorage) {
    try {
      sessionStorage.setItem(key, value_str);
    } catch (e) {
      // Fall back to in-memory storage (e.g. QuotaExceededError)
    }
  }
  zarGlobal[key] = value_str;
}

export function removeSessionStorage(key) {
  // Remove both SS (if supported) and global
  if (supportsSessionStorage) {
    try {
      sessionStorage.removeItem(key);
    } catch (e) {
      // Ignore storage removal errors
    }
  }
  delete zarGlobal[key];
}

function makeRequest({ method, url, data, json = true, timeout = 10000 }) {
  return new Promise(function (resolve, reject) {
    var xhr = new XMLHttpRequest();
    xhr.open(method, url);
    xhr.withCredentials = true;
    xhr.timeout = timeout;

    if (json) {
      xhr.setRequestHeader("Accept", "application/json");
      xhr.setRequestHeader("Content-Type", "application/json");
    }

    xhr.onload = function () {
      if (this.status >= 200 && this.status < 300) {
        if (json) {
          if (!xhr.response) {
            resolve(null);
            return;
          }
          try {
            resolve(JSON.parse(xhr.response));
          } catch (e) {
            reject({ status: this.status, message: "Invalid JSON" });
          }
        } else {
          resolve(xhr.response);
        }
      } else {
        reject({
          status: this.status,
          message: xhr.statusText
        });
      }
    };
    xhr.onerror = function () {
      reject({
        status: this.status,
        message: "Network Error"
      });
    };
    xhr.ontimeout = function () {
      reject({
        status: 0,
        message: "Timeout"
      });
    };
    if (data) {
      xhr.send(data);
    } else {
      xhr.send();
    }
  });
}

function formatParams(params) {
  var query = Object.keys(params)
    .filter(function (key) {
      return params[key] !== null && params[key] !== undefined;
    })
    .map(function (key) {
      return key + "=" + encodeURIComponent(params[key]);
    })
    .join("&");
  return query ? "?" + query : "";
}

async function postBeacon({ url, data }) {
  if (
    window &&
    window.navigator &&
    typeof window.navigator.sendBeacon === "function" &&
    typeof window.Blob === "function"
  ) {
    try {
      const blob = new Blob([JSON.stringify(data)], {
        type: "text/plain; charset=UTF-8"
      });
      if (window.navigator.sendBeacon(url, blob)) {
        return true;
      }
      return false;
    } catch (e) {
      warn("postBeacon:", e);
      return false;
    }
  }
  return false;
}

export async function httpGet({ url, params = null, json = true }) {
  var finalUrl = url;
  if (params) {
    finalUrl = finalUrl + formatParams(params);
  }
  return await makeRequest({ method: "GET", url: finalUrl, json });
}

export async function httpPost({ url, data, json = true, beacon = false }) {
  var finalData = data;
  if (json) {
    finalData = JSON.stringify(finalData);
  }
  if (beacon) {
    var res = await postBeacon({ url, data });
    if (res) {
      return;
    }
    dbg("Beacon failed");
  }
  return await makeRequest({ method: "POST", url, data: finalData, json });
}
