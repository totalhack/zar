"""
TODO Check for bots before deps.get_conn
"""

from functools import wraps
import inspect
import time
from typing import Dict, Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, Cookie
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import func, insert
from sqlalchemy.dialects.mysql import insert as mysql_insert
from starlette.concurrency import run_in_threadpool
from starlette.status import HTTP_204_NO_CONTENT
from tlbx import st, json, dbg, info, warn
from urllib.parse import urlparse, parse_qs

from app import models
from app.schemas.zar import (
    PageRequestBody,
    TrackRequestBody,
    TrackCallRequestBody,
    GetUserContextRequestParams,
    RemoveUserContextRequestParams,
    UpdateUserContextRequestBody,
    GetStaticNumberContextRequestParams,
    SetStaticNumberContextsRequestBody,
    NumberPoolRequestBody,
    UpdateNumberRequestBody,
)
from app.api import deps
from app.core.config import settings
from app.db.session import database
from app.geo import (
    CRITERIA_AREA_CODES,
    async_geoip_area_codes_from_ip,
    geoip_area_codes_from_ip,
    geoip_db_area_codes_from_ip,
    zip_to_area_code_distance,
)
from app.number_pool import (
    NumberPoolAPI,
    NumberPoolResponseStatus,
    NumberPoolResponseMessages,
    NumberPoolUnavailable,
    NumberPoolEmpty,
    NumberNotFound,
    NumberMaxRenewalExceeded,
    SessionNumberUnavailable,
)
from app.trestle import get_trestle_enrichment
from app.utils import (
    print_request,
    extract_header_params,
    get_zar_dict,
    get_zar_ids,
    zar_cookie_params,
    unquote_cookies,
    rb_warning,
    rb_error,
    rgetkey,
)

DAYS = 24 * 60 * 60
CID_COOKIE_MAX_AGE = 2 * 365 * DAYS
CID_COOKIE_NAME = "_zar_cid"
SID_COOKIE_MAX_AGE = 7 * DAYS
SID_COOKIE_NAME = "_zar_sid"
# This should line up with the pool max renewal time
POOL_COOKIE_MAX_AGE = 7 * DAYS
POOL_COOKIE_NAME = "_zar_pool"
DEFAULT_GEO_MODE = "1"
GEOIP_URL_PARAM = "gip"
GEOIP_MODE_DISABLED = "0"
GEOIP_MODE_WEBSERVICE = "1"
GEOIP_MODE_DB = "2"
GEOIP_SOURCE_BY_MODE = {
    GEOIP_MODE_WEBSERVICE: "geoip",
    GEOIP_MODE_DB: "geoip_db",
}
GEOIP_TARGETING_SOURCES = set(GEOIP_SOURCE_BY_MODE.values())
GEO_MODE_URL_PARAM = "gm"
SID_POOL_TARGETING_KEY = "pool_targeting"
FLAG_DISTINCT_CALLERS_LIMIT = 3
FLAG_CONTEXT_AGE_LIMIT = 1 * DAYS

_DEFAULT_GEOIP_AREA_CODES_FROM_IP = geoip_area_codes_from_ip

router = APIRouter()

pool_api = None
if settings.NUMBER_POOL_ENABLED:
    try:
        pool_api = NumberPoolAPI()
    except NumberPoolUnavailable as e:
        warn(str(e))


def log_api_response(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        response = func(*args, **kwargs)
        info(str(response), label=f"{func.__name__}")
        return response

    return wrapper


def get_pool_context(vid, sid, sid_original_referer, context, headers):
    res = dict(
        sid=sid,
        sid_original_referer=sid_original_referer,
        ip=headers["ip"],
        user_agent=headers["user_agent"],
        referer=headers["referer"],
        host=headers["host"],
        latest_context=context,
        visits={vid: context},  # TODO need to confirm renewal ctx merge works
    )
    return res


def _extract_url_targeting_inputs(context):
    loc_physical_param = settings.LOC_PHYSICAL_URL_PARAM or "loc_physical_ms"
    loc_interest_param = settings.LOC_INTEREST_URL_PARAM or "loc_interest_ms"

    latest_context = context.get("latest_context", {}) or {}
    url = latest_context.get("url", None)
    if not url:
        return None

    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    loc_physical = qs.get(loc_physical_param, None)
    loc_interest = qs.get(loc_interest_param, None)
    geoip_modes = qs.get(GEOIP_URL_PARAM, None)
    geoip_mode = geoip_modes[0] if geoip_modes else None

    source_prefix = ""
    if settings.SESSION_SOURCE_PARAM and settings.BING_SOURCE_IDS:
        session_source = qs.get(settings.SESSION_SOURCE_PARAM, None)
        if session_source:
            session_source = session_source[0]
            if session_source in settings.BING_SOURCE_IDS:
                source_prefix = "bing-"

    return url, qs, loc_physical, loc_interest, geoip_mode, source_prefix


def _validate_geoip_mode(url, qs, geoip_mode, allow_geoip):
    if geoip_mode not in GEOIP_SOURCE_BY_MODE:
        return None
    if not allow_geoip:
        return None
    if settings.SESSION_SOURCE_PARAM and not qs.get(
        settings.SESSION_SOURCE_PARAM, None
    ):
        # When a session source param is specified, we require it for geoip lookups to happen.
        # This is a more conservative approach that avoids calling the service for irrelevant
        # traffic. The user's area code number will get cached on the front end so if they
        # revisit with no param they will still potentially get their number back.
        return None
    return geoip_mode


def _resolve_criteria_targeting(url, qs, loc_physical, loc_interest, source_prefix):
    if not settings.CRITERIA_AREA_CODES_PATH:
        rb_error("get_area_code_from_context: criteria area codes not loaded")
        return None

    if not CRITERIA_AREA_CODES:
        rb_error("get_area_code_from_context: criteria area codes empty")
        return None

    if loc_physical:
        loc_physical = source_prefix + loc_physical[0]
    if loc_interest:
        loc_interest = source_prefix + loc_interest[0]

    if loc_physical and not loc_interest:
        area_codes = CRITERIA_AREA_CODES.get(loc_physical, {}).get("area_codes", None)
        if not area_codes:
            return None
        return dict(area_codes=area_codes, source="criteria")

    if not loc_physical and loc_interest:
        area_codes = CRITERIA_AREA_CODES.get(loc_interest, {}).get("area_codes", None)
        if not area_codes:
            return None
        return dict(area_codes=area_codes, source="criteria")

    geo_mode = qs.get(GEO_MODE_URL_PARAM, None)
    if geo_mode:
        geo_mode = geo_mode[0]
    else:
        geo_mode = DEFAULT_GEO_MODE

    if loc_physical and loc_interest:
        physical_data = CRITERIA_AREA_CODES.get(loc_physical, {})
        interest_data = CRITERIA_AREA_CODES.get(loc_interest, {})
        physical_area_codes = physical_data.get("area_codes", None)
        interest_area_codes = interest_data.get("area_codes", None)
        physical_state = physical_data.get("state", None)
        interest_state = interest_data.get("state", None)

        if not physical_area_codes and not interest_area_codes:
            return None

        if geo_mode == "1":
            # If both dont have state info, use physical area code
            if not (physical_state and interest_state):
                area_codes = physical_area_codes

            elif physical_state != interest_state:
                # Bing performs a bit differently than Google here
                area_codes = (
                    interest_area_codes
                    if source_prefix == "bing-"
                    else physical_area_codes
                )
            else:
                area_codes = interest_area_codes or physical_area_codes
        elif geo_mode == "2":
            # Always use physical
            area_codes = physical_area_codes
        elif geo_mode == "3":
            # Always use interest
            area_codes = interest_area_codes
        else:
            rb_warning(f"unknown geo_mode {geo_mode}, url: {url}")
            return None

        if not area_codes:
            return None
        return dict(area_codes=area_codes, source="criteria")

    return None


def _get_geoip_targeting_from_inputs(context, inputs, allow_geoip=True):
    url, qs, _, _, geoip_mode_val, _ = inputs
    geoip_mode = _validate_geoip_mode(url, qs, geoip_mode_val, allow_geoip)
    if not geoip_mode:
        return None
    area_codes = get_geoip_area_codes_from_context(context, geoip_mode=geoip_mode)
    if not area_codes:
        return None
    return dict(area_codes=area_codes, source=GEOIP_SOURCE_BY_MODE[geoip_mode])


async def _async_get_geoip_targeting_from_inputs(context, inputs, allow_geoip=True):
    url, qs, _, _, geoip_mode_val, _ = inputs
    geoip_mode = _validate_geoip_mode(url, qs, geoip_mode_val, allow_geoip)
    if not geoip_mode:
        return None
    area_codes = await async_get_geoip_area_codes_from_context(
        context, geoip_mode=geoip_mode
    )
    if not area_codes:
        return None
    return dict(area_codes=area_codes, source=GEOIP_SOURCE_BY_MODE[geoip_mode])


def get_targeting_from_context(context, allow_geoip=True):
    """
    Among other things, context should have a "url" attribute within its
    latest_context. Example:

        {
          'latest_context': {'url': 'http://localhost:8080/one?pl=1&loc_interest_ms=&loc_physical_ms=9002212'},
        }
    """
    inputs = _extract_url_targeting_inputs(context)
    if not inputs:
        return None

    url, qs, loc_physical, loc_interest, _, source_prefix = inputs
    if loc_physical or loc_interest:
        criteria_targeting = _resolve_criteria_targeting(
            url, qs, loc_physical, loc_interest, source_prefix
        )
        if criteria_targeting:
            return criteria_targeting

    return _get_geoip_targeting_from_inputs(context, inputs, allow_geoip=allow_geoip)


async def async_get_targeting_from_context(context, allow_geoip=True):
    inputs = _extract_url_targeting_inputs(context)
    if not inputs:
        return None

    url, qs, loc_physical, loc_interest, _, source_prefix = inputs
    if loc_physical or loc_interest:
        criteria_targeting = _resolve_criteria_targeting(
            url, qs, loc_physical, loc_interest, source_prefix
        )
        if criteria_targeting:
            return criteria_targeting

    return await _async_get_geoip_targeting_from_inputs(
        context, inputs, allow_geoip=allow_geoip
    )


def get_area_codes_from_context(context):
    targeting = get_targeting_from_context(context)
    if not targeting:
        return None
    return targeting.get("area_codes", None)


def _apply_geoip_targeting_source(context, area_codes, source):
    if not area_codes or not source:
        return None

    latest_context = context.get("latest_context", None)
    if isinstance(latest_context, dict):
        latest_context["area_code_source"] = source

    return area_codes


def get_geoip_area_codes_from_context(context, geoip_mode=GEOIP_MODE_WEBSERVICE):
    source = GEOIP_SOURCE_BY_MODE.get(geoip_mode)
    ip = context.get("ip", None)
    if geoip_mode == GEOIP_MODE_WEBSERVICE:
        area_codes = geoip_area_codes_from_ip(ip)
    elif geoip_mode == GEOIP_MODE_DB:
        area_codes = geoip_db_area_codes_from_ip(ip)
    else:
        return None

    return _apply_geoip_targeting_source(context, area_codes, source)


async def async_get_geoip_area_codes_from_context(
    context, geoip_mode=GEOIP_MODE_WEBSERVICE
):
    source = GEOIP_SOURCE_BY_MODE.get(geoip_mode)
    ip = context.get("ip", None)
    if geoip_mode == GEOIP_MODE_WEBSERVICE:
        if geoip_area_codes_from_ip is _DEFAULT_GEOIP_AREA_CODES_FROM_IP:
            area_codes = await async_geoip_area_codes_from_ip(ip)
        else:
            area_codes = geoip_area_codes_from_ip(ip)
            if inspect.isawaitable(area_codes):
                area_codes = await area_codes
    elif geoip_mode == GEOIP_MODE_DB:
        area_codes = geoip_db_area_codes_from_ip(ip)
        if inspect.isawaitable(area_codes):
            area_codes = await area_codes
    else:
        return None

    return _apply_geoip_targeting_source(context, area_codes, source)


def get_sid_pool_targeting(pool_api, pool_id, sid):
    if not pool_api or not sid:
        return None

    sid_ctx = pool_api.get_user_context("sid", sid) or {}
    pool_targeting = sid_ctx.get(SID_POOL_TARGETING_KEY, {}) or {}
    if not isinstance(pool_targeting, dict):
        return None

    targeting = pool_targeting.get(str(pool_id), None)
    if not isinstance(targeting, dict):
        return None

    area_codes = targeting.get("area_codes", None)
    if not area_codes:
        return None

    return dict(
        area_codes=area_codes,
        source=targeting.get("source", None),
        updated_at=targeting.get("updated_at", None),
    )


def set_sid_pool_targeting(pool_api, pool_id, sid, target_area_codes, source):
    if not pool_api or not sid or not source:
        return

    if not target_area_codes:
        return

    sid_ctx = pool_api.get_user_context("sid", sid) or {}
    pool_targeting = sid_ctx.get(SID_POOL_TARGETING_KEY, {}) or {}
    if not isinstance(pool_targeting, dict):
        pool_targeting = {}

    pool_targeting[str(pool_id)] = dict(
        area_codes=target_area_codes,
        source=source,
        updated_at=int(time.time()),
    )
    sid_ctx[SID_POOL_TARGETING_KEY] = pool_targeting
    pool_api.set_user_context("sid", sid, sid_ctx)


def get_area_code_from_number(number):
    if number is None:
        return None

    digits = "".join(ch for ch in str(number) if ch.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]

    if len(digits) != 10:
        return None

    return digits[:3]


def _finalize_target_area_codes(
    context_targeting, sid_targeting, geoip_targeting, number
):
    base_targeting = context_targeting or sid_targeting or geoip_targeting or {}
    target_area_codes = list(base_targeting.get("area_codes", []) or [])
    requested_number_area_code = get_area_code_from_number(number)

    if requested_number_area_code:
        target_area_codes = [requested_number_area_code] + [
            area_code
            for area_code in target_area_codes
            if area_code != requested_number_area_code
        ]

    sid_targeting_to_cache = context_targeting or geoip_targeting
    return (target_area_codes or None), sid_targeting_to_cache


def _get_pre_geoip_targeting(pool_api, pool_id, context):
    inputs = _extract_url_targeting_inputs(context)
    context_targeting = None
    if inputs:
        url, qs, loc_physical, loc_interest, _, source_prefix = inputs
        if loc_physical or loc_interest:
            context_targeting = _resolve_criteria_targeting(
                url, qs, loc_physical, loc_interest, source_prefix
            )

    sid_targeting = None
    if not context_targeting:
        sid_targeting = get_sid_pool_targeting(pool_api, pool_id, context.get("sid"))
        if sid_targeting:
            latest_context = context.get("latest_context", None)
            if isinstance(latest_context, dict):
                latest_context["area_code_source"] = "sid_cache"

    return context_targeting, sid_targeting, inputs


def get_target_area_codes(pool_api, pool_id, context, number=None):
    context_targeting, sid_targeting, inputs = _get_pre_geoip_targeting(
        pool_api, pool_id, context
    )
    geoip_targeting = None

    if not context_targeting and not sid_targeting and inputs:
        geoip_targeting = _get_geoip_targeting_from_inputs(
            context, inputs, allow_geoip=True
        )
        if (
            geoip_targeting
            and geoip_targeting.get("source") not in GEOIP_TARGETING_SOURCES
        ):
            geoip_targeting = None

    return _finalize_target_area_codes(
        context_targeting, sid_targeting, geoip_targeting, number
    )


async def async_get_target_area_codes(pool_api, pool_id, context, number=None):
    context_targeting, sid_targeting, inputs = _get_pre_geoip_targeting(
        pool_api, pool_id, context
    )
    geoip_targeting = None

    if not context_targeting and not sid_targeting and inputs:
        geoip_targeting = await _async_get_geoip_targeting_from_inputs(
            context, inputs, allow_geoip=True
        )
        if (
            geoip_targeting
            and geoip_targeting.get("source") not in GEOIP_TARGETING_SOURCES
        ):
            geoip_targeting = None

    return _finalize_target_area_codes(
        context_targeting, sid_targeting, geoip_targeting, number
    )


def _lease_pool_number_with_targets(
    pool_api,
    pool_id,
    context,
    target_area_codes,
    sid_targeting_to_cache,
    number=None,
    request=None,
):
    try:
        number_res = pool_api.lease_number(
            pool_id,
            context,
            target_number=number,
            target_area_codes=target_area_codes,
            renew=True if number else False,
        )
        if sid_targeting_to_cache:
            set_sid_pool_targeting(
                pool_api,
                pool_id,
                context.get("sid", None),
                sid_targeting_to_cache.get("area_codes", None),
                sid_targeting_to_cache.get("source", None),
            )
        res = dict(status=NumberPoolResponseStatus.SUCCESS, number=number_res, msg=None)
    except NumberPoolEmpty as e:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            number=None,
            msg=NumberPoolResponseMessages.EMPTY,
        )
        rb_error(f"NumberPoolEmpty: pool ID {pool_id}: {str(e)}", request=request)
    except SessionNumberUnavailable as e:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            number=None,
            msg=NumberPoolResponseMessages.NUMBER_UNAVAILABLE,
        )
        rb_warning(
            f"SessionNumberUnavailable: pool ID {pool_id}: {str(e)}", request=request
        )
    except NumberNotFound as e:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            number=None,
            msg=NumberPoolResponseMessages.NOT_FOUND,
        )
        rb_warning(f"NumberNotFound: pool ID {pool_id}: {str(e)}", request=request)
    except NumberMaxRenewalExceeded as e:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            number=None,
            msg=NumberPoolResponseMessages.MAX_RENEWAL,
        )
    res["pool_id"] = pool_id
    return res


def get_pool_number(pool_api, pool_id, context, number=None, request=None):
    if not pool_api:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            pool_id=None,
            number=None,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
        warn(res)
        return res

    target_area_codes = None
    sid_targeting_to_cache = None
    if pool_api.is_area_code_pool(pool_id):
        target_area_codes, sid_targeting_to_cache = get_target_area_codes(
            pool_api, pool_id, context, number=number
        )

    return _lease_pool_number_with_targets(
        pool_api,
        pool_id,
        context,
        target_area_codes,
        sid_targeting_to_cache,
        number=number,
        request=request,
    )


async def async_get_pool_number(pool_api, pool_id, context, number=None, request=None):
    if not pool_api:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            pool_id=None,
            number=None,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
        warn(res)
        return res

    target_area_codes = None
    sid_targeting_to_cache = None
    if pool_api.is_area_code_pool(pool_id):
        target_area_codes, sid_targeting_to_cache = await async_get_target_area_codes(
            pool_api, pool_id, context, number=number
        )

    return await run_in_threadpool(
        _lease_pool_number_with_targets,
        pool_api,
        pool_id,
        context,
        target_area_codes,
        sid_targeting_to_cache,
        number=number,
        request=request,
    )


def set_pool_cookie(response, data, headers, max_age=POOL_COOKIE_MAX_AGE):
    dbg(f"Setting pool cookie: {data}")
    response.set_cookie(
        **zar_cookie_params(
            POOL_COOKIE_NAME,
            json.dumps(data),
            headers,
            max_age=max_age,
        )
    )


def _prepare_pool_request(zar, props, cookie, headers, request):
    use_pool = False
    pool_sesh = {}
    pool_id = props.get("pool_id", None)
    if not pool_id:
        dbg("No pool ID on request")
        return None

    pool_id = int(pool_id)
    pool_context = props.get("pool_context", None) or {}

    if cookie:
        try:
            pool_sesh = json.loads(cookie)
            use_pool = pool_sesh["enabled"]
        except Exception as e:
            rb_warning(
                f"Could not parse pool cookie: {cookie}: {str(e)}", request=request
            )
    else:
        parsed = urlparse(props.get("url") or "")
        qs = parse_qs(parsed.query)
        pl = qs.get("pl", None)
        if pl and str(pl[0]) == "1":
            use_pool = True

    if not use_pool:
        dbg(f"pool_id={pool_id} use_pool=False")
        return None

    vid, sid, _ = get_zar_ids(zar)
    pool_number = None

    if pool_sesh and str(pool_id) in (pool_sesh.get("numbers") or {}):
        sesh_result = pool_sesh["numbers"][str(pool_id)]
        if sesh_result.get("status") != NumberPoolResponseStatus.SUCCESS:
            warn(f"Ignoring cached unsuccessful pool result: {sesh_result}")
            pool_sesh["numbers"].pop(str(pool_id), None)
        elif sesh_result.get("number"):
            pool_number = sesh_result["number"]

    request_context = get_pool_context(
        vid,
        sid,
        zar["sid"].get("origReferrer", None),
        pool_context,
        headers,
    )
    return pool_id, sid, pool_sesh, pool_number, request_context


def _finish_pool_request(
    pool_id, sid, pool_sesh, pool_resp, props, headers, response, start
):
    dbg(f"{sid}: {pool_resp}")

    # NOTE: numeric pool IDs get coerced to str in json.dumps, so we need to
    # to read and write as str when dealing with the cookie value.
    if not pool_sesh:
        pool_sesh = dict(enabled=True, numbers={})

    if pool_resp["status"] == NumberPoolResponseStatus.SUCCESS:
        pool_sesh.setdefault("numbers", {})[str(pool_id)] = pool_resp
    else:
        pool_sesh.setdefault("numbers", {}).pop(str(pool_id), None)

    max_age = props.get("pool_max_age", POOL_COOKIE_MAX_AGE)
    set_pool_cookie(response, pool_sesh, headers, max_age=max_age)

    dbg(f"took: {time.time() - start:0.3f}s")
    return pool_resp


def handle_pool_request(zar, props, cookie, headers, request, response):
    start = time.time()
    prepared = _prepare_pool_request(zar, props, cookie, headers, request)
    if not prepared:
        return None

    pool_id, sid, pool_sesh, pool_number, request_context = prepared
    global pool_api
    pool_resp = get_pool_number(
        pool_api, pool_id, request_context, number=pool_number, request=request
    )
    return _finish_pool_request(
        pool_id, sid, pool_sesh, pool_resp, props, headers, response, start
    )


async def async_handle_pool_request(zar, props, cookie, headers, request, response):
    start = time.time()
    prepared = _prepare_pool_request(zar, props, cookie, headers, request)
    if not prepared:
        return None

    pool_id, sid, pool_sesh, pool_number, request_context = prepared
    global pool_api
    pool_resp = await async_get_pool_number(
        pool_api, pool_id, request_context, number=pool_number, request=request
    )
    return _finish_pool_request(
        pool_id, sid, pool_sesh, pool_resp, props, headers, response, start
    )


@router.post("/page", response_model=Dict[str, Any])
async def page(
    body: PageRequestBody,
    request: Request,
    response: Response,
    _zar_sid: Optional[str] = Cookie(None),
    _zar_cid: Optional[str] = Cookie(None),
    _zar_pool: Optional[str] = Cookie(None),
) -> Dict[str, Any]:
    start = time.time()
    body = dict(body)
    if settings.DEBUG:
        print_request(request.headers, body)
    headers = extract_header_params(request.headers)
    _zar_sid, _zar_cid, _zar_pool = unquote_cookies(_zar_sid, _zar_cid, _zar_pool)

    body["properties"] = body["properties"] or {}
    if body["properties"].get("is_bot", False) and not settings.ALLOW_BOTS:
        info(f"skipping bot: {headers['user_agent']}")
        return {}

    if "referrer" in body["properties"]:
        headers["document_referrer"] = body["properties"]["referrer"]

    zar = body["properties"].get("zar", {}) or {}
    zar = get_zar_dict(
        zar,
        headers,
        sid_cookie=_zar_sid,
        cid_cookie=_zar_cid,
        url=body["properties"].get("url", None),
    )
    vid, sid, cid = get_zar_ids(zar)

    if zar.get("session_reset", False):
        _zar_pool = None

    pool_data = None
    try:
        pool_data = await async_handle_pool_request(
            zar, body["properties"], _zar_pool, headers, request, response
        )
        if pool_data and pool_api:
            sid_ctx = pool_api.get_user_context("sid", sid)
            if sid_ctx:
                pool_data["sid_ctx"] = sid_ctx
            body["properties"]["pool_data"] = pool_data
        elif pool_data:
            body["properties"]["pool_data"] = pool_data
    except Exception as e:
        rb_error(f"handle_pool_request failed: {str(e)}", request=request)

    stmt = insert(models.Page).values(
        vid=vid,
        sid=sid,
        cid=cid,
        uid=body["userId"],
        host=headers["host"],
        ip=headers["ip"],
        user_agent=headers["user_agent"],
        referer=headers["referer"],
        properties=json.dumps(body["properties"]),
    )
    async with database.connection() as conn:
        pk = await conn.execute(query=stmt)

    response.set_cookie(
        **zar_cookie_params(
            SID_COOKIE_NAME,
            json.dumps(zar["sid"]),
            headers,
            max_age=SID_COOKIE_MAX_AGE,
        )
    )
    response.set_cookie(
        **zar_cookie_params(
            CID_COOKIE_NAME,
            json.dumps(zar["cid"]),
            headers,
            max_age=CID_COOKIE_MAX_AGE,
        )
    )
    dbg(f"took: {time.time() - start:0.3f}s")
    return dict(vid=vid, sid=sid, cid=cid, id=pk, pool_data=pool_data)


@router.post("/track", response_model=Dict[str, Any])
async def track(
    request: Request,
    _zar_sid: Optional[str] = Cookie(None),
    _zar_cid: Optional[str] = Cookie(None),
    body_data: dict = Depends(deps.get_body_data),
):
    start = time.time()
    text_response = False
    if "text/plain" in request.headers["content-type"]:
        text_response = True

    try:
        body = TrackRequestBody(**body_data)
    except ValidationError as e:
        warn(body_data)
        raise HTTPException(status_code=422, detail="TrackRequestBody: " + str(e))

    body = dict(body)
    if settings.DEBUG:
        print_request(request.headers, body)
    headers = extract_header_params(request.headers)

    body["properties"] = body["properties"] or {}
    if body["properties"].get("is_bot", False) and not settings.ALLOW_BOTS:
        info(f"skipping bot: {headers['user_agent']}")
        return {}

    if "referrer" in body["properties"]:
        headers["document_referrer"] = body["properties"]["referrer"]

    _zar_sid, _zar_cid = unquote_cookies(_zar_sid, _zar_cid)
    zar = body["properties"].get("zar", {})
    zar = get_zar_dict(
        zar, headers, sid_cookie=_zar_sid, cid_cookie=_zar_cid, create=False
    )
    vid, sid, cid = get_zar_ids(zar)
    if "zar" in body["properties"]:
        # Can get this data from the page/visit info
        del body["properties"]["zar"]

    stmt = insert(models.Track).values(
        event=body["event"],
        vid=vid,
        sid=sid,
        cid=cid,
        uid=body["userId"],
        host=headers["host"],
        ip=headers["ip"],
        user_agent=headers["user_agent"],
        referer=headers["referer"],
        properties=json.dumps(body["properties"]),
    )
    async with database.connection() as conn:
        pk = await conn.execute(query=stmt)

    dbg(f"took: {time.time() - start:0.3f}s")
    if text_response:
        # Assume it was a beacon call
        return Response(status_code=HTTP_204_NO_CONTENT)

    # pk = res.inserted_primary_key[0] if res.inserted_primary_key else None
    resp = dict(id=pk)
    return JSONResponse(content=resp)


@router.get("/noscript", response_model=Dict[str, Any])
async def noscript(
    request: Request,
    _zar_sid: Optional[str] = Cookie(None),
    _zar_cid: Optional[str] = Cookie(None),
    conn=Depends(deps.get_conn),
) -> Dict[str, Any]:
    if settings.DEBUG:
        print_request(request.headers, None)
    headers = extract_header_params(request.headers)

    _zar_sid, _zar_cid = unquote_cookies(_zar_sid, _zar_cid)
    zar = get_zar_dict({}, headers, sid_cookie=_zar_sid, cid_cookie=_zar_cid)
    props = dict(
        noscript=True,
        url=str(request.url),
        zar=zar,
    )

    vid, sid, cid = get_zar_ids(zar)

    stmt = insert(models.Page).values(
        vid=vid,
        sid=sid,
        cid=cid,
        uid=None,
        host=headers["host"],
        ip=headers["ip"],
        user_agent=headers["user_agent"],
        referer=headers["referer"],
        properties=json.dumps(props),
    )
    pk = await conn.execute(query=stmt)
    return dict(id=pk)


@router.post("/number_pool", response_model=Dict[str, Any])
def number_pool(
    body: NumberPoolRequestBody,
    request: Request,
    response: Response,
    _zar_sid: Optional[str] = Cookie(None),
    _zar_cid: Optional[str] = Cookie(None),
    _zar_pool: Optional[str] = Cookie(None),
) -> Dict[str, Any]:
    start = time.time()
    body = dict(body)
    if settings.DEBUG:
        print_request(request.headers, body)
    headers = extract_header_params(request.headers)
    _zar_sid, _zar_cid, _zar_pool = unquote_cookies(_zar_sid, _zar_cid, _zar_pool)

    body["properties"] = body["properties"] or {}
    if body["properties"].get("is_bot", False) and not settings.ALLOW_BOTS:
        warn(f"skipping bot: {headers['user_agent']}")
        return {}

    renew = False
    if body["number"]:
        renew = True

    if renew and (not _zar_pool):
        # The cookie is set on the first call either in this endpoint or page().
        # If it's missing, it must have expired.
        warn(f"number session expired: {body['properties']}")
        return dict(
            status=NumberPoolResponseStatus.ERROR,
            number=None,
            msg=NumberPoolResponseMessages.EXPIRED,
        )

    zar = body["properties"].get("zar", {}) or {}
    zar = get_zar_dict(
        zar, headers, sid_cookie=_zar_sid, cid_cookie=_zar_cid, create=False
    )
    vid, sid, _ = get_zar_ids(zar)

    if not sid:
        warn(f"No SID: zar:{zar} cookie:{_zar_sid}")
        return dict(
            status=NumberPoolResponseStatus.ERROR,
            number=None,
            msg=NumberPoolResponseMessages.NO_SID,
        )

    pool_id = body["pool_id"]
    number = body["number"] or None
    context = body["context"] or {}
    origRef = zar["sid"].get("origReferrer", None)
    request_context = get_pool_context(vid, sid, origRef, context, headers)

    global pool_api
    res = get_pool_number(
        pool_api, pool_id, request_context, number=number, request=request
    )

    pool_sesh = None
    if _zar_pool:
        try:
            pool_sesh = json.loads(_zar_pool)
        except Exception as e:
            rb_warning(
                f"Could not parse pool cookie: {_zar_pool}: {str(e)}", request=request
            )
    if not isinstance(pool_sesh, dict):
        pool_sesh = dict(enabled=True, numbers={})
    pool_sesh.setdefault("enabled", True)
    numbers = pool_sesh.setdefault("numbers", {})
    pool_id_key = str(pool_id)

    should_update_cookie = False
    if not renew:
        if res["status"] == NumberPoolResponseStatus.SUCCESS:
            numbers[pool_id_key] = dict(res)
            should_update_cookie = True
        elif pool_id_key in numbers:
            numbers.pop(pool_id_key, None)
            should_update_cookie = True
    else:
        existing_entry = numbers.get(pool_id_key) or {}
        if res["status"] == NumberPoolResponseStatus.SUCCESS:
            if existing_entry.get("number") != res.get("number"):
                numbers[pool_id_key] = dict(res)
                should_update_cookie = True
        elif pool_id_key in numbers:
            numbers.pop(pool_id_key, None)
            should_update_cookie = True

    if should_update_cookie:
        max_age = body["properties"].get("pool_max_age", POOL_COOKIE_MAX_AGE)
        set_pool_cookie(response, pool_sesh, headers, max_age=max_age)

    if pool_api:
        sid_ctx = pool_api.get_user_context("sid", sid)
        if sid_ctx:
            res["sid_ctx"] = sid_ctx

    info(f"took: {time.time() - start:0.3f}s, {res}")
    return res


@router.post("/update_number", response_model=Dict[str, Any])
def update_number(
    body: UpdateNumberRequestBody,
    request: Request,
    _zar_sid: Optional[str] = Cookie(None),
    _zar_cid: Optional[str] = Cookie(None),
    _zar_pool: Optional[str] = Cookie(None),
) -> Dict[str, Any]:
    start = time.time()
    body = dict(body)
    if settings.DEBUG:
        print_request(request.headers, body)
    headers = extract_header_params(request.headers)
    _zar_sid, _zar_cid, _zar_pool = unquote_cookies(_zar_sid, _zar_cid, _zar_pool)

    body["properties"] = body["properties"] or {}
    if body["properties"].get("is_bot", False) and not settings.ALLOW_BOTS:
        warn(f"skipping bot: {headers['user_agent']}")
        return {}

    zar = body["properties"].get("zar", {}) or {}
    zar = get_zar_dict(
        zar, headers, sid_cookie=_zar_sid, cid_cookie=_zar_cid, create=False
    )
    vid, sid, _ = get_zar_ids(zar)

    if not sid:
        warn(f"No SID: zar:{zar} cookie:{_zar_sid}")
        return dict(
            status=NumberPoolResponseStatus.ERROR,
            number=None,
            msg=NumberPoolResponseMessages.NO_SID,
        )

    global pool_api
    if not pool_api:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            number=None,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
        rb_warning(res, request=request)
        return res

    pool_id = body["pool_id"]
    number = body["number"]
    context = body["context"]
    origRef = zar["sid"].get("origReferrer", None)
    request_context = get_pool_context(vid, sid, origRef, context, headers)

    try:
        res = pool_api.update_number(pool_id, number, request_context, merge=True)
    except NumberPoolUnavailable as e:
        rb_warning(
            f"NumberPoolUnavailable: pool ID {pool_id}: {str(e)}", request=request
        )
        return dict(
            status=NumberPoolResponseStatus.ERROR,
            number=None,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )

    info(f"took: {time.time() - start:0.3f}s, {pool_id} / {number}")
    # NOTE: this is inconsistent with other endpoints that return results in the msg
    return dict(status=NumberPoolResponseStatus.SUCCESS, context=res, msg=None)


@router.get("/get_user_context", response_model=Dict[str, Any])
def get_user_context(
    request: Request, params: GetUserContextRequestParams = Depends()
) -> Dict[str, Any]:
    params = dict(params)
    key = params.get("key", None)
    if (not settings.DEBUG) and ((not key) or (key != settings.NUMBER_POOL_KEY)):
        raise HTTPException(status_code=403, detail="Forbidden")
    if settings.DEBUG:
        print_request(request.headers, None)

    global pool_api
    if not pool_api:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
        rb_warning(res, request=request)
        return res

    user_id = params["user_id"]
    id_type = params["id_type"]
    ctx = pool_api.get_user_context(id_type, user_id)
    return dict(status=NumberPoolResponseStatus.SUCCESS, msg=ctx)


@router.post("/update_user_context", response_model=Dict[str, Any])
def update_user_context(
    body: UpdateUserContextRequestBody, request: Request
) -> Dict[str, Any]:
    body = dict(body)
    key = body.get("key", None)
    if (not settings.DEBUG) and ((not key) or (key != settings.NUMBER_POOL_KEY)):
        raise HTTPException(status_code=403, detail="Forbidden")
    if settings.DEBUG:
        print_request(request.headers, body)

    global pool_api
    if not pool_api:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
        rb_warning(res, request=request)
        return res

    user_id = body["user_id"]
    id_type = body["id_type"]
    context = body["context"]
    ctx = pool_api.update_user_context(id_type, user_id, context)
    return dict(status=NumberPoolResponseStatus.SUCCESS, msg=ctx)


@router.get("/remove_user_context", response_model=Dict[str, Any])
def remove_user_context(
    request: Request, params: RemoveUserContextRequestParams = Depends()
) -> Dict[str, Any]:
    params = dict(params)
    key = params.get("key", None)
    if (not settings.DEBUG) and ((not key) or (key != settings.NUMBER_POOL_KEY)):
        raise HTTPException(status_code=403, detail="Forbidden")
    if settings.DEBUG:
        print_request(request.headers, None)

    global pool_api
    if not pool_api:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
        rb_warning(res, request=request)
        return res

    user_id = params["user_id"]
    id_type = params["id_type"]
    pool_api.remove_user_context(id_type, user_id)
    return dict(status=NumberPoolResponseStatus.SUCCESS, msg=None)


@router.get("/get_static_number_context", response_model=Dict[str, Any])
def get_static_number_context(
    request: Request, params: GetStaticNumberContextRequestParams = Depends()
) -> Dict[str, Any]:
    params = dict(params)
    key = params.get("key", None)
    if (not settings.DEBUG) and ((not key) or (key != settings.NUMBER_POOL_KEY)):
        raise HTTPException(status_code=403, detail="Forbidden")
    if settings.DEBUG:
        print_request(request.headers, None)

    global pool_api
    if not pool_api:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
        rb_warning(res, request=request)
        return res

    number = params["number"]
    ctx = pool_api.get_static_number_context(number)
    if not ctx:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.NOT_FOUND,
        )
        warn(res)
        return res

    return dict(status=NumberPoolResponseStatus.SUCCESS, msg=ctx)


@router.post("/set_static_number_contexts", response_model=Dict[str, Any])
def set_static_number_contexts(
    body: SetStaticNumberContextsRequestBody, request: Request
) -> Dict[str, Any]:
    body = dict(body)
    key = body.get("key", None)
    if (not settings.DEBUG) and ((not key) or (key != settings.NUMBER_POOL_KEY)):
        raise HTTPException(status_code=403, detail="Forbidden")
    if settings.DEBUG:
        print_request(request.headers, body)

    global pool_api
    if not pool_api:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
        rb_warning(res, request=request)
        return res

    for ctx in body["contexts"]:
        number = ctx.number
        context = ctx.context
        pool_api.set_static_number_context(number, context)

    return dict(status=NumberPoolResponseStatus.SUCCESS, msg=None)


async def save_call_enrichment(call_id, call_from, call_to, from_zip, enrichment):
    trestle_data = enrichment.get("data")
    values = dict(
        call_id=call_id,
        call_from=call_from,
        call_to=call_to,
        status=enrichment["status"],
        from_zip=from_zip,
        trusted_zip=enrichment.get("trusted_zip"),
        trust_reason=enrichment.get("trust_reason"),
        properties=(json.dumps({"trestle": trestle_data}) if trestle_data else None),
        latency_ms=enrichment.get("latency_ms"),
        from_cache=bool(enrichment.get("from_cache", False)),
    )
    stmt = mysql_insert(models.CallEnrichment).values(**values)
    stmt = stmt.on_duplicate_key_update(
        call_from=values["call_from"],
        call_to=values["call_to"],
        status=values["status"],
        from_zip=values["from_zip"],
        trusted_zip=values["trusted_zip"],
        trust_reason=values["trust_reason"],
        properties=values["properties"],
        latency_ms=values["latency_ms"],
        from_cache=values["from_cache"],
        updated_at=func.now(),
    )
    try:
        async with database.connection() as conn:
            await conn.execute(query=stmt)
    except Exception as e:
        warn(f"Failed to save call enrichment for {call_id}: {str(e)}")


def _get_latest_context_zip(latest_ctx):
    if not isinstance(latest_ctx, dict):
        return None
    # User-specified ZIP on the page/form takes precedence over inferred pool Best Zip.
    specified_zip = latest_ctx.get("Zip")
    if isinstance(specified_zip, str):
        specified_zip = specified_zip.strip()
    if specified_zip:
        return specified_zip
    if settings.POOL_CONTEXT_ZIP_KEY:
        return rgetkey(latest_ctx, settings.POOL_CONTEXT_ZIP_KEY, None)
    return None


async def add_trestle_enrichment(
    user_ctx,
    ctx,
    call_id,
    call_from,
    call_to,
    from_zip,
    user_area_code,
    cache_conn,
):
    if not settings.TRESTLE_API_KEY:
        return user_ctx

    existing_user_ctx = user_ctx or (ctx or {}).get("user_context", {})
    user_zip = None
    if existing_user_ctx and settings.USER_CONTEXT_ZIP_KEY:
        user_zip = rgetkey(existing_user_ctx, settings.USER_CONTEXT_ZIP_KEY, None)

    latest_ctx = (ctx or {}).get("request_context", {}).get("latest_context", {})
    pool_zip = _get_latest_context_zip(latest_ctx)

    if user_zip or pool_zip:
        return user_ctx

    try:
        enrichment = await run_in_threadpool(
            get_trestle_enrichment,
            call_from,
            from_zip,
            user_area_code,
            settings.TRESTLE_API_KEY,
            cache_conn,
        )
    except Exception as e:
        warn(f"Trestle caller ZIP enrichment failed for {call_from}: {str(e)}")
        enrichment = dict(
            data=None,
            status="internal_error",
            trusted_zip=None,
            trust_reason="not_applicable",
            latency_ms=None,
            from_cache=False,
        )

    await save_call_enrichment(call_id, call_from, call_to, from_zip, enrichment)

    trestle_data = enrichment.get("data")
    trestle_zip = enrichment.get("trusted_zip")
    if trestle_data:
        ctx["trestle"] = trestle_data

    if not (trestle_zip and settings.USER_CONTEXT_TRESTLE_ZIP_KEY):
        return user_ctx

    user_ctx = dict(user_ctx or {})
    user_ctx[settings.USER_CONTEXT_TRESTLE_ZIP_KEY] = trestle_zip
    return user_ctx


def _normalize_call_number(number):
    if not number:
        return number
    digits = "".join(ch for ch in str(number) if ch.isdigit())
    if not digits:
        return str(number).strip()
    if len(digits) == 11 and digits.startswith("1"):
        return digits[1:]
    return digits


@router.post("/track_call", response_model=Dict[str, Any])
async def track_call(
    body: TrackCallRequestBody,
    request: Request,
) -> Dict[str, Any]:
    body = dict(body)
    key = body.get("key", None)
    if (not settings.DEBUG) and ((not key) or (key != settings.NUMBER_POOL_KEY)):
        raise HTTPException(status_code=403, detail="Forbidden")
    if settings.DEBUG:
        print_request(request.headers, body)

    global pool_api
    if not pool_api:
        res = dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
        rb_warning(res, request=request)
        return res

    call_to = _normalize_call_number(body["call_to"])
    call_from = _normalize_call_number(body["call_from"])
    user_area_code = call_from[:3]

    pool_ctx = pool_api.get_pool_number_context(call_to)
    route_ctx = pool_api.get_cached_route_context(call_from, call_to)
    user_ctx = pool_api.get_user_context("phone", call_from)
    from_route_cache = False
    has_cached_route = True if route_ctx else False
    ctx = None

    # Populate the user context with the area code distance if possible
    if (
        user_ctx
        and settings.USER_CONTEXT_ZIP_KEY
        and rgetkey(user_ctx, settings.USER_CONTEXT_ZIP_KEY, None)
    ):
        user_zip = rgetkey(user_ctx, settings.USER_CONTEXT_ZIP_KEY, None)
        try:
            user_zip_dist = zip_to_area_code_distance(user_zip, user_area_code)
            if user_zip_dist is not None:
                user_ctx["zip_to_area_code_distance"] = user_zip_dist
        except Exception as e:
            rb_warning(
                f"Failed to calculate zip {user_zip} to area code {user_area_code} distance: {str(e)}",
                request=request,
            )

    if not (pool_ctx or route_ctx):
        # Check if this is a static number with context
        static_ctx = pool_api.get_static_number_context(call_to)
        if static_ctx:
            ctx = dict(static_context=static_ctx, has_cached_route=has_cached_route)
            user_ctx = await add_trestle_enrichment(
                user_ctx,
                ctx,
                body["call_id"],
                call_from,
                call_to,
                body.get("from_zip"),
                user_area_code,
                pool_api.conn,
            )
            if user_ctx:
                ctx["user_context"] = user_ctx
            info(f"{call_from} -> {call_to}: found static number context")
            return dict(status=NumberPoolResponseStatus.SUCCESS, msg=ctx)

    sid = None
    sid_mismatch = False
    if (not pool_ctx) and route_ctx:
        # No active context found for this tracking number but we have a cached
        # context from this user calling this number before.
        ctx = route_ctx
        from_route_cache = True
        pool_id = route_ctx.get("pool_id")
        if pool_id is not None and route_ctx.get("request_context"):
            sid = pool_api._get_session_id(pool_id, route_ctx["request_context"])
    elif pool_ctx and not route_ctx:
        ctx = pool_ctx
        pool_id = pool_ctx["pool_id"]
        sid = pool_api._get_session_id(pool_id, pool_ctx["request_context"])
    elif pool_ctx and route_ctx:
        # There is an active context and a cached context. If the SID of number context
        # and route context match, its the same user and we use the updated context.
        pool_id = pool_ctx["pool_id"]
        number_sid = pool_api._get_session_id(pool_id, pool_ctx["request_context"])
        route_sid = pool_api._get_session_id(pool_id, route_ctx["request_context"])
        if number_sid == route_sid:
            # Same session, use direct number ctx since it may be more up to date
            ctx = pool_ctx
            sid = number_sid
        else:
            # Different session...
            sid_mismatch = True
            if pool_api.is_same_ip_user_agent(
                pool_id, pool_ctx["request_context"], route_ctx["request_context"]
            ):
                ctx = pool_ctx
                sid = number_sid
                warn(
                    f"{call_from} -> {call_to}: different sid but same IP/user agent, using number context"
                )
            else:
                ctx = route_ctx
                from_route_cache = True
                sid = route_sid
                warn(
                    f"{call_from} -> {call_to}: different sid and different IP/user agent, using route context"
                )

    if not ctx:
        if user_ctx:
            ctx = dict(has_cached_route=has_cached_route)
            user_ctx = await add_trestle_enrichment(
                user_ctx,
                ctx,
                body["call_id"],
                call_from,
                call_to,
                body.get("from_zip"),
                user_area_code,
                pool_api.conn,
            )
            ctx["user_context"] = user_ctx
            res = dict(status=NumberPoolResponseStatus.SUCCESS, msg=ctx)
            warn(f"{call_from} -> {call_to}: only found user context")
        else:
            res = dict(
                status=NumberPoolResponseStatus.ERROR,
                msg=NumberPoolResponseMessages.NOT_FOUND,
            )
            warn(f"{call_from} -> {call_to}: {res}")
        return res

    # Populate the final context with the area code distance if possible
    latest_ctx = ctx.get("request_context", {}).get("latest_context", {})
    ctx_zip = _get_latest_context_zip(latest_ctx)
    if ctx_zip:
        try:
            ctx_zip_dist = zip_to_area_code_distance(ctx_zip, user_area_code)
            if ctx_zip_dist is not None:
                latest_ctx["zip_to_area_code_distance"] = ctx_zip_dist
        except Exception as e:
            rb_warning(
                f"Failed to calculate zip {ctx_zip} to area code {user_area_code} distance: {str(e)}",
                request=request,
            )

    user_ctx = await add_trestle_enrichment(
        user_ctx,
        ctx,
        body["call_id"],
        call_from,
        call_to,
        body.get("from_zip"),
        user_area_code,
        pool_api.conn,
    )

    if sid:
        # We maintain a separate user context by sid that site sessions can use.
        pool_api.update_user_context(
            "sid",
            sid,
            {
                "last_called_number": call_to,
                "last_called_time": int(time.time()),
            },
        )

    if user_ctx:
        ctx["user_context"] = user_ctx

    ctx.setdefault("sid_mismatch", sid_mismatch)
    pool_api.set_cached_route_context(call_from, call_to, ctx)

    ctx["has_cached_route"] = has_cached_route
    seconds_since_renewal = pool_api._number_context_age(ctx)
    distinct_callers = pool_api.track_lease_caller(call_to, ctx, call_from)
    ctx["distinct_lease_callers"] = distinct_callers
    ctx["suspicious_call"] = distinct_callers >= FLAG_DISTINCT_CALLERS_LIMIT or (
        seconds_since_renewal >= FLAG_CONTEXT_AGE_LIMIT and not from_route_cache
    )
    ctx["context_expired"] = pool_api._number_context_expired(ctx)
    ctx["seconds_since_renewal"] = seconds_since_renewal
    ctx["stir_validation"] = body.get("stir_validation")
    ctx_json = json.dumps(ctx)

    insert_stmt = insert(models.TrackCall).values(
        call_id=body["call_id"],
        sid=ctx.get("request_context", {}).get("sid", None),
        call_from=call_from,
        call_to=call_to,
        number_context=ctx_json,
        from_route_cache=from_route_cache,
    )

    try:
        async with database.connection() as conn:
            await conn.execute(query=insert_stmt)
    except Exception as e:
        rb_error(f"Failed to save TrackCall record: {str(e)}", request=request)
        return dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.INTERNAL_ERROR,
        )

    response_ctx = ctx.copy()
    response_ctx.pop("stir_validation", None)
    return dict(status=NumberPoolResponseStatus.SUCCESS, msg=response_ctx)


@router.get("/refresh_number_pool_conn", response_model=Dict[str, Any])
def refresh_number_pool_conn(request: Request, key: str = None) -> Dict[str, Any]:
    if (not settings.DEBUG) and ((not key) or (key != settings.NUMBER_POOL_KEY)):
        raise HTTPException(status_code=403, detail="Forbidden")
    global pool_api
    if not pool_api:
        return dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
    try:
        pool_api.refresh_conn()
    except NumberPoolUnavailable as e:
        rb_warning(f"NumberPoolUnavailable: {str(e)}", request=request)
        return dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
    return dict(status=NumberPoolResponseStatus.SUCCESS, msg=None)


@router.get("/init_number_pools", response_model=Dict[str, Any])
def init_number_pools(
    request: Request, key: str = None, pool_id: int = None
) -> Dict[str, Any]:
    if (not settings.DEBUG) and ((not key) or (key != settings.NUMBER_POOL_KEY)):
        raise HTTPException(status_code=403, detail="Forbidden")
    global pool_api
    if not pool_api:
        return dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
    pool_ids = [pool_id] if pool_id else None
    res = pool_api.init_pools(pool_ids=pool_ids)
    return dict(status=NumberPoolResponseStatus.SUCCESS, msg=json.dumps(res))


@router.get("/reset_pool", response_model=Dict[str, Any])
def reset_pool(
    request: Request, pool_id: int, preserve: bool = True, key: str = None
) -> Dict[str, Any]:
    if (not settings.DEBUG) and ((not key) or (key != settings.NUMBER_POOL_KEY)):
        raise HTTPException(status_code=403, detail="Forbidden")
    global pool_api
    if not pool_api:
        return dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
    try:
        pool_api.reset_pool(pool_id, preserve=preserve)
    except NumberPoolUnavailable as e:
        rb_warning(
            f"NumberPoolUnavailable: pool ID {pool_id}: {str(e)}", request=request
        )
        return dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
    return dict(status=NumberPoolResponseStatus.SUCCESS, msg=None)


@router.get("/number_pool_stats", response_model=Dict[str, Any])
def number_pool_stats(
    request: Request, key: str = None, with_contexts: bool = False
) -> Dict[str, Any]:
    if (not settings.DEBUG) and ((not key) or (key != settings.NUMBER_POOL_KEY)):
        raise HTTPException(status_code=403, detail="Forbidden")
    global pool_api
    if not pool_api:
        return dict(
            status=NumberPoolResponseStatus.ERROR,
            msg=NumberPoolResponseMessages.POOL_UNAVAILABLE,
        )
    return pool_api.get_all_pool_stats(with_contexts=with_contexts)


@router.get("/ok")
def ok(request: Request) -> str:
    return "OK"
