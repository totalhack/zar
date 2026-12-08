from functools import reduce
import ipaddress
import random
import time
from urllib.parse import parse_qs, urlparse, quote, unquote
import uuid

from tlbx import pp, st, json, raiseifnot

from app.core.config import settings
from app.core.logging import dbg, info, warn, error


if settings.ROLLBAR_ENABLED:
    print("Initializing Rollbar")
    import rollbar


def rb_msg(msg, level, request=None, extra_data=None):
    if settings.ROLLBAR_ENABLED:
        if not isinstance(msg, str):
            try:
                msg = json.dumps(msg)
            except:
                pass
        rollbar.report_message(msg, level, request=request, extra_data=extra_data)


def rb_warning(msg, request=None, extra_data=None):
    warn(msg)
    rb_msg(msg, "warning", request=request, extra_data=extra_data)


def rb_error(msg, request=None, extra_data=None):
    error(msg)
    rb_msg(msg, "error", request=request, extra_data=extra_data)


def print_request(headers, body):
    print("---- Headers")
    pp(headers)
    print("---- Body")
    pp(body)


def _parse_forwarded_ip(value):
    if not value:
        return None

    token = value.strip().strip('"')
    if not token:
        return None

    if token.lower().startswith("for="):
        token = token.split("=", 1)[1].strip()

    token = token.split(";", 1)[0].strip().strip('"')
    if token.lower() == "unknown":
        return None

    if token.startswith("[") and "]" in token:
        token = token[1 : token.index("]")]
    elif token.count(":") == 1 and "." in token:
        token = token.rsplit(":", 1)[0]

    token = token.split("%", 1)[0]

    try:
        return ipaddress.ip_address(token)
    except ValueError:
        return None


def extract_client_ip(headers):
    candidates = []

    x_forwarded_for = headers.get("x-forwarded-for", None)
    if x_forwarded_for:
        candidates.extend(x_forwarded_for.split(","))

    x_real_ip = headers.get("x-real-ip", None)
    if x_real_ip:
        candidates.append(x_real_ip)

    forwarded = headers.get("forwarded", None)
    if forwarded:
        for forwarded_part in forwarded.split(","):
            for forwarded_value in forwarded_part.split(";"):
                if forwarded_value.strip().lower().startswith("for="):
                    candidates.append(forwarded_value)

    parsed_ips = []
    for candidate in candidates:
        parsed_ip = _parse_forwarded_ip(candidate)
        if parsed_ip:
            parsed_ips.append(parsed_ip)

    for parsed_ip in parsed_ips:
        if parsed_ip.is_global:
            return str(parsed_ip)

    return str(parsed_ips[0]) if parsed_ips else None


def extract_header_params(headers):
    host = headers.get("x-forwarded-host", None) or headers.get("host", None)
    origin = headers.get("origin", None)
    ip = extract_client_ip(headers)
    user_agent = headers.get("user-agent", None)
    referer = headers.get("referer", None)
    return dict(host=host, origin=origin, ip=ip, user_agent=user_agent, referer=referer)


TO_BASE_CHARS = "0123456789abcdefghijklmnopqrstuvwxyz"


def to_base(s, b):
    res = ""
    while s:
        res += TO_BASE_CHARS[s % b]
        s //= b
    return res[::-1] or "0"


def rgetkey(d, path, *default):
    try:
        return reduce(lambda x, y: x[y], path.split("."), d)
    except (KeyError, TypeError):
        if default:
            return default[0]
        raise


def create_vid():
    # Mimics this JS logic:
    #   vid = Date.now().toString(36) + '.' + Math.random().toString(36).substring(2);
    return (
        to_base(int(time.time_ns() // 1e6), 36)
        + "."
        + to_base(int(str(random.random())[2:]), 36)
    )


def create_zar_id():
    return str(uuid.uuid4())


def get_orig_referrer(headers):
    # If the front end passes one sourced from document.referrer we use it
    return (
        (headers or {}).get("document_referrer", "") or headers.get("referer", "") or ""
    )


def create_vid_dict(id=None, t=None, headers=None):
    origReferrer = get_orig_referrer(headers)
    t = t or int(time.time_ns() // 1e6)
    return dict(
        id=id or create_vid(),
        isNew=True,
        visits=1,
        origReferrer=origReferrer,
        t=t,
    )


def create_id_dict(id=None, t=None, headers=None, reset_param_value=None):
    origReferrer = get_orig_referrer(headers)
    t = t or int(time.time_ns() // 1e6)
    return dict(
        id=id or create_zar_id(),
        isNew=True,
        visits=1,
        origReferrer=origReferrer,
        t=t,
        resetParamValue=reset_param_value,
    )


def create_zar_dict():
    """Server-side ID generation logic ~matches client side. Currently used for noscript"""
    t = int(time.time_ns() // 1e6)
    return dict(
        cid=create_id_dict(t=t),
        sid=create_id_dict(t=t),
        vid=create_vid_dict(t=t),
    )


def get_zar_ids(zar):
    zar = zar or {}
    vid = (zar.get("vid") or {}).get("id", None) or None
    sid = (zar.get("sid") or {}).get("id", None) or None
    cid = (zar.get("cid") or {}).get("id", None) or None
    return vid, sid, cid


def handle_zar_id_cookie(
    zar,
    cookie,
    key,
    headers,
    t=None,
    reset_param_value=None,
    new_visit=False,
):
    raiseifnot(cookie, f"Expected cookie value, got: {cookie}")

    # We moved to JSON format, but need to handle old case too
    if cookie.startswith("{"):
        zar[key] = json.loads(cookie)
        if "visits" in zar[key]:
            zar[key]["isNew"] = False
            if new_visit:
                zar[key]["visits"] += 1

        if reset_param_value and reset_param_value != zar[key].get(
            "resetParamValue", None
        ):
            # Force a reset and clear out stale info
            old_id = zar[key]["id"]
            zar[key] = create_id_dict(
                t=t, headers=headers, reset_param_value=reset_param_value
            )
            new_id = zar[key]["id"]
            zar["session_reset"] = True
            warn(f"Reset session for {old_id} -> {new_id}")
    else:
        # Assume old style - cookie was just an ID, convert to dict
        zar[key] = create_id_dict(
            id=cookie, t=t, headers=headers, reset_param_value=reset_param_value
        )
    return zar


def get_zar_dict(zar, headers, sid_cookie=None, cid_cookie=None, create=True, url=None):
    zar = zar or {}
    t = int(time.time_ns() // 1e6)

    if create and "vid" not in zar:
        zar["vid"] = create_vid_dict(t=t, headers=headers)

    new_visit = False
    if (zar.get("vid") or {}).get("isNew", True):
        new_visit = True

    reset_param_value = None
    if settings.SESSION_SOURCE_PARAM and url:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        reset_param_value = qs.get(settings.SESSION_SOURCE_PARAM, None)
        reset_param_value = reset_param_value[0] if reset_param_value else None

    zar["session_reset"] = False
    if sid_cookie:
        handle_zar_id_cookie(
            zar,
            sid_cookie,
            "sid",
            headers,
            t=t,
            reset_param_value=reset_param_value,
            new_visit=new_visit,
        )
    elif create and "sid" not in zar:
        zar["sid"] = create_id_dict(
            t=t, headers=headers, reset_param_value=reset_param_value
        )

    if cid_cookie:
        handle_zar_id_cookie(zar, cid_cookie, "cid", headers, t=t, new_visit=new_visit)
    elif create and "cid" not in zar:
        zar["cid"] = create_id_dict(t=t, headers=headers)

    return zar


def unquote_cookies(*args):
    return [unquote(cookie) if cookie else None for cookie in args]


MULTIPART_PUBLIC_SUFFIXES = {
    "ac.uk",
    "co.id",
    "co.il",
    "co.in",
    "co.jp",
    "co.kr",
    "co.nz",
    "co.th",
    "co.uk",
    "co.za",
    "com.ar",
    "com.au",
    "com.br",
    "com.cn",
    "com.co",
    "com.eg",
    "com.hk",
    "com.mx",
    "com.my",
    "com.ng",
    "com.pe",
    "com.ph",
    "com.pl",
    "com.sg",
    "com.tr",
    "com.tw",
    "com.ua",
    "com.vn",
    "gov.uk",
    "net.au",
    "org.au",
    "org.uk",
    "webflow.io",
}


def _extract_cookie_domain(raw_domain):
    if not raw_domain:
        return None, None

    # Strip port while preserving IPv6 literals like "[::1]:8000"
    host = raw_domain.strip()
    if host.startswith("["):
        end = host.find("]")
        hostname = host[1:end] if end != -1 else host.strip("[]")
    else:
        hostname = host.split(":", 1)[0]

    hostname = hostname.strip().lower().rstrip(".")
    if not hostname:
        return None, None

    try:
        ipaddress.ip_address(hostname)
        return hostname, None
    except ValueError:
        pass

    if "." not in hostname:
        return hostname, None

    parts = hostname.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in MULTIPART_PUBLIC_SUFFIXES:
        return hostname, ".".join(parts[-3:])
    return hostname, ".".join(parts[-2:])


def zar_cookie_params(key, value, headers, **kwargs):
    # https://www.starlette.io/responses/#set-cookie

    raw_domain = None
    if headers["origin"]:
        raw_domain = urlparse(headers["origin"]).netloc
    elif headers["host"]:
        raw_domain = headers["host"]

    hostname, domain = _extract_cookie_domain(raw_domain)

    params = dict(
        key=key,
        value=quote(value),  # URL Encode
        samesite="none",
        httponly=True,
        secure=True if hostname != "testserver" else False,
        path="/",
        domain=domain,
    )
    params.update(kwargs)
    if params["max_age"]:
        params["expires"] = params["max_age"]
    return params
