import asyncio
import copy
import json
import time
from types import SimpleNamespace

import geoip2.errors
import pytest
from tlbx import info

from app.api.api_v2.endpoints import zar as zar_endpoints
from app.core.config import settings
from app import geo as geo_module


LIVE_MAXMIND_TEST_IP = "68.9.28.187"
LIVE_AREA_CODE_POOL_ID = 3

LIVE_PAGE_REQUEST = {
    "type": "page",
    "properties": {
        "title": "Page One",
        "url": "http://localhost:8080/one?pl=1",
        "pool_id": LIVE_AREA_CODE_POOL_ID,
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


class FakeRedisConn:
    def __init__(self):
        self.storage = {}
        self.expirations = {}

    def get(self, key):
        return self.storage.get(key, None)

    def setex(self, key, ttl_seconds, value):
        self.storage[key] = value
        self.expirations[key] = ttl_seconds


class FakeGeoIPClient:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = 0

    def city(self, ip):
        self.calls += 1
        if self.error:
            raise self.error
        return self.response


def test_get_area_codes_from_context_uses_geoip_without_source_requirement(
    monkeypatch,
):
    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", None)
    monkeypatch.setattr(
        zar_endpoints,
        "geoip_area_codes_from_ip",
        lambda ip: ["401", "339"],
    )

    context = {
        "ip": "8.8.8.8",
        "latest_context": {"url": "http://localhost:8080/one?pl=1&gip=1"},
    }

    assert zar_endpoints.get_area_codes_from_context(context) == ["401", "339"]
    assert context["latest_context"]["area_code_source"] == "geoip"


def test_get_area_codes_from_context_disables_geoip_without_gip_param(
    monkeypatch,
):
    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", None)
    monkeypatch.setattr(
        zar_endpoints,
        "geoip_area_codes_from_ip",
        lambda ip: (_ for _ in ()).throw(AssertionError("geoip should not run")),
    )

    context = {
        "ip": "8.8.8.8",
        "latest_context": {"url": "http://localhost:8080/one?pl=1"},
    }

    assert zar_endpoints.get_area_codes_from_context(context) is None


def test_get_area_codes_from_context_disables_geoip_with_gip_zero(
    monkeypatch,
):
    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", None)
    monkeypatch.setattr(
        zar_endpoints,
        "geoip_area_codes_from_ip",
        lambda ip: (_ for _ in ()).throw(AssertionError("geoip should not run")),
    )

    context = {
        "ip": "8.8.8.8",
        "latest_context": {"url": "http://localhost:8080/one?pl=1&gip=0"},
    }

    assert zar_endpoints.get_area_codes_from_context(context) is None


def _fail_all_geoip_lookups(monkeypatch):
    def fail(ip):
        raise AssertionError("geoip should not run")

    async def async_fail(ip):
        raise AssertionError("geoip should not run")

    monkeypatch.setattr(zar_endpoints, "geoip_area_codes_from_ip", fail)
    monkeypatch.setattr(zar_endpoints, "geoip_db_area_codes_from_ip", fail)
    monkeypatch.setattr(zar_endpoints, "async_geoip_area_codes_from_ip", async_fail)
    monkeypatch.setattr(
        zar_endpoints,
        "rb_warning",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError(f"unexpected rb_warning: {args}")
        ),
    )


@pytest.mark.parametrize(
    "query",
    [
        "pl=1",
        "pl=1&gip=",
        "pl=1&gip=0",
        "pl=1&gip=3",
        "pl=1&gip=true",
        "pl=1&gip=%20",
    ],
)
def test_targeting_skips_geoip_when_gip_missing_blank_or_unsupported(
    monkeypatch, query
):
    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", None)
    _fail_all_geoip_lookups(monkeypatch)

    def make_context():
        return {
            "ip": "8.8.8.8",
            "latest_context": {"url": f"http://localhost:8080/one?{query}"},
        }

    sync_context = make_context()
    async_context = make_context()

    assert zar_endpoints.get_targeting_from_context(sync_context) is None
    assert (
        asyncio.run(zar_endpoints.async_get_targeting_from_context(async_context))
        is None
    )
    assert "area_code_source" not in sync_context["latest_context"]
    assert "area_code_source" not in async_context["latest_context"]


@pytest.mark.parametrize(
    "query",
    [
        "pl=1&loc_interest_ms=&loc_physical_ms=9002212",
        "pl=1&loc_interest_ms=9002212",
        "pl=1&loc_physical_ms=9002212&loc_interest_ms=1012873",
        "pl=1&loc_physical_ms=9002212&loc_interest_ms=1018455&gm=2",
        "pl=1&loc_physical_ms=9002212&loc_interest_ms=1018455&gm=3",
        "pl=1&loc_physical_ms=XYZ",
        "s=bing&pl=1&loc_physical_ms=63978",
        "pl=1&loc_physical_ms=9002212&gip=1",
        "pl=1&loc_physical_ms=9002212&gip=2",
    ],
)
def test_criteria_targeting_matches_between_sync_and_async_without_geoip(
    client, monkeypatch, query
):
    if not zar_endpoints.CRITERIA_AREA_CODES:
        pytest.skip("Criteria area codes are not loaded")

    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", None)
    _fail_all_geoip_lookups(monkeypatch)

    url = f"http://localhost:8080/one?{query}"
    sync_result = zar_endpoints.get_targeting_from_context(
        {"ip": "8.8.8.8", "latest_context": {"url": url}}
    )
    async_result = asyncio.run(
        zar_endpoints.async_get_targeting_from_context(
            {"ip": "8.8.8.8", "latest_context": {"url": url}}
        )
    )

    assert sync_result == async_result
    if sync_result:
        assert sync_result["source"] == "criteria"


def test_get_area_codes_from_context_requires_session_source_param_for_geoip(
    monkeypatch,
):
    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", "src")
    monkeypatch.setattr(
        zar_endpoints,
        "geoip_area_codes_from_ip",
        lambda ip: (_ for _ in ()).throw(AssertionError("geoip should not run")),
    )

    context = {
        "ip": "8.8.8.8",
        "latest_context": {"url": "http://localhost:8080/one?pl=1&gip=1"},
    }

    assert zar_endpoints.get_area_codes_from_context(context) is None


def test_get_area_codes_from_context_requires_non_empty_session_source_for_geoip(
    monkeypatch,
):
    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", "src")
    monkeypatch.setattr(
        zar_endpoints,
        "geoip_area_codes_from_ip",
        lambda ip: (_ for _ in ()).throw(AssertionError("geoip should not run")),
    )

    context = {
        "ip": "8.8.8.8",
        "latest_context": {"url": "http://localhost:8080/one?pl=1&src=&gip=1"},
    }

    assert zar_endpoints.get_area_codes_from_context(context) is None


def test_get_area_codes_from_context_allows_non_empty_session_source_for_geoip(
    monkeypatch,
):
    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", "src")
    monkeypatch.setattr(
        zar_endpoints,
        "geoip_area_codes_from_ip",
        lambda ip: ["401"],
    )

    context = {
        "ip": "8.8.8.8",
        "latest_context": {"url": "http://localhost:8080/one?pl=1&src=abc&gip=1"},
    }

    assert zar_endpoints.get_area_codes_from_context(context) == ["401"]
    assert context["latest_context"]["area_code_source"] == "geoip"


def test_get_area_codes_from_context_uses_geoip_db_for_gip_two(monkeypatch):
    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", None)
    monkeypatch.setattr(
        zar_endpoints,
        "geoip_area_codes_from_ip",
        lambda ip: (_ for _ in ()).throw(AssertionError("web service should not run")),
    )
    monkeypatch.setattr(
        zar_endpoints,
        "geoip_db_area_codes_from_ip",
        lambda ip: ["401", "339"],
    )

    context = {
        "ip": "8.8.8.8",
        "latest_context": {"url": "http://localhost:8080/one?pl=1&gip=2"},
    }

    targeting = zar_endpoints.get_targeting_from_context(context)

    assert targeting == {"area_codes": ["401", "339"], "source": "geoip_db"}
    assert context["latest_context"]["area_code_source"] == "geoip_db"


def test_get_area_codes_from_context_gip_two_requires_session_source_param(
    monkeypatch,
):
    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", "src")
    monkeypatch.setattr(
        zar_endpoints,
        "geoip_db_area_codes_from_ip",
        lambda ip: (_ for _ in ()).throw(AssertionError("geoip db should not run")),
    )

    context = {
        "ip": "8.8.8.8",
        "latest_context": {"url": "http://localhost:8080/one?pl=1&gip=2"},
    }

    assert zar_endpoints.get_area_codes_from_context(context) is None


def test_async_get_targeting_from_context_uses_geoip_db_for_gip_two(monkeypatch):
    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", None)

    async def fail_async_web_service(ip):
        raise AssertionError("web service should not run")

    monkeypatch.setattr(
        zar_endpoints, "async_geoip_area_codes_from_ip", fail_async_web_service
    )
    monkeypatch.setattr(
        zar_endpoints,
        "geoip_db_area_codes_from_ip",
        lambda ip: ["401"],
    )

    context = {
        "ip": "8.8.8.8",
        "latest_context": {"url": "http://localhost:8080/one?pl=1&gip=2"},
    }

    targeting = asyncio.run(zar_endpoints.async_get_targeting_from_context(context))

    assert targeting == {"area_codes": ["401"], "source": "geoip_db"}


def test_geoip_db_area_codes_from_ip_reads_local_db_without_redis(monkeypatch):
    fake_response = SimpleNamespace(
        country=SimpleNamespace(iso_code="US"),
        subdivisions=SimpleNamespace(most_specific=SimpleNamespace(iso_code="RI")),
        location=SimpleNamespace(latitude=41.82, longitude=-71.41),
    )
    fake_reader = FakeGeoIPClient(response=fake_response)

    monkeypatch.setattr(
        geo_module,
        "get_number_pool_conn",
        lambda: (_ for _ in ()).throw(AssertionError("redis should not be used")),
    )
    monkeypatch.setattr(geo_module, "get_maxmind_geoip_db_reader", lambda: fake_reader)
    monkeypatch.setattr(
        geo_module,
        "_rank_area_codes_for_geoip_location",
        lambda country, subdivision, lat, lon: ["401", "339"],
    )

    assert geo_module.geoip_db_area_codes_from_ip("8.8.8.8") == ["401", "339"]
    assert fake_reader.calls == 1


def test_geoip_db_area_codes_from_ip_returns_none_without_reader(monkeypatch):
    monkeypatch.setattr(geo_module, "get_maxmind_geoip_db_reader", lambda: None)

    assert geo_module.geoip_db_area_codes_from_ip("8.8.8.8") is None


def test_geoip_db_area_codes_from_ip_returns_none_when_address_not_found(
    monkeypatch,
):
    fake_reader = FakeGeoIPClient(error=geoip2.errors.AddressNotFoundError("not found"))
    monkeypatch.setattr(geo_module, "get_maxmind_geoip_db_reader", lambda: fake_reader)

    assert geo_module.geoip_db_area_codes_from_ip("8.8.8.8") is None
    assert fake_reader.calls == 1


def test_geoip_area_codes_from_ip_caches_minimal_area_codes_in_redis(monkeypatch):
    fake_conn = FakeRedisConn()
    fake_response = SimpleNamespace(
        country=SimpleNamespace(iso_code="US"),
        subdivisions=SimpleNamespace(most_specific=SimpleNamespace(iso_code="RI")),
        location=SimpleNamespace(latitude=41.82, longitude=-71.41),
    )
    fake_client = FakeGeoIPClient(response=fake_response)

    monkeypatch.setattr(geo_module, "get_number_pool_conn", lambda: fake_conn)
    monkeypatch.setattr(geo_module, "get_maxmind_geoip_client", lambda: fake_client)
    monkeypatch.setattr(
        geo_module,
        "_rank_area_codes_for_geoip_location",
        lambda country, subdivision, lat, lon: ["401", "339"],
    )

    first_result = geo_module.geoip_area_codes_from_ip("8.8.8.8")
    second_result = geo_module.geoip_area_codes_from_ip("8.8.8.8")

    cache_key = f"{geo_module.MAXMIND_GEOIP_CACHE_KEY_PREFIX}:8.8.8.8"
    assert first_result == ["401", "339"]
    assert second_result == ["401", "339"]
    assert fake_client.calls == 1
    assert (
        fake_conn.expirations[cache_key] == geo_module.MAXMIND_GEOIP_CACHE_TTL_SECONDS
    )
    assert fake_conn.storage[cache_key] == json.dumps(["401", "339"])


def test_geoip_area_codes_from_ip_negative_caches_address_not_found(monkeypatch):
    fake_conn = FakeRedisConn()
    fake_client = FakeGeoIPClient(error=geoip2.errors.AddressNotFoundError("not found"))

    monkeypatch.setattr(geo_module, "get_number_pool_conn", lambda: fake_conn)
    monkeypatch.setattr(geo_module, "get_maxmind_geoip_client", lambda: fake_client)

    first_result = geo_module.geoip_area_codes_from_ip("8.8.8.8")
    second_result = geo_module.geoip_area_codes_from_ip("8.8.8.8")

    cache_key = f"{geo_module.MAXMIND_GEOIP_CACHE_KEY_PREFIX}:8.8.8.8"
    assert first_result is None
    assert second_result == []
    assert fake_client.calls == 1
    assert fake_conn.storage[cache_key] == json.dumps([])


def test_rank_area_codes_for_geoip_location_returns_single_candidate_when_close(
    monkeypatch,
):
    monkeypatch.setattr(
        geo_module,
        "AREA_CODES",
        {
            "401": {
                "Metro Area": "Providence, RI",
                "Latitude": "41.82",
                "Longitude": "-71.41",
                "Population": 1100000,
            },
            "508": {
                "Metro Area": "Worcester, MA",
                "Latitude": "42.26",
                "Longitude": "-71.8",
                "Population": 1200000,
            },
            "774": {
                "Metro Area": "Worcester, MA",
                "Latitude": "42.26",
                "Longitude": "-71.8",
                "Population": 1200000,
            },
        },
    )

    area_codes = geo_module._rank_area_codes_for_geoip_location(
        "US",
        "RI",
        41.82,
        -71.41,
    )

    assert area_codes == ["401"]


def test_rank_area_codes_for_geoip_location_returns_up_to_three_candidates_when_far(
    monkeypatch,
):
    monkeypatch.setattr(
        geo_module,
        "AREA_CODES",
        {
            "401": {
                "Metro Area": "Providence, RI",
                "Latitude": "41.82",
                "Longitude": "-71.41",
                "Population": 1100000,
            },
            "508": {
                "Metro Area": "Worcester, MA",
                "Latitude": "42.26",
                "Longitude": "-71.8",
                "Population": 1200000,
            },
            "774": {
                "Metro Area": "Worcester, MA",
                "Latitude": "42.26",
                "Longitude": "-71.8",
                "Population": 1000000,
            },
            "339": {
                "Metro Area": "Boston, MA",
                "Latitude": "42.36",
                "Longitude": "-71.06",
                "Population": 2000000,
            },
            "781": {
                "Metro Area": "Boston, MA",
                "Latitude": "42.36",
                "Longitude": "-71.06",
                "Population": 1600000,
            },
        },
    )

    area_codes = geo_module._rank_area_codes_for_geoip_location(
        "US",
        "RI",
        36.0,
        -80.0,
    )

    assert area_codes == ["401", "508", "774"]


def test_live_geoip_area_codes_for_rhode_island_ip(client):
    if not (settings.MAXMIND_GEOIP_ACCOUNT_ID and settings.MAXMIND_GEOIP_LICENSE_KEY):
        pytest.skip("MaxMind credentials are not configured")

    if not zar_endpoints.pool_api:
        pytest.skip("Number pool is not available")

    conn = geo_module.get_number_pool_conn()
    if not conn:
        pytest.skip("Redis connection is not available")

    conn.delete(f"{geo_module.MAXMIND_GEOIP_CACHE_KEY_PREFIX}:{LIVE_MAXMIND_TEST_IP}")
    zar_endpoints.pool_api._reset_pool(LIVE_AREA_CODE_POOL_ID, preserve=False)
    client.cookies.clear()

    req = copy.deepcopy(LIVE_PAGE_REQUEST)
    url = req["properties"]["url"]
    url = f"{url}&gip=1"
    if settings.SESSION_SOURCE_PARAM:
        url = f"{url}&{settings.SESSION_SOURCE_PARAM}=integration"

    req["properties"]["url"] = url
    req["properties"]["pool_context"] = {"url": url}

    start = time.time()
    response = client.post(
        f"{settings.API_V2_STR}/page",
        json=req,
        headers={"x-forwarded-for": LIVE_MAXMIND_TEST_IP},
    )
    info(f"Live geoip request took {time.time() - start:.2f} seconds")

    assert response.status_code == 200, response.text

    data = response.json()
    pool_data = data.get("pool_data", None)
    assert pool_data
    number = pool_data.get("number", "")
    assert number.startswith("401")

    number_ctx = zar_endpoints.pool_api.get_pool_number_context(number)
    assert number_ctx

    latest_context = number_ctx.get("request_context", {}).get("latest_context", {})
    assert latest_context.get("area_code_source") == "geoip"


def test_live_geoip_db_area_codes_for_rhode_island_ip():
    if not geo_module._resolve_maxmind_geoip_db_path():
        pytest.skip("MaxMind GeoIP database is not available")

    geo_module.close_maxmind_geoip_db()
    try:
        assert geo_module.get_maxmind_geoip_db_reader() is not None
        area_codes = geo_module.geoip_db_area_codes_from_ip(LIVE_MAXMIND_TEST_IP)
    finally:
        geo_module.close_maxmind_geoip_db()

    assert area_codes
    assert area_codes[0] == "401"


def test_live_geoip_db_endpoint_page_uses_gip_two(client):
    if not geo_module._resolve_maxmind_geoip_db_path():
        pytest.skip("MaxMind GeoIP database is not available")

    if not zar_endpoints.pool_api:
        pytest.skip("Number pool is not available")

    zar_endpoints.pool_api._reset_pool(LIVE_AREA_CODE_POOL_ID, preserve=False)
    client.cookies.clear()

    req = copy.deepcopy(LIVE_PAGE_REQUEST)
    url = f"{req['properties']['url']}&gip=2"
    if settings.SESSION_SOURCE_PARAM:
        url = f"{url}&{settings.SESSION_SOURCE_PARAM}=integration"

    req["properties"]["url"] = url
    req["properties"]["pool_context"] = {"url": url}

    response = client.post(
        f"{settings.API_V2_STR}/page",
        json=req,
        headers={"x-forwarded-for": LIVE_MAXMIND_TEST_IP},
    )
    assert response.status_code == 200, response.text

    pool_data = response.json().get("pool_data", None)
    assert pool_data
    number = pool_data.get("number", "")
    assert number.startswith("401")

    number_ctx = zar_endpoints.pool_api.get_pool_number_context(number)
    assert number_ctx

    latest_context = number_ctx.get("request_context", {}).get("latest_context", {})
    assert latest_context.get("area_code_source") == "geoip_db"


def test_criteria_miss_falls_back_to_geoip_when_gip_is_set(monkeypatch):
    monkeypatch.setattr(settings, "SESSION_SOURCE_PARAM", None)
    monkeypatch.setattr(zar_endpoints, "CRITERIA_AREA_CODES", {"9002212": {"area_codes": ["401"], "state": "RI"}})
    monkeypatch.setattr(settings, "CRITERIA_AREA_CODES_PATH", "configured")

    geoip_calls = []

    def fake_geoip(ip):
        geoip_calls.append(ip)
        return ["617"]

    monkeypatch.setattr(zar_endpoints, "geoip_area_codes_from_ip", fake_geoip)

    # Unknown criteria ID + gip=1 falls back to GeoIP
    miss_ctx = {
        "ip": "8.8.8.8",
        "latest_context": {"url": "http://localhost:8080/one?pl=1&loc_physical_ms=UNKNOWN&gip=1"},
    }
    assert zar_endpoints.get_targeting_from_context(miss_ctx) == {
        "area_codes": ["617"],
        "source": "geoip",
    }
    assert asyncio.run(zar_endpoints.async_get_targeting_from_context(copy.deepcopy(miss_ctx))) == {
        "area_codes": ["617"],
        "source": "geoip",
    }
    assert len(geoip_calls) == 2

    # Valid criteria ID + gip=1 uses criteria and does NOT call GeoIP
    hit_ctx = {
        "ip": "8.8.8.8",
        "latest_context": {"url": "http://localhost:8080/one?pl=1&loc_physical_ms=9002212&gip=1"},
    }
    assert zar_endpoints.get_targeting_from_context(hit_ctx) == {
        "area_codes": ["401"],
        "source": "criteria",
    }
    assert asyncio.run(zar_endpoints.async_get_targeting_from_context(copy.deepcopy(hit_ctx))) == {
        "area_codes": ["401"],
        "source": "criteria",
    }
    assert len(geoip_calls) == 2


def test_rank_area_codes_for_us_geoip_excludes_non_us_area_codes():
    # Near Buffalo, NY / Toronto, ON border with no subdivision specified
    area_codes = geo_module._rank_area_codes_for_geoip_location("US", None, 43.25, -79.2)
    assert area_codes
    for area_code in area_codes:
        region = geo_module._get_area_code_region_code(geo_module.AREA_CODES[area_code])
        assert region in geo_module.US_STATE_CODES

    # Verify fixed coordinate signs for Guam, Saipan, and American Samoa
    assert float(geo_module.AREA_CODES["670"]["Longitude"]) > 0
    assert float(geo_module.AREA_CODES["671"]["Longitude"]) > 0
    assert float(geo_module.AREA_CODES["684"]["Latitude"]) < 0


def test_geoip_db_area_codes_from_ip_caches_results_and_skips_transient_errors(
    monkeypatch,
):
    fake_response = SimpleNamespace(
        country=SimpleNamespace(iso_code="US"),
        subdivisions=SimpleNamespace(most_specific=SimpleNamespace(iso_code="RI")),
        location=SimpleNamespace(latitude=41.82, longitude=-71.41),
    )
    fake_reader = FakeGeoIPClient(response=fake_response)
    monkeypatch.setattr(geo_module, "get_maxmind_geoip_db_reader", lambda: fake_reader)
    monkeypatch.setattr(
        geo_module,
        "_rank_area_codes_for_geoip_location",
        lambda country, subdivision, lat, lon: ["401", "339"],
    )

    first = geo_module.geoip_db_area_codes_from_ip("8.8.4.4")
    first.append("999")  # Mutating returned list must not corrupt cache
    second = geo_module.geoip_db_area_codes_from_ip("8.8.4.4")

    assert second == ["401", "339"]
    assert fake_reader.calls == 1

    # Transient runtime errors should NOT be cached
    error_reader = FakeGeoIPClient(error=RuntimeError("transient io error"))
    monkeypatch.setattr(geo_module, "get_maxmind_geoip_db_reader", lambda: error_reader)
    assert geo_module.geoip_db_area_codes_from_ip("8.8.4.4") is None
    assert geo_module.geoip_db_area_codes_from_ip("8.8.4.4") is None
    assert error_reader.calls == 2


def test_postal_code_lat_lon_cache_avoids_repeat_pgeocode_lookups(monkeypatch):
    calls = []

    def fake_query(zip_code):
        calls.append(zip_code)
        return SimpleNamespace(latitude=41.82, longitude=-71.41)

    geo_module._get_postal_code_lat_lon.cache_clear()
    monkeypatch.setattr(geo_module.nomi, "query_postal_code", fake_query)

    try:
        dist1 = geo_module.zip_to_area_code_distance("02903", "401")
        dist2 = geo_module.zip_to_area_code_distance("02903", "401")
        assert dist1 == dist2 == 0.0
        assert calls == ["02903"]
    finally:
        geo_module._get_postal_code_lat_lon.cache_clear()

