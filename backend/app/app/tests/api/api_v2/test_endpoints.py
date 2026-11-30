import copy
import json
import time
from urllib.parse import quote

from fastapi.testclient import TestClient
from tlbx import st, pp

from app import models
from app.api.api_v2.endpoints import zar as zar_endpoints
from app.core.config import settings
from app.number_pool import NUMBER_POOL_CACHE_EXPIRATION, NumberPoolResponseStatus


AREA_CODE_POOL_ID = 3

SAMPLE_PAGE_REQUEST = {
    "type": "page",
    "properties": {
        "title": "Page One",
        "url": "http://localhost:8080/one?s=1",
        "pool_id": None,
        "width": 1680,
        "height": 619,
        "referrer": "http://example.com",
        "zar": {
            "vid": {
                "id": "kgwevbe3.ryqmjkrahew",
                "t": 1604071692651,
                "origReferrer": "http://localhost:8080/one",
                "isNew": True,
                "visits": 1,
            },
        },
    },
    "options": {},
    "userId": None,
    "anonymousId": "29d7dfba-47ed-4305-ad91-e0625101afbg",
    "meta": {"timestamp": 1604071694775},
}


def page(client, req=SAMPLE_PAGE_REQUEST):
    resp = client.post(f"{settings.API_V2_STR}/page", json=req)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    assert data.get("id", None)
    cookies = dict(resp.cookies)
    assert "_zar_sid" in cookies
    return resp, data


def test_options_request_page(client: TestClient) -> None:
    resp = client.options(
        f"{settings.API_V2_STR}/page",
        headers={
            "Origin": "http://localhost",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert resp.status_code == 200, resp.text
    assert "access-control-allow-methods" in resp.headers, resp.headers
    allowed_methods = resp.headers["access-control-allow-methods"]
    assert "POST" in allowed_methods
    assert "OPTIONS" in allowed_methods


def page_with_pool(client, pool_id=1, max_age=None, url=None):
    req = SAMPLE_PAGE_REQUEST.copy()
    req["properties"]["pool_id"] = pool_id
    if max_age:
        req["properties"]["pool_max_age"] = max_age
    url = url or "http://localhost:8080/one?pl=1"
    req["properties"]["url"] = url
    # It's necessary to also put certain context items in here if you want
    # it to be accessible to all pool functionality such as assessing
    # the area code.
    req["properties"]["pool_context"] = dict(url=url)
    resp, data = page(client, req=req)
    cookies = dict(resp.cookies)
    assert "_zar_pool" in cookies
    return resp, data


def reset_pool(client, pool_id=1):
    resp = client.get(
        f"{settings.API_V2_STR}/reset_pool",
        params=dict(key="abc", pool_id=pool_id, preserve=False),
    )
    assert resp.status_code == 200, resp.text


def remove_user_context(client, id_type, user_id):
    resp = client.get(
        f"{settings.API_V2_STR}/remove_user_context",
        params=dict(key="abc", user_id=user_id, id_type=id_type),
    )
    assert resp.status_code == 200, resp.text


def clear_cached_route_context(call_from, call_to):
    if not zar_endpoints.pool_api:
        return
    key = zar_endpoints.pool_api.get_cached_route_key(call_from, call_to)
    zar_endpoints.pool_api.conn.delete(key)


def clear_sid_user_context(user_id):
    if not zar_endpoints.pool_api:
        return
    zar_endpoints.pool_api.remove_user_context("sid", user_id)


def clear_sid_pool_number_mapping(pool_id, sid):
    if not zar_endpoints.pool_api:
        return
    zar_endpoints.pool_api._remove_session_number(pool_id, sid)


def test_endpoint_page_v2(client: TestClient):
    resp, data = page(client)
    sid1 = data["sid"]

    resp, data = page(client)
    sid2 = data["sid"]
    assert sid1 == sid2

    req = SAMPLE_PAGE_REQUEST.copy()
    # URL with new s= param should trigger a new session
    req["properties"]["url"] = "http://localhost:8080/one?s=2"
    resp, data = page(client, req=req)
    sid3 = data["sid"]
    assert sid1 != sid3

    # Same s= value, should not trigger a new session
    resp, data = page(client, req=req)
    sid4 = data["sid"]
    assert sid3 == sid4

    # URL with no s= param, should not trigger a new session
    req["properties"]["url"] = "http://localhost:8080/other"
    resp, data = page(client, req=req)
    sid5 = data["sid"]
    assert sid5 == sid4


# def test_endpoint_page_v2_performance(client: TestClient) -> None:
#     request_count = 1000
#     settings.DEBUG = False

#     import logging

#     logging.getLogger("databases").setLevel(logging.WARNING)
#     logging.getLogger("databases:mysql").setLevel(logging.WARNING)

#     req = copy.deepcopy(SAMPLE_PAGE_REQUEST)
#     req["properties"]["url"] = "http://localhost:8080/perf?s=1"

#     start = time.perf_counter()
#     for _ in range(request_count):
#         resp = client.post(f"{settings.API_V2_STR}/page", json=req)
#         assert resp.status_code == 200, resp.text

#     total_seconds = time.perf_counter() - start
#     requests_per_second = request_count / total_seconds if total_seconds else 0.0
#     pp(
#         {
#             "request_count": request_count,
#             "total_seconds": total_seconds,
#             "requests_per_second": requests_per_second,
#         }
#     )
#     settings.DEBUG = True


def test_endpoint_number_via_page(client: TestClient):
    resp, data = page_with_pool(client)
    assert data.get("pool_data", None) and data["pool_data"].get("number", None)


def test_endpoint_area_code_number_via_page(client: TestClient):
    pool_id = AREA_CODE_POOL_ID
    reset_pool(client, pool_id=pool_id)
    client.cookies.clear()

    # Test 9002212 (Pawtucket, RI), should get a 401 number
    url = "http://localhost:8080/one?pl=1&loc_interest_ms=&loc_physical_ms=9002212"
    resp, data = page_with_pool(client, pool_id=pool_id, url=url)
    number = data.get("pool_data", None) and data["pool_data"].get("number", None)
    print(number)
    assert number and number.startswith("401")
    reset_pool(client, pool_id=pool_id)
    client.cookies.clear()

    # Test 9002212 in loc_interest
    url = "http://localhost:8080/one?pl=1&loc_interest_ms=9002212"
    resp, data = page_with_pool(client, pool_id=pool_id, url=url)
    number = data.get("pool_data", None) and data["pool_data"].get("number", None)
    print(number)
    assert number and number.startswith("401")
    reset_pool(client, pool_id=pool_id)
    client.cookies.clear()

    # Test 9002212 in loc_physical with 1012873 (Anchorage, AK) as interest
    url = (
        "http://localhost:8080/one?pl=1&loc_physical_ms=9002212&loc_interest_ms=1012873"
    )
    resp, data = page_with_pool(client, pool_id=pool_id, url=url)
    number = data.get("pool_data", None) and data["pool_data"].get("number", None)
    print(number)
    assert number and number.startswith("401")
    reset_pool(client, pool_id=pool_id)
    client.cookies.clear()

    # Test 1018455 (Wayland, MA), should get a 339 number
    url = "http://localhost:8080/one?pl=1&loc_interest_ms=&loc_physical_ms=1018455"
    resp, data = page_with_pool(client, pool_id=pool_id, url=url)
    number = data.get("pool_data", None) and data["pool_data"].get("number", None)
    print(number)
    assert number and number.startswith("339")

    client.cookies.clear()

    # Test 1018455 (Wayland, MA) again, should get a 781 number since 339 was taken but
    # Wayland also maps to 781 as an option.
    url = "http://localhost:8080/one?pl=1&loc_interest_ms=&loc_physical_ms=1018455"
    resp, data = page_with_pool(client, pool_id=pool_id, url=url)
    number = data.get("pool_data", None) and data["pool_data"].get("number", None)
    print(number)
    assert number and number.startswith("781")

    # Test invalid ID
    url = "http://localhost:8080/one?pl=1&loc_physical_ms=XYZ"
    resp, data = page_with_pool(client, pool_id=pool_id, url=url)
    number = data.get("pool_data", None) and data["pool_data"].get("number", None)
    print(number)
    assert number

    reset_pool(client, pool_id=pool_id)
    client.cookies.clear()

    # Test valid but no area code match
    url = "http://localhost:8080/one?pl=1&loc_physical_ms=1012873"
    resp, data = page_with_pool(client, pool_id=pool_id, url=url)
    number = data.get("pool_data", None) and data["pool_data"].get("number", None)
    print(number)
    assert number

    reset_pool(client, pool_id=pool_id)
    client.cookies.clear()

    # Test bing prefix 63978 (Pawtucket, RI), should get a 401 number
    url = "http://localhost:8080/one?s=bing&pl=1&loc_physical_ms=63978"
    resp, data = page_with_pool(client, pool_id=pool_id, url=url)
    number = data.get("pool_data", None) and data["pool_data"].get("number", None)
    print(number)
    assert number and number.startswith("401")

    reset_pool(client, pool_id=pool_id)
    client.cookies.clear()

    # Test bing again with second bin ID
    url = "http://localhost:8080/one?s=bing2&pl=1&loc_physical_ms=63978"
    resp, data = page_with_pool(client, pool_id=pool_id, url=url)
    number = data.get("pool_data", None) and data["pool_data"].get("number", None)
    print(number)
    assert number and number.startswith("401")

    reset_pool(client, pool_id=pool_id)
    client.cookies.clear()

    # Set geo_mode to 2, always use physical
    # Use 9002212 in loc_physical with 1018455 (Wayland, MA) as interest
    url = "http://localhost:8080/one?pl=1&loc_physical_ms=9002212&loc_interest_ms=1018455&gm=2"
    resp, data = page_with_pool(client, pool_id=pool_id, url=url)
    number = data.get("pool_data", None) and data["pool_data"].get("number", None)
    print(number)
    assert number and number.startswith("401")

    reset_pool(client, pool_id=pool_id)
    client.cookies.clear()

    # Set geo_mode to 3, always use interest
    # Use 9002212 in loc_physical with 1018455 (Wayland, MA) as interest
    url = "http://localhost:8080/one?pl=1&loc_physical_ms=9002212&loc_interest_ms=1018455&gm=3"
    resp, data = page_with_pool(client, pool_id=pool_id, url=url)
    number = data.get("pool_data", None) and data["pool_data"].get("number", None)
    print(number)
    assert number and number.startswith("339")


SAMPLE_TRACK_REQUEST = {
    "type": "track",
    "event": "event1",
    "properties": {
        "attr1": "val1",
        "attr2": "val2",
        "url": "http://localhost:8080/one",
        "referrer": "http://localhost:8080/one",
        "zar": {
            "vid": {
                "id": "kgwevbe3.ryqmjkrahew",
                "t": 1604071692651,
                "origReferrer": "http://localhost:8080/one",
                "isNew": True,
                "visits": 1,
            },
        },
        "anonymousId": "29d7dfba-47ed-4305-ad91-e0625101afbg",
        "category": "All",
    },
    "options": {},
    "userId": None,
    "anonymousId": "29d7dfba-47ed-4305-ad91-e0625101afbg",
    "meta": {"timestamp": 1604072961820},
}


def test_endpoint_track_v2(client: TestClient) -> None:
    resp = client.post(f"{settings.API_V2_STR}/track", json=SAMPLE_TRACK_REQUEST)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    assert data.get("id", None)


class FailOnEnterConnection:
    async def __aenter__(self):
        raise AssertionError("database connection should not be opened")

    async def __aexit__(self, exc_type, exc, tb):
        return False


def test_endpoint_page_bot_skips_db_connection(client: TestClient, monkeypatch) -> None:
    req = copy.deepcopy(SAMPLE_PAGE_REQUEST)
    req["properties"]["is_bot"] = True
    monkeypatch.setattr(
        zar_endpoints.database, "connection", lambda: FailOnEnterConnection()
    )

    resp = client.post(f"{settings.API_V2_STR}/page", json=req)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {}


def test_endpoint_track_bot_skips_db_connection(
    client: TestClient, monkeypatch
) -> None:
    req = copy.deepcopy(SAMPLE_TRACK_REQUEST)
    req["properties"]["is_bot"] = True
    monkeypatch.setattr(
        zar_endpoints.database, "connection", lambda: FailOnEnterConnection()
    )

    resp = client.post(f"{settings.API_V2_STR}/track", json=req)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {}


SAMPLE_NUMBER_POOL_REQUEST = {
    "pool_id": 1,
    "number": None,
    "context": {"foo": "bar", "baz": "bar"},
    "properties": {
        "attr1": "val1",
        "attr2": "val2",
        "zar": {
            "vid": {
                "id": "kgwevbe3.ryqmjkrahew",
                "t": 1604071692651,
                "origReferrer": "http://localhost:8080/one",
                "isNew": True,
                "visits": 1,
            },
        },
        "anonymousId": "29d7dfba-47ed-4305-ad91-e0625101afbg",
        "category": "All",
    },
    "options": {},
    "userId": None,
    "anonymousId": "29d7dfba-47ed-4305-ad91-e0625101afbg",
    "meta": {"timestamp": 1604072961820},
}


def test_endpoint_init_number_pools(client: TestClient) -> None:
    resp = client.get(
        f"{settings.API_V2_STR}/init_number_pools", params=dict(pool_id=1)
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    assert data.get("status", None) == NumberPoolResponseStatus.SUCCESS

    resp = client.get(f"{settings.API_V2_STR}/init_number_pools")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    assert data.get("status", None) == NumberPoolResponseStatus.SUCCESS


def test_endpoint_number_pool_init(client: TestClient) -> None:
    resp, data = page(client)  # without pool, just to set cookies
    resp = client.post(
        f"{settings.API_V2_STR}/number_pool", json=SAMPLE_NUMBER_POOL_REQUEST
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    assert data.get("status", None) == NumberPoolResponseStatus.SUCCESS


def test_endpoint_number_pool_rerequest_taken_number_reuses_number_area_code(
    client: TestClient,
) -> None:
    reset_pool(client, pool_id=AREA_CODE_POOL_ID)
    client.cookies.clear()

    targeted_url = (
        "http://localhost:8080/one?pl=1&loc_interest_ms=&loc_physical_ms=9002212"
    )
    _, first_data = page_with_pool(client, pool_id=AREA_CODE_POOL_ID, url=targeted_url)
    leased_number = first_data["pool_data"]["number"]
    assert leased_number.startswith("401")

    client.cookies.clear()
    page(client)

    renew_req = copy.deepcopy(SAMPLE_NUMBER_POOL_REQUEST)
    renew_req["pool_id"] = AREA_CODE_POOL_ID
    renew_req["number"] = leased_number
    renew_req["context"] = {}

    resp = client.post(f"{settings.API_V2_STR}/number_pool", json=renew_req)
    assert resp.status_code == 200, resp.text
    renew_data = resp.json()
    pp(renew_data)

    assert renew_data.get("status", None) == NumberPoolResponseStatus.SUCCESS
    assert renew_data["number"] != leased_number
    assert renew_data["number"].startswith("401")


def test_endpoint_page_uses_sid_cached_targeting_without_params(
    client: TestClient,
) -> None:
    reset_pool(client, pool_id=AREA_CODE_POOL_ID)
    client.cookies.clear()

    targeted_url = (
        "http://localhost:8080/one?pl=1&loc_interest_ms=&loc_physical_ms=9002212"
    )
    first_resp, first_data = page_with_pool(
        client, pool_id=AREA_CODE_POOL_ID, url=targeted_url
    )
    first_number = first_data["pool_data"]["number"]
    sid = first_data["sid"]
    sid_ctx = first_data["pool_data"].get("sid_ctx", {})
    targeting = sid_ctx.get("pool_targeting", {}).get(str(AREA_CODE_POOL_ID), {})

    assert first_number.startswith("401")
    assert set(targeting.keys()) == {"area_codes", "source", "updated_at"}
    assert targeting["area_codes"] == ["401"]
    assert targeting["source"] == "criteria"
    assert targeting["updated_at"]

    sid_cookie = first_resp.cookies.get("_zar_sid")
    assert sid_cookie

    clear_sid_pool_number_mapping(AREA_CODE_POOL_ID, sid)

    client.cookies.clear()
    client.cookies.set("_zar_sid", sid_cookie)

    revisit_resp, revisit_data = page_with_pool(
        client, pool_id=AREA_CODE_POOL_ID, url="http://localhost:8080/one?pl=1"
    )
    second_number = revisit_data["pool_data"]["number"]
    second_sid_ctx = revisit_data["pool_data"].get("sid_ctx", {})
    second_targeting = second_sid_ctx.get("pool_targeting", {}).get(
        str(AREA_CODE_POOL_ID), {}
    )

    assert revisit_resp.status_code == 200
    assert revisit_data["sid"] == sid
    assert second_number != first_number
    assert second_number.startswith("401")
    assert set(second_targeting.keys()) == {"area_codes", "source", "updated_at"}
    assert second_targeting["area_codes"] == ["401"]
    assert second_targeting["source"] == "criteria"
    assert second_targeting["updated_at"]


def test_endpoint_page_uses_sid_cached_geoip_targeting_with_gip_zero(
    client: TestClient, monkeypatch
) -> None:
    reset_pool(client, pool_id=AREA_CODE_POOL_ID)
    client.cookies.clear()

    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", None)

    calls = {"count": 0}

    def fake_geoip_area_codes_from_ip(ip):
        calls["count"] += 1
        return ["401"]

    monkeypatch.setattr(
        zar_endpoints,
        "geoip_area_codes_from_ip",
        fake_geoip_area_codes_from_ip,
    )

    first_resp, first_data = page_with_pool(
        client,
        pool_id=AREA_CODE_POOL_ID,
        url="http://localhost:8080/one?pl=1&gip=1",
    )
    first_number = first_data["pool_data"]["number"]
    sid = first_data["sid"]
    sid_ctx = first_data["pool_data"].get("sid_ctx", {})
    targeting = sid_ctx.get("pool_targeting", {}).get(str(AREA_CODE_POOL_ID), {})

    assert first_number.startswith("401")
    assert set(targeting.keys()) == {"area_codes", "source", "updated_at"}
    assert targeting["area_codes"] == ["401"]
    assert targeting["source"] == "geoip"
    assert targeting["updated_at"]
    assert calls["count"] == 1

    sid_cookie = first_resp.cookies.get("_zar_sid")
    assert sid_cookie

    clear_sid_pool_number_mapping(AREA_CODE_POOL_ID, sid)

    client.cookies.clear()
    client.cookies.set("_zar_sid", sid_cookie)

    revisit_resp, revisit_data = page_with_pool(
        client,
        pool_id=AREA_CODE_POOL_ID,
        url="http://localhost:8080/one?pl=1&gip=0",
    )
    second_number = revisit_data["pool_data"]["number"]
    second_sid_ctx = revisit_data["pool_data"].get("sid_ctx", {})
    second_targeting = second_sid_ctx.get("pool_targeting", {}).get(
        str(AREA_CODE_POOL_ID), {}
    )

    assert revisit_resp.status_code == 200
    assert revisit_data["sid"] == sid
    assert second_number != first_number
    assert second_number.startswith("401")
    assert set(second_targeting.keys()) == {"area_codes", "source", "updated_at"}
    assert second_targeting["area_codes"] == ["401"]
    assert second_targeting["source"] == "geoip"
    assert second_targeting["updated_at"]
    assert calls["count"] == 1


def test_endpoint_area_code_pool_without_gip_never_calls_geoip(
    client: TestClient, monkeypatch
) -> None:
    reset_pool(client, pool_id=AREA_CODE_POOL_ID)
    client.cookies.clear()
    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", None)

    def fail(ip):
        raise AssertionError("geoip should not run")

    async def async_fail(ip):
        raise AssertionError("geoip should not run")

    monkeypatch.setattr(zar_endpoints, "geoip_area_codes_from_ip", fail)
    monkeypatch.setattr(zar_endpoints, "geoip_db_area_codes_from_ip", fail)
    monkeypatch.setattr(zar_endpoints, "async_geoip_area_codes_from_ip", async_fail)

    for url in [
        "http://localhost:8080/one?pl=1",
        "http://localhost:8080/one?pl=1&gip=",
    ]:
        client.cookies.clear()
        resp, data = page_with_pool(client, pool_id=AREA_CODE_POOL_ID, url=url)
        pool_data = data["pool_data"]
        assert pool_data["status"] == NumberPoolResponseStatus.SUCCESS
        assert pool_data["number"]
        targeting = (
            pool_data.get("sid_ctx", {})
            .get("pool_targeting", {})
            .get(str(AREA_CODE_POOL_ID))
        )
        assert not targeting

    reset_pool(client, pool_id=AREA_CODE_POOL_ID)
    client.cookies.clear()
    resp, data = page(client)
    req = copy.deepcopy(SAMPLE_NUMBER_POOL_REQUEST)
    req["pool_id"] = AREA_CODE_POOL_ID
    req["context"] = {"url": "http://localhost:8080/one?pl=1"}
    resp = client.post(f"{settings.API_V2_STR}/number_pool", json=req)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == NumberPoolResponseStatus.SUCCESS
    assert resp.json()["number"]


def test_endpoint_number_pool_no_sid(client: TestClient) -> None:
    resp = client.post(
        f"{settings.API_V2_STR}/number_pool", json=SAMPLE_NUMBER_POOL_REQUEST
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    assert (
        data["status"] == NumberPoolResponseStatus.ERROR
        and data["msg"] == "no session ID"
    )


def test_endpoint_number_pool_handles_pool_unavailable(
    client: TestClient, monkeypatch
) -> None:
    page(client)
    monkeypatch.setattr(zar_endpoints, "pool_api", None)

    resp = client.post(
        f"{settings.API_V2_STR}/number_pool", json=SAMPLE_NUMBER_POOL_REQUEST
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)

    assert data["status"] == NumberPoolResponseStatus.ERROR
    assert data["msg"] == "pool unavailable"


def test_endpoint_number_pool_update(client: TestClient) -> None:
    resp, data = page(client)  # without pool, just to set cookies
    resp = client.post(
        f"{settings.API_V2_STR}/number_pool", json=SAMPLE_NUMBER_POOL_REQUEST
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    assert data.get("status", None) == NumberPoolResponseStatus.SUCCESS

    new_req = copy.deepcopy(SAMPLE_NUMBER_POOL_REQUEST)
    new_req["context"]["foo"] = "update"  # Put a new value in the context
    new_req["number"] = data["number"]
    resp = client.post(f"{settings.API_V2_STR}/update_number", json=new_req)
    data = resp.json()
    pp(data)
    assert data.get("status", None) == NumberPoolResponseStatus.SUCCESS
    vid = new_req["properties"]["zar"]["vid"]["id"]
    assert data["context"]["request_context"]["visits"][vid]["foo"] == "update"


def test_endpoint_number_session_expired(client: TestClient) -> None:
    reset_pool(client)

    MAX_AGE = 2
    resp, data = page_with_pool(client, max_age=MAX_AGE)
    assert data.get("pool_data", None) and data["pool_data"].get("number", None)

    print(f"Sleeping for {MAX_AGE + 1} seconds")
    time.sleep(MAX_AGE + 1)

    req = SAMPLE_NUMBER_POOL_REQUEST.copy()
    req["number"] = data["pool_data"]["number"]
    resp = client.post(f"{settings.API_V2_STR}/number_pool", json=req)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    assert data["status"] == NumberPoolResponseStatus.ERROR and data["msg"] == "expired"


def test_endpoint_page_ignores_cached_pool_error(client: TestClient) -> None:
    reset_pool(client)

    client.cookies.set(
        "_zar_pool",
        quote(
            json.dumps(
                {
                    "enabled": True,
                    "numbers": {
                        "1": {
                            "status": NumberPoolResponseStatus.ERROR,
                            "pool_id": 1,
                            "number": None,
                            "msg": "pool unavailable",
                        }
                    },
                }
            )
        ),
    )

    resp, data = page_with_pool(client, pool_id=1)
    assert data.get("pool_data", None)
    assert data["pool_data"]["status"] == NumberPoolResponseStatus.SUCCESS
    assert data["pool_data"].get("number", None)


SAMPLE_TRACK_CALL_REQUEST = {
    "key": "abc",
    "call_id": "1234",
    "call_from": "4011235555",
    "call_to": "5551235556",
}


def test_endpoint_call_track_error(client: TestClient) -> None:
    ctx = SAMPLE_TRACK_CALL_REQUEST.copy()
    ctx["call_to"] = "1234567890"
    resp = client.post(f"{settings.API_V2_STR}/track_call", json=ctx)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    # We didn't create a number context so this should respond with an error
    assert data.get("status", None) == NumberPoolResponseStatus.ERROR


def test_endpoint_call_track_success(client: TestClient) -> None:
    reset_pool(client)

    resp, data = page(client)  # without pool, just to set cookies
    resp = client.post(
        f"{settings.API_V2_STR}/number_pool", json=SAMPLE_NUMBER_POOL_REQUEST
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    assert data.get("status", None) == NumberPoolResponseStatus.SUCCESS
    number = data["number"]

    new_req = copy.deepcopy(SAMPLE_NUMBER_POOL_REQUEST)
    # Add example location to request/pool context
    new_req["context"]["location"] = {
        "Name": "32256",
        "Parent ID": "21142",
        "Target Type": "Postal Code",
        "State": "Florida",
        "State Abbr": "FL",
        "Best Zip": "32256",
        "City": "Jacksonville",
        "Display Name": "Jacksonville, FL",
    }
    new_req["number"] = number
    resp = client.post(f"{settings.API_V2_STR}/update_number", json=new_req)
    data = resp.json()

    # Add user context which includes a zip
    user_request = SAMPLE_USER_CONTEXT_REQUEST.copy()
    user_request["user_id"] = SAMPLE_TRACK_CALL_REQUEST["call_from"]
    resp = client.post(f"{settings.API_V2_STR}/update_user_context", json=user_request)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)

    track_call_req = SAMPLE_TRACK_CALL_REQUEST.copy()
    track_call_req["call_to"] = number
    pp(track_call_req)

    resp = client.post(f"{settings.API_V2_STR}/track_call", json=track_call_req)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    assert data.get("status", None) == NumberPoolResponseStatus.SUCCESS
    assert data.get("msg", {}).get("user_context", None)
    assert data["msg"]["user_context"].get("zip_to_area_code_distance", None)
    assert data["msg"]["request_context"]["latest_context"].get(
        "zip_to_area_code_distance", None
    )

    # route context should come into play on this one
    resp = client.post(f"{settings.API_V2_STR}/track_call", json=track_call_req)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    assert data.get("status", None) == NumberPoolResponseStatus.SUCCESS

    remove_user_context(
        client, id_type="phone", user_id=SAMPLE_TRACK_CALL_REQUEST["call_from"]
    )


def test_endpoint_call_track_metadata(client: TestClient, db) -> None:
    reset_pool(client)
    client.cookies.clear()

    page(client)
    resp = client.post(
        f"{settings.API_V2_STR}/number_pool", json=SAMPLE_NUMBER_POOL_REQUEST
    )
    assert resp.status_code == 200, resp.text
    number = resp.json()["number"]

    callers = ["4015550101", "4015550102", "4015550103"]
    for caller in callers:
        clear_cached_route_context(caller, number)

    requests = [callers[0], callers[0], callers[1]]
    expected_counts = [1, 1, 2]
    for index, (caller, expected_count) in enumerate(
        zip(requests, expected_counts), start=1
    ):
        track_call_req = {
            **SAMPLE_TRACK_CALL_REQUEST,
            "call_id": f"track-call-metadata-{index}",
            "call_from": caller,
            "call_to": number,
        }
        resp = client.post(f"{settings.API_V2_STR}/track_call", json=track_call_req)
        assert resp.status_code == 200, resp.text
        context = resp.json()["msg"]
        assert context["distinct_lease_callers"] == expected_count
        assert context["sid_mismatch"] is False
        assert context["suspicious_call"] is False
        assert context["context_expired"] is False
        assert context["seconds_since_renewal"] >= 0

    number_context = zar_endpoints.pool_api.get_pool_number_context(number)
    number_context["renewed_at"] = time.time() - zar_endpoints.FLAG_CONTEXT_AGE_LIMIT
    zar_endpoints.pool_api.set_number_context(number, number_context)

    stale_track_call_req = {
        **SAMPLE_TRACK_CALL_REQUEST,
        "call_id": "track-call-metadata-stale-active",
        "call_from": callers[0],
        "call_to": number,
    }
    resp = client.post(f"{settings.API_V2_STR}/track_call", json=stale_track_call_req)
    assert resp.status_code == 200, resp.text
    context = resp.json()["msg"]
    assert context["distinct_lease_callers"] == 2
    assert context["sid_mismatch"] is False
    assert context["suspicious_call"] is True
    assert context["seconds_since_renewal"] >= zar_endpoints.FLAG_CONTEXT_AGE_LIMIT

    track_call_req = {
        **SAMPLE_TRACK_CALL_REQUEST,
        "call_id": "track-call-metadata-suspicious",
        "call_from": callers[2],
        "call_to": number,
        "stir_validation": "TN-Validation-Passed-A",
    }
    resp = client.post(f"{settings.API_V2_STR}/track_call", json=track_call_req)
    assert resp.status_code == 200, resp.text
    context = resp.json()["msg"]
    assert context["distinct_lease_callers"] == 3
    assert context["suspicious_call"] is True
    assert context["context_expired"] is True
    assert context["seconds_since_renewal"] >= NUMBER_POOL_CACHE_EXPIRATION
    assert "stir_validation" not in context

    mismatch_caller = "4015550104"
    route_context = copy.deepcopy(number_context)
    route_context["leased_at"] = time.time() - zar_endpoints.FLAG_CONTEXT_AGE_LIMIT
    route_context["request_context"]["sid"] = "mismatched-route-sid"
    route_context["request_context"]["ip"] = "203.0.113.10"
    route_context["request_context"]["user_agent"] = "mismatched-route-agent"
    zar_endpoints.pool_api.set_cached_route_context(
        mismatch_caller, number, route_context
    )
    mismatch_track_call_req = {
        **SAMPLE_TRACK_CALL_REQUEST,
        "call_id": "track-call-metadata-sid-mismatch",
        "call_from": mismatch_caller,
        "call_to": number,
    }
    resp = client.post(
        f"{settings.API_V2_STR}/track_call", json=mismatch_track_call_req
    )
    assert resp.status_code == 200, resp.text
    context = resp.json()["msg"]
    assert context["sid_mismatch"] is True
    assert context["suspicious_call"] is False

    db.rollback()
    stale_track_call = (
        db.query(models.TrackCall)
        .filter(models.TrackCall.call_id == stale_track_call_req["call_id"])
        .order_by(models.TrackCall.id.desc())
        .first()
    )
    assert stale_track_call
    assert stale_track_call.from_route_cache is False
    stale_stored_context = json.loads(stale_track_call.number_context)
    assert stale_stored_context["suspicious_call"] is True
    assert stale_stored_context["sid_mismatch"] is False

    track_call = (
        db.query(models.TrackCall)
        .filter(models.TrackCall.call_id == track_call_req["call_id"])
        .order_by(models.TrackCall.id.desc())
        .first()
    )
    assert track_call
    stored_context = json.loads(track_call.number_context)
    assert stored_context["distinct_lease_callers"] == 3
    assert stored_context["suspicious_call"] is True
    assert stored_context["context_expired"] is True
    assert stored_context["seconds_since_renewal"] >= NUMBER_POOL_CACHE_EXPIRATION
    assert stored_context["stir_validation"] == "TN-Validation-Passed-A"

    mismatch_track_call = (
        db.query(models.TrackCall)
        .filter(models.TrackCall.call_id == mismatch_track_call_req["call_id"])
        .order_by(models.TrackCall.id.desc())
        .first()
    )
    assert mismatch_track_call
    assert mismatch_track_call.from_route_cache is True
    mismatch_stored_context = json.loads(mismatch_track_call.number_context)
    assert mismatch_stored_context["sid_mismatch"] is True

    for caller in callers + [mismatch_caller]:
        clear_cached_route_context(caller, number)


SAMPLE_USER_CONTEXT_REQUEST = {
    "key": "abc",
    "user_id": "4015550199",
    "id_type": "phone",
    "context": {"foo": "bar", "baz": "bar", "Zip": "02184"},
}


def test_endpoint_update_user_context(client: TestClient) -> None:
    resp = client.post(
        f"{settings.API_V2_STR}/update_user_context", json=SAMPLE_USER_CONTEXT_REQUEST
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)

    params = dict(
        key=SAMPLE_USER_CONTEXT_REQUEST["key"],
        user_id=SAMPLE_USER_CONTEXT_REQUEST["user_id"],
        id_type=SAMPLE_USER_CONTEXT_REQUEST["id_type"],
    )
    resp = client.get(f"{settings.API_V2_STR}/get_user_context", params=params)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)


SAMPLE_STATIC_NUMBER_CONTEXT_REQUEST = {
    "key": "abc",
    "contexts": [
        {
            "number": "5551237777",
            "context": {"test": "1"},
        }
    ],
}


def test_endpoint_set_static_number_contexts(client: TestClient) -> None:
    resp = client.post(
        f"{settings.API_V2_STR}/set_static_number_contexts",
        json=SAMPLE_STATIC_NUMBER_CONTEXT_REQUEST,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)

    first_number = SAMPLE_STATIC_NUMBER_CONTEXT_REQUEST["contexts"][0]["number"]
    params = dict(key=SAMPLE_USER_CONTEXT_REQUEST["key"], number=first_number)
    resp = client.get(f"{settings.API_V2_STR}/get_static_number_context", params=params)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)

    track_call_req = SAMPLE_TRACK_CALL_REQUEST.copy()
    track_call_req["call_to"] = first_number
    pp(track_call_req)

    resp = client.post(f"{settings.API_V2_STR}/track_call", json=track_call_req)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    pp(data)
    assert data.get("msg", {}).get("static_context", None)


def test_endpoint_track_call_adds_trusted_trestle_zip(
    client: TestClient, db, monkeypatch
) -> None:
    call_from = "4015550198"
    call_to = "5551237788"
    clear_cached_route_context(call_from, call_to)
    zar_endpoints.pool_api.remove_user_context("phone", call_from)
    zar_endpoints.pool_api.set_static_number_context(call_to, {"test": "trestle"})
    monkeypatch.setattr(settings, "TRESTLE_API_KEY", "secret")
    monkeypatch.setattr(settings, "USER_CONTEXT_TRESTLE_ZIP_KEY", "Trestle Zip")
    captured = {}
    trestle_data = {
        "carrier": "Example Wireless",
        "current_address": {
            "city": "Braintree",
            "location_type": "Address",
            "postal_code": "02184",
            "state_code": "MA",
        },
        "is_valid": True,
        "line_type": "Mobile",
    }

    def fake_get_trestle_enrichment(
        phone_number, from_zip, user_area_code, api_key, cache_conn
    ):
        captured.update(
            phone_number=phone_number,
            from_zip=from_zip,
            user_area_code=user_area_code,
            api_key=api_key,
            cache_conn=cache_conn,
        )
        return dict(
            data=trestle_data,
            status="success",
            trusted_zip="02184",
            trust_reason="exact_from_zip",
            latency_ms=12,
            from_cache=False,
        )

    monkeypatch.setattr(
        zar_endpoints, "get_trestle_enrichment", fake_get_trestle_enrichment
    )
    track_call_req = {
        **SAMPLE_TRACK_CALL_REQUEST,
        "call_id": "track-call-trestle",
        "call_from": call_from,
        "call_to": call_to,
        "from_zip": "02184",
    }

    resp = client.post(f"{settings.API_V2_STR}/track_call", json=track_call_req)

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == NumberPoolResponseStatus.SUCCESS
    assert data["msg"]["user_context"]["Trestle Zip"] == "02184"
    assert data["msg"]["trestle"] == trestle_data
    assert captured == {
        "phone_number": call_from,
        "from_zip": "02184",
        "user_area_code": "401",
        "api_key": "secret",
        "cache_conn": zar_endpoints.pool_api.conn,
    }

    trestle_data["carrier"] = "Updated Wireless"
    retry_resp = client.post(f"{settings.API_V2_STR}/track_call", json=track_call_req)
    assert retry_resp.status_code == 200, retry_resp.text

    db.rollback()
    enrichments = (
        db.query(models.CallEnrichment)
        .filter(models.CallEnrichment.call_id == track_call_req["call_id"])
        .all()
    )
    assert len(enrichments) == 1
    enrichment = enrichments[0]
    assert enrichment.call_from == call_from
    assert enrichment.call_to == call_to
    assert enrichment.from_zip == "02184"
    assert enrichment.trusted_zip == "02184"
    assert enrichment.status == "success"
    assert enrichment.trust_reason == "exact_from_zip"
    assert enrichment.latency_ms == 12
    assert enrichment.from_cache is False
    assert json.loads(enrichment.properties) == {"trestle": trestle_data}
    assert (
        db.query(models.TrackCall)
        .filter(models.TrackCall.call_id == track_call_req["call_id"])
        .first()
        is None
    )


def test_endpoint_track_call_skips_trestle_with_existing_user_zip(
    client: TestClient, monkeypatch
) -> None:
    call_from = "4015550197"
    call_to = "5551237787"
    clear_cached_route_context(call_from, call_to)
    zar_endpoints.pool_api.set_user_context("phone", call_from, {"Zip": "02184"})
    zar_endpoints.pool_api.set_static_number_context(call_to, {"test": "trestle"})
    monkeypatch.setattr(settings, "TRESTLE_API_KEY", "secret")
    monkeypatch.setattr(settings, "USER_CONTEXT_TRESTLE_ZIP_KEY", "Trestle Zip")

    def unexpected_trestle_lookup(*args, **kwargs):
        raise AssertionError("Trestle should not be called when a user ZIP exists")

    monkeypatch.setattr(
        zar_endpoints, "get_trestle_enrichment", unexpected_trestle_lookup
    )
    track_call_req = {
        **SAMPLE_TRACK_CALL_REQUEST,
        "call_id": "track-call-existing-user-zip",
        "call_from": call_from,
        "call_to": call_to,
        "from_zip": "02184",
    }

    resp = client.post(f"{settings.API_V2_STR}/track_call", json=track_call_req)

    assert resp.status_code == 200, resp.text
    assert resp.json()["msg"]["user_context"]["Zip"] == "02184"
    zar_endpoints.pool_api.remove_user_context("phone", call_from)


def test_endpoint_track_call_stores_trestle_no_result(
    client: TestClient, db, monkeypatch
) -> None:
    call_from = "4015550195"
    call_to = "5551237785"
    call_id = "track-call-trestle-no-result"
    clear_cached_route_context(call_from, call_to)
    zar_endpoints.pool_api.remove_user_context("phone", call_from)
    zar_endpoints.pool_api.set_static_number_context(call_to, {"test": "trestle"})
    monkeypatch.setattr(settings, "TRESTLE_API_KEY", "secret")
    monkeypatch.setattr(
        zar_endpoints,
        "get_trestle_enrichment",
        lambda *args: dict(
            data=None,
            status="no_result",
            trusted_zip=None,
            trust_reason="not_applicable",
            latency_ms=15,
            from_cache=False,
        ),
    )
    track_call_req = {
        **SAMPLE_TRACK_CALL_REQUEST,
        "call_id": call_id,
        "call_from": call_from,
        "call_to": call_to,
        "from_zip": "02903",
    }

    resp = client.post(f"{settings.API_V2_STR}/track_call", json=track_call_req)

    assert resp.status_code == 200, resp.text
    db.rollback()
    enrichment = (
        db.query(models.CallEnrichment)
        .filter(models.CallEnrichment.call_id == call_id)
        .first()
    )
    assert enrichment
    assert enrichment.status == "no_result"
    assert enrichment.trust_reason == "not_applicable"
    assert enrichment.properties is None
    assert (
        db.query(models.TrackCall).filter(models.TrackCall.call_id == call_id).first()
        is None
    )


def test_endpoint_track_call_stores_filtered_trestle_context(
    client: TestClient, db, monkeypatch
) -> None:
    reset_pool(client)
    page(client)
    resp = client.post(
        f"{settings.API_V2_STR}/number_pool", json=SAMPLE_NUMBER_POOL_REQUEST
    )
    assert resp.status_code == 200, resp.text
    number = resp.json()["number"]
    call_from = "4015550196"
    call_id = "track-call-stored-trestle"
    clear_cached_route_context(call_from, number)
    zar_endpoints.pool_api.remove_user_context("phone", call_from)
    monkeypatch.setattr(settings, "TRESTLE_API_KEY", "secret")
    monkeypatch.setattr(settings, "USER_CONTEXT_TRESTLE_ZIP_KEY", "Trestle Zip")
    trestle_data = {
        "belongs_to": {"firstname": "Test", "type": "Person"},
        "carrier": "Test Wireless",
        "current_address": {
            "city": "Providence",
            "location_type": "Address",
            "postal_code": "02903",
            "state_code": "RI",
        },
        "is_commercial": False,
        "is_prepaid": False,
        "is_valid": True,
        "line_type": "Mobile",
    }
    monkeypatch.setattr(
        zar_endpoints,
        "get_trestle_enrichment",
        lambda *args: dict(
            data=trestle_data,
            status="success",
            trusted_zip="02903",
            trust_reason="exact_from_zip",
            latency_ms=8,
            from_cache=False,
        ),
    )
    track_call_req = {
        **SAMPLE_TRACK_CALL_REQUEST,
        "call_id": call_id,
        "call_from": call_from,
        "call_to": number,
        "from_zip": "02903",
    }

    resp = client.post(f"{settings.API_V2_STR}/track_call", json=track_call_req)

    assert resp.status_code == 200, resp.text
    assert resp.json()["msg"]["trestle"] == trestle_data
    db.rollback()
    track_call = (
        db.query(models.TrackCall)
        .filter(models.TrackCall.call_id == call_id)
        .order_by(models.TrackCall.id.desc())
        .first()
    )
    assert track_call
    stored_context = json.loads(track_call.number_context)
    assert stored_context["trestle"] == trestle_data
    assert stored_context["user_context"]["Trestle Zip"] == "02903"
    clear_cached_route_context(call_from, number)


def test_endpoint_number_pool_renew_returns_sid_ctx(client: TestClient) -> None:
    """Test that renewing a number returns sid_ctx after track_call."""
    reset_pool(client)

    # Step 1: Lease a number via page with pool
    resp, data = page_with_pool(client)
    assert data.get("pool_data", None) and data["pool_data"].get("number", None)
    number = data["pool_data"]["number"]
    sid = data["sid"]

    # Clear any stale route or sid context from earlier tests so this verifies
    # the current session's track_call -> renewal path.
    clear_cached_route_context(SAMPLE_TRACK_CALL_REQUEST["call_from"], number)
    clear_sid_user_context(sid)

    # Step 2: Call track_call with the leased number
    track_call_req = SAMPLE_TRACK_CALL_REQUEST.copy()
    track_call_req["call_to"] = number
    resp = client.post(f"{settings.API_V2_STR}/track_call", json=track_call_req)
    assert resp.status_code == 200, resp.text
    track_data = resp.json()
    pp(track_data)
    assert track_data.get("status", None) == NumberPoolResponseStatus.SUCCESS

    # Step 3: Renew the number via number_pool endpoint
    renew_req = copy.deepcopy(SAMPLE_NUMBER_POOL_REQUEST)
    renew_req["number"] = number
    resp = client.post(f"{settings.API_V2_STR}/number_pool", json=renew_req)
    assert resp.status_code == 200, resp.text
    renew_data = resp.json()
    pp(renew_data)

    # Step 4: Confirm sid_ctx is returned
    assert renew_data.get("status", None) == NumberPoolResponseStatus.SUCCESS
    assert "sid_ctx" in renew_data, "sid_ctx should be present in renewal response"
    assert renew_data["sid_ctx"].get("last_called_number") == number
    assert renew_data["sid_ctx"].get("last_called_time") is not None


def test_endpoint_update_number_handles_pool_unavailable(
    client: TestClient, monkeypatch
) -> None:
    page(client)
    req = copy.deepcopy(SAMPLE_NUMBER_POOL_REQUEST)
    req["number"] = "5551234567"

    monkeypatch.setattr(zar_endpoints, "pool_api", None)
    resp = client.post(f"{settings.API_V2_STR}/update_number", json=req)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == NumberPoolResponseStatus.ERROR
    assert resp.json()["msg"] == "pool unavailable"


def test_endpoint_number_pool_preserves_other_pools_in_cookie_and_updates_on_change(
    client: TestClient,
) -> None:
    from urllib.parse import unquote

    reset_pool(client, pool_id=1)
    reset_pool(client, pool_id=2)
    client.cookies.clear()

    clean_page_req = copy.deepcopy(SAMPLE_PAGE_REQUEST)
    clean_page_req["properties"]["pool_id"] = None
    clean_page_req["properties"]["url"] = "http://localhost:8080/one?s=1"
    _, page_data = page(client, req=clean_page_req)
    sid = page_data["sid"]

    req1 = copy.deepcopy(SAMPLE_NUMBER_POOL_REQUEST)
    req1["pool_id"] = 1
    resp1 = client.post(f"{settings.API_V2_STR}/number_pool", json=req1)
    assert resp1.status_code == 200
    num1 = resp1.json()["number"]

    req2 = copy.deepcopy(SAMPLE_NUMBER_POOL_REQUEST)
    req2["pool_id"] = 2
    resp2 = client.post(f"{settings.API_V2_STR}/number_pool", json=req2)
    assert resp2.status_code == 200
    num2 = resp2.json()["number"]

    cookie_data = json.loads(unquote(resp2.cookies.get("_zar_pool")))
    assert cookie_data["numbers"]["1"]["number"] == num1
    assert cookie_data["numbers"]["2"]["number"] == num2

    # Simulate renewal returning a replacement number: cookie should update
    other_num = next(
        n for n in zar_endpoints.pool_api._get_pool_numbers(1) if n != num1
    )
    renew_req = copy.deepcopy(SAMPLE_NUMBER_POOL_REQUEST)
    renew_req["pool_id"] = 1
    renew_req["number"] = other_num
    # Overwrite session mapping so renewal leases a fresh number different from other_num
    zar_endpoints.pool_api._remove_session_number(1, sid)
    zar_endpoints.pool_api.set_number_context(
        other_num,
        {
            "pool_id": 1,
            "leased_at": time.time(),
            "renewed_at": time.time(),
            "request_context": {"sid": "other-session"},
        },
    )
    zar_endpoints.pool_api.conn.srem(
        zar_endpoints.pool_api._get_free_pool_name(1), other_num
    )
    zar_endpoints.pool_api.conn.zadd(
        zar_endpoints.pool_api._get_taken_pool_name(1), {other_num: str(time.time())}
    )
    resp_renew = client.post(f"{settings.API_V2_STR}/number_pool", json=renew_req)
    assert resp_renew.status_code == 200
    new_num = resp_renew.json()["number"]
    assert new_num and new_num != other_num
    updated_cookie = json.loads(unquote(resp_renew.cookies.get("_zar_pool")))
    assert updated_cookie["numbers"]["1"]["number"] == new_num
    assert updated_cookie["numbers"]["2"]["number"] == num2


def test_endpoint_track_call_not_found_skips_db_connection(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(
        zar_endpoints.database, "connection", lambda: FailOnEnterConnection()
    )
    req = {
        **SAMPLE_TRACK_CALL_REQUEST,
        "call_to": "9990001111",
        "call_from": "9990002222",
    }
    resp = client.post(f"{settings.API_V2_STR}/track_call", json=req)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == NumberPoolResponseStatus.ERROR


def test_bing_source_ids_validator_and_cookie_domains() -> None:
    from app.core.config import Settings
    from app.utils import zar_cookie_params

    assert Settings.assemble_bing_source_ids("4,43") == ["4", "43"]
    assert Settings.assemble_bing_source_ids("4") == ["4"]
    assert Settings.assemble_bing_source_ids(4) == ["4"]
    assert Settings.assemble_bing_source_ids('["4", "43"]') == ["4", "43"]
    assert Settings.assemble_bing_source_ids("") is None
    assert Settings.assemble_bing_source_ids(None) is None

    for host in ("127.0.0.1:8000", "[::1]:8000", "localhost:3000", "testserver"):
        params = zar_cookie_params("k", "v", {"origin": None, "host": host}, max_age=60)
        assert params["domain"] is None

    uk = zar_cookie_params(
        "k", "v", {"origin": "https://app.example.co.uk", "host": None}, max_age=60
    )
    assert uk["domain"] == "example.co.uk"

    com = zar_cookie_params(
        "k", "v", {"origin": "https://sub.example.com:8443", "host": None}, max_age=60
    )
    assert com["domain"] == "example.com"

    wf = zar_cookie_params(
        "k", "v", {"origin": "https://mysite.webflow.io", "host": None}, max_age=60
    )
    assert wf["domain"] == "mysite.webflow.io"


def test_endpoint_track_call_route_cache_fallback_updates_sid_context(
    client: TestClient,
) -> None:
    reset_pool(client)
    client.cookies.clear()

    _, data = page_with_pool(client)
    number = data["pool_data"]["number"]
    sid = data["sid"]
    caller = "4015550177"

    clear_cached_route_context(caller, number)
    clear_sid_user_context(sid)

    # First call populates route cache
    first_req = {
        **SAMPLE_TRACK_CALL_REQUEST,
        "call_id": "route-fallback-sid-1",
        "call_from": f"+1 ({caller[:3]}) {caller[3:6]}-{caller[6:]}",
        "call_to": f"+1-{number[:3]}-{number[3:6]}-{number[6:]}",
    }
    resp1 = client.post(f"{settings.API_V2_STR}/track_call", json=first_req)
    assert resp1.status_code == 200, resp1.text
    assert resp1.json()["status"] == NumberPoolResponseStatus.SUCCESS

    # Remove active pool number context and sid context, leaving only route_ctx
    zar_endpoints.pool_api.conn.delete(number)
    clear_sid_user_context(sid)

    second_req = {
        **SAMPLE_TRACK_CALL_REQUEST,
        "call_id": "route-fallback-sid-2",
        "call_from": caller,
        "call_to": number,
    }
    resp2 = client.post(f"{settings.API_V2_STR}/track_call", json=second_req)
    assert resp2.status_code == 200, resp2.text
    assert resp2.json()["status"] == NumberPoolResponseStatus.SUCCESS

    sid_ctx = zar_endpoints.pool_api.get_user_context("sid", sid)
    assert sid_ctx and sid_ctx.get("last_called_number") == number
    assert sid_ctx.get("last_called_time") is not None

    clear_cached_route_context(caller, number)
    clear_sid_user_context(sid)


def test_normalize_call_number_and_malformed_zar_inputs() -> None:
    from app.utils import get_zar_dict, get_zar_ids

    assert zar_endpoints._normalize_call_number("+14015551234") == "4015551234"
    assert zar_endpoints._normalize_call_number("+1 (401) 555-1234") == "4015551234"
    assert zar_endpoints._normalize_call_number("1234567890") == "1234567890"
    assert zar_endpoints._normalize_call_number("anonymous") == "anonymous"

    # Malformed / missing vid & null fields should not crash
    zar_dict = get_zar_dict({}, {"referer": None}, create=False)
    assert get_zar_ids(zar_dict) == (None, None, None)
    assert get_zar_ids({"vid": None, "sid": None, "cid": None}) == (None, None, None)

    # _prepare_pool_request handles missing url and failed cached entry with number
    headers = {"host": "localhost", "origin": None, "ip": None, "user_agent": None, "referer": None}
    assert (
        zar_endpoints._prepare_pool_request(
            {"sid": {"id": "s1"}},
            {"pool_id": 1},
            None,
            headers,
            None,
        )
        is None
    )
    failed_cookie = json.dumps(
        {
            "enabled": True,
            "numbers": {
                "1": {"status": "error", "number": "5551112222", "msg": "expired"}
            },
        }
    )
    prepared = zar_endpoints._prepare_pool_request(
        {"vid": {"id": "v1"}, "sid": {"id": "s1", "origReferrer": ""}},
        {"pool_id": 1},
        failed_cookie,
        headers,
        None,
    )
    assert prepared is not None
    _, _, _, pool_number, _ = prepared
    assert pool_number is None


def test_async_get_pool_number_offloads_lease_to_threadpool(monkeypatch) -> None:
    import asyncio
    import threading

    main_thread_id = threading.get_ident()
    lease_thread_ids = []

    class FakePoolAPI:
        def is_area_code_pool(self, pool_id):
            return False

        def lease_number(self, *args, **kwargs):
            lease_thread_ids.append(threading.get_ident())
            return "4015550199"

    res = asyncio.run(
        zar_endpoints.async_get_pool_number(
            FakePoolAPI(), 1, {"sid": "s1"}, number=None, request=None
        )
    )
    assert res == {
        "status": NumberPoolResponseStatus.SUCCESS,
        "number": "4015550199",
        "msg": None,
        "pool_id": 1,
    }
    assert len(lease_thread_ids) == 1
    assert lease_thread_ids[0] != main_thread_id



