import time

import pytest
from tlbx import st, pp

from app.number_pool import (
    NUMBER_POOL_CACHE_EXPIRATION,
    NUMBER_POOL_MAX_CONTEXT_VISITS,
    NumberPoolAPI,
    NumberMaxRenewalExceeded,
    NumberPoolEmpty,
    NumberNotFound,
    NumberStatus,
)


pool_api = NumberPoolAPI()
pool_api.init_pools()

DEFAULT_POOL_ID = 1
OTHER_POOL_ID = 2
AREA_CODE_POOL_ID = 3


def test_pool_lease_number():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    num = pool_api.lease_number(DEFAULT_POOL_ID, {})  # Should lease random number
    assert num
    print("number:", num)
    new_num = pool_api.lease_number(DEFAULT_POOL_ID, {}, target_number=num)
    assert num != new_num  # Not available, should lease random number
    print("number:", new_num)
    new_num = pool_api.lease_number(DEFAULT_POOL_ID, {}, target_number=num, renew=True)
    assert num == new_num  # Should renew the number
    print("number:", new_num)
    taken = pool_api._get_taken_numbers(DEFAULT_POOL_ID)
    assert len(taken) == 2
    pp(taken)


def test_pool_update_number():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    num = pool_api.lease_number(DEFAULT_POOL_ID, dict(sid="1"))
    assert num
    print("number:", num)
    ctx = pool_api.get_pool_number_context(num)
    request_context = ctx["request_context"]
    request_context["foo"] = "bar"
    pool_api.update_number(DEFAULT_POOL_ID, num, request_context, merge=True)
    ctx = pool_api.get_pool_number_context(num)
    assert ctx["request_context"]["foo"] == "bar"

    # Should fail to update number
    request_context["sid"] = "2"
    request_context["foo"] = "baz"
    pool_api.update_number(DEFAULT_POOL_ID, num, request_context, merge=True)
    ctx = pool_api.get_pool_number_context(num)
    assert ctx["request_context"]["foo"] == "bar"


def test_pool_lease_invalid_number():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    with pytest.raises(NumberNotFound):
        num = pool_api.lease_number(DEFAULT_POOL_ID, {}, target_number="1234")


def test_pool_take_expired_number():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    num = pool_api.lease_number(DEFAULT_POOL_ID, {})
    pool_api._set_number_renewed_at(num, time.time() - 2e6)  # Should be expired...

    num2 = pool_api.lease_number(DEFAULT_POOL_ID, {})
    pool_api._set_number_renewed_at(num2, time.time() - 1e6)  # Should be expired...

    # Take remaining 2 numbers to none are free: assumes there are still 4 in test pool!
    num3 = pool_api.lease_number(DEFAULT_POOL_ID, {})
    num4 = pool_api.lease_number(DEFAULT_POOL_ID, {})

    new_num = pool_api.lease_number(DEFAULT_POOL_ID, dict(foo="bar"))
    assert num == new_num  # Should take the oldest expired number
    ctx = pool_api.get_pool_number_context(num)
    assert "foo" in ctx.get("request_context", None)


def test_pool_cache_expiration_override(monkeypatch):
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    num = pool_api.lease_number(DEFAULT_POOL_ID, {})
    ctx = pool_api.get_pool_number_context(num)
    ctx["renewed_at"] = time.time() - NUMBER_POOL_CACHE_EXPIRATION - 1
    pool_api.set_number_context(num, ctx)

    pool_properties = pool_api.get_pool_properties(DEFAULT_POOL_ID).copy()
    pool_properties["cache_expiration"] = NUMBER_POOL_CACHE_EXPIRATION
    monkeypatch.setitem(
        pool_api._pool_properties_cache, DEFAULT_POOL_ID, pool_properties
    )
    assert pool_api.get_number_status(num)[0] == NumberStatus.EXPIRED

    pool_properties["cache_expiration"] = 2 * 60 * 60
    assert pool_api.get_number_status(num)[0] == NumberStatus.TAKEN


def test_pool_max_renewal_time():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    num = pool_api.lease_number(DEFAULT_POOL_ID, {})
    ctx = pool_api.get_pool_number_context(num)
    ctx["leased_at"] = time.time() - 1e6
    pool_api.set_number_context(num, ctx)
    with pytest.raises(NumberMaxRenewalExceeded):
        pool_api.lease_number(DEFAULT_POOL_ID, {}, target_number=num, renew=True)


def test_pool_full():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    numbers = pool_api._get_pool_numbers(DEFAULT_POOL_ID)
    first = None
    for number in numbers:
        num = pool_api.lease_number(DEFAULT_POOL_ID, {}, target_number=number)
        if not first:
            first = num

    with pytest.raises(NumberPoolEmpty):
        res = pool_api.lease_number(DEFAULT_POOL_ID, {})

    assert pool_api._get_least_recently_renewed(DEFAULT_POOL_ID)[0] == first


def test_pool_reinit():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    pool_api.init_pools()
    res = pool_api.lease_number(DEFAULT_POOL_ID, {})
    taken = pool_api._get_taken_numbers(DEFAULT_POOL_ID)
    assert len(taken) == 1


def test_pool_get_stats():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    pool_api.lease_number(DEFAULT_POOL_ID, dict(foo="bar", baz="bar"))
    stats = pool_api.get_all_pool_stats(with_contexts=True)
    pp(stats)


def test_pool_renew_with_session_id():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)

    ctx = dict(sid="1234", visits={1: dict(foo="bar")})
    num = pool_api.lease_number(DEFAULT_POOL_ID, ctx)  # Should lease random number
    assert num
    print("number:", num)

    ctx = dict(sid="1234", visits={2: dict(baz="bar")})
    new_num = pool_api.lease_number(DEFAULT_POOL_ID, ctx, target_number=num, renew=True)
    assert new_num == num
    num_ctx = pool_api.get_pool_number_context(num)
    assert len(num_ctx["request_context"]["visits"]) == 2

    # Retry renewal with SID mismatch, should get random number
    ctx["sid"] = "5678"
    new_num = pool_api.lease_number(DEFAULT_POOL_ID, ctx, target_number=num, renew=True)
    assert new_num != num


@pytest.mark.parametrize("operation", ["renew", "update"])
def test_pool_visit_context_retains_most_recently_updated(operation):
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    sid = "synthetic-visit-session"
    visit_ids = [
        f"synthetic-visit-{index}" for index in range(NUMBER_POOL_MAX_CONTEXT_VISITS)
    ]
    number = pool_api.lease_number(
        DEFAULT_POOL_ID,
        dict(
            sid=sid,
            visits={visit_id: dict(marker="original") for visit_id in visit_ids},
            latest_context=dict(marker="preserved"),
        ),
    )
    assert number

    expected_ids = list(visit_ids)
    updates = [
        (visit_ids[0], "refreshed"),
        ("synthetic-new-visit", "new"),
        (visit_ids[1], "returned"),
        (visit_ids[0], "refreshed"),
    ]
    for visit_id, marker in updates:
        request_context = dict(sid=sid, visits={visit_id: dict(marker=marker)})
        if operation == "renew":
            assert (
                pool_api.lease_number(
                    DEFAULT_POOL_ID, request_context, target_number=number, renew=True
                )
                == number
            )
        else:
            pool_api.update_number(DEFAULT_POOL_ID, number, request_context, merge=True)

        expected_ids = [
            stored_id for stored_id in expected_ids if stored_id != visit_id
        ]
        expected_ids.append(visit_id)
        expected_ids = expected_ids[-NUMBER_POOL_MAX_CONTEXT_VISITS:]
        stored_context = pool_api.get_pool_number_context(number)["request_context"]
        visits = stored_context["visits"]
        assert len(visits) == NUMBER_POOL_MAX_CONTEXT_VISITS
        assert list(visits) == expected_ids
        assert visits[visit_id] == dict(marker=marker)
        assert visits[visit_ids[0]] == dict(marker="refreshed")
        assert stored_context["latest_context"] == dict(marker="preserved")


def test_pool_session_number_map():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)

    ctx = dict(sid="1234", visits={1: dict(foo="bar")})
    num = pool_api.lease_number(DEFAULT_POOL_ID, ctx)  # Should lease random number
    assert num
    print("number:", num)

    # no target specified, but sid->number map should have it
    new_num = pool_api.lease_number(DEFAULT_POOL_ID, ctx)  # Should lease same number
    assert new_num == num
    print("number:", num)

    # target matches
    new_num = pool_api.lease_number(
        DEFAULT_POOL_ID, ctx, target_number=num, renew=True
    )  # Should lease same number
    assert new_num == num
    print("number:", num)

    # Get another random number
    ctx2 = dict(sid="5678", visits={2: dict(foo="bar")})
    num2 = pool_api.lease_number(DEFAULT_POOL_ID, ctx2)  # Should lease random number
    assert num2
    print("number:", num2)

    # target and session number mismatch
    new_num = pool_api.lease_number(
        DEFAULT_POOL_ID, ctx, target_number=num2, renew=True
    )  # Should return previous num
    assert new_num == num
    print("number:", num)


def test_pool_multi_pool_sid():
    pool_api._reset_pools(preserve=False)

    ctx = dict(sid="1234", visits={1: dict(foo="bar")})
    num = pool_api.lease_number(DEFAULT_POOL_ID, ctx)  # Should lease random number
    assert num
    print("number:", num)

    new_num = pool_api.lease_number(
        OTHER_POOL_ID, ctx
    )  # Should lease diff number from second pool
    assert new_num != num
    print("number:", num)

    new_num2 = pool_api.lease_number(
        OTHER_POOL_ID, ctx
    )  # Should get same number due to SID
    assert new_num2 == new_num
    print("number:", num)

    taken = pool_api._get_taken_numbers(DEFAULT_POOL_ID)
    assert len(taken) == 1

    taken = pool_api._get_taken_numbers(OTHER_POOL_ID)
    assert len(taken) == 1


def test_pool_reset_removes_stale_session_number_map():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)

    ctx = dict(sid="1234", visits={1: dict(foo="bar")})
    num = pool_api.lease_number(DEFAULT_POOL_ID, ctx)
    assert num
    assert pool_api._get_session_number(DEFAULT_POOL_ID, ctx) == num

    remaining_numbers = pool_api._get_pool_numbers(DEFAULT_POOL_ID) - {num}
    pool_api._reset_pool(DEFAULT_POOL_ID, numbers=remaining_numbers, preserve=True)

    assert pool_api._get_session_number(DEFAULT_POOL_ID, ctx) is None

    new_num = pool_api.lease_number(DEFAULT_POOL_ID, ctx)
    assert new_num
    assert new_num != num
    assert new_num in remaining_numbers


def test_pool_route_cache_ignores_anonymous_callers():
    context = dict(
        pool_id=DEFAULT_POOL_ID,
        leased_at=time.time(),
        renewed_at=time.time(),
        request_context=dict(sid="1234"),
    )

    pool_api.set_cached_route_context("anonymous", "5551237777", context)
    assert pool_api.get_cached_route_context("anonymous", "5551237777") is None

    pool_api.set_cached_route_context("266696687", "5551237777", context)
    assert pool_api.get_cached_route_context("266696687", "5551237777") is None


def test_pool_area_code():
    pool_api._reset_pool(AREA_CODE_POOL_ID, preserve=False)
    ctx = {}

    # 1) Lease with area code
    num = pool_api.lease_number(AREA_CODE_POOL_ID, ctx, target_area_codes=["401"])
    print("number:", num)
    assert num and num.startswith("401")

    # 2) Request with no area code
    num = pool_api.lease_number(AREA_CODE_POOL_ID, ctx, target_area_codes=None)
    print("number:", num)
    assert num and num.startswith("878")

    # 3) Request with invalid area code
    with pytest.raises(AssertionError):
        num = pool_api.lease_number(AREA_CODE_POOL_ID, ctx, target_area_codes=["xyz"])

    # 4) Exhaust 401 (2 numbers) and hit fallback
    num = pool_api.lease_number(AREA_CODE_POOL_ID, ctx, target_area_codes=["401"])
    print("number:", num)
    assert num and num.startswith("401")

    # Should get the fallback
    num = pool_api.lease_number(AREA_CODE_POOL_ID, ctx, target_area_codes=["401"])
    print("number:", num)
    assert num and num.startswith("878")

    # 5) Tet multiple area codes
    num = pool_api.lease_number(
        AREA_CODE_POOL_ID, ctx, target_area_codes=["339", "781"]
    )
    print("number:", num)
    assert num and num.startswith("339")

    num = pool_api.lease_number(
        AREA_CODE_POOL_ID, ctx, target_area_codes=["339", "781"]
    )
    print("number:", num)
    assert num and num.startswith("781")


def test_pool_reset_without_preserve_removes_deleted_numbers():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    all_numbers = pool_api._get_pool_numbers(DEFAULT_POOL_ID)
    removed_number = next(iter(all_numbers))
    remaining_numbers = all_numbers - {removed_number}

    pool_api._reset_pool(DEFAULT_POOL_ID, numbers=remaining_numbers, preserve=False)

    assert pool_api._get_pool_numbers(DEFAULT_POOL_ID) == remaining_numbers
    assert removed_number not in pool_api._get_free_numbers(DEFAULT_POOL_ID)
    assert removed_number not in pool_api._get_taken_numbers(DEFAULT_POOL_ID)

    # Restore full pool for subsequent tests
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)


def test_pool_reset_public_method_acquires_lock(monkeypatch):
    from redis.exceptions import LockError
    from app.number_pool import NumberPoolUnavailable

    class FailingLock:
        def __enter__(self):
            raise LockError("locked")

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(pool_api, "_get_pool_lock", lambda pool_id: FailingLock())
    with pytest.raises(NumberPoolUnavailable):
        pool_api.reset_pool(DEFAULT_POOL_ID, preserve=True)


def test_pool_area_code_reclaims_expired_number_via_zrangebyscore():
    pool_api._reset_pool(AREA_CODE_POOL_ID, preserve=False)

    # Exhaust both 401 numbers in test area code pool
    first = pool_api.lease_number(AREA_CODE_POOL_ID, {}, target_area_codes=["401"])
    second = pool_api.lease_number(AREA_CODE_POOL_ID, {}, target_area_codes=["401"])
    assert first.startswith("401") and second.startswith("401")

    # Expire the second 401 number (updates both JSON context and ZSET score)
    pool_api._set_number_renewed_at(second, time.time() - NUMBER_POOL_CACHE_EXPIRATION - 60)

    reclaimed = pool_api.lease_number(AREA_CODE_POOL_ID, {}, target_area_codes=["401"])
    assert reclaimed == second


def test_pool_properties_missing_respects_rollbar_disabled(monkeypatch):
    from app import number_pool as number_pool_module
    from app.core.config import settings

    calls = []
    monkeypatch.setattr(settings, "ROLLBAR_ENABLED", False)
    monkeypatch.setattr(
        number_pool_module.rollbar,
        "report_message",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    assert pool_api.get_pool_properties(999999) == {}
    assert calls == []


def test_pool_sid_mapping_uses_ttl_key_and_prunes_on_takeover():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    ctx_a = dict(sid="sid-ttl-a", visits={"v1": {"x": 1}})
    num = pool_api.lease_number(DEFAULT_POOL_ID, ctx_a)
    sid_key_a = pool_api._get_session_number_key(DEFAULT_POOL_ID, "sid-ttl-a")

    assert pool_api.conn.get(sid_key_a) == num
    assert pool_api.conn.ttl(sid_key_a) > 0

    # Expire num and take it over with session B -> session A's SID mapping should be pruned
    pool_api._set_number_renewed_at(num, time.time() - NUMBER_POOL_CACHE_EXPIRATION - 60)
    ctx_b = dict(sid="sid-ttl-b", visits={"v2": {"y": 2}})
    taken_by_b = pool_api.lease_number(DEFAULT_POOL_ID, ctx_b, target_number=num)
    assert taken_by_b == num
    assert pool_api._get_session_number(DEFAULT_POOL_ID, ctx_a) is None
    assert pool_api._get_session_number(DEFAULT_POOL_ID, ctx_b) == num


def test_pool_stale_sid_recovers_on_reassignment_and_removal():
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)
    ctx_a = dict(sid="sid-stale-a", visits={"va": {"owner": "a"}})
    num_a = pool_api.lease_number(DEFAULT_POOL_ID, ctx_a)

    # Simulate stale SID mapping pointing to a number now owned by session B,
    # while session A sends a different target_number (sid_number_mismatch=True)
    ctx_b = dict(sid="sid-stale-b", visits={"vb": {"owner": "b"}})
    num_b = pool_api.lease_number(DEFAULT_POOL_ID, ctx_b)
    pool_api._add_session_number(DEFAULT_POOL_ID, "sid-stale-a", num_b)

    recovered = pool_api.lease_number(
        DEFAULT_POOL_ID,
        dict(sid="sid-stale-a", visits={"va2": {"owner": "a"}}),
        target_number=num_a,
        renew=True,
    )
    assert recovered and recovered != num_b
    # Ensure session B's visit context was NOT leaked into session A's new lease
    recovered_ctx = pool_api.get_pool_number_context(recovered)["request_context"]
    assert "vb" not in (recovered_ctx.get("visits") or {})

    # Simulate stale SID mapping pointing to a removed number not in pool
    pool_api._add_session_number(DEFAULT_POOL_ID, "sid-stale-removed", "0000000000")
    fresh = pool_api.lease_number(
        DEFAULT_POOL_ID, dict(sid="sid-stale-removed", visits={"vr": {"ok": 1}})
    )
    assert fresh and fresh != "0000000000"
    pool_api._reset_pool(DEFAULT_POOL_ID, preserve=False)


def test_get_number_pool_conn_verifies_connection_with_ping(monkeypatch):
    from app import number_pool as number_pool_module

    class FailingRedis:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def ping(self):
            raise ConnectionError("redis down")

    prev_conn = number_pool_module.number_pool_conn
    monkeypatch.setattr(number_pool_module.redis, "Redis", FailingRedis)
    monkeypatch.setattr(number_pool_module.time, "sleep", lambda _: None)
    try:
        conn = number_pool_module.get_number_pool_conn(tries=2, refresh=True)
        assert conn is None
        assert number_pool_module.number_pool_conn is prev_conn

        prev_api_conn = pool_api.conn
        with pytest.raises(number_pool_module.NumberPoolUnavailable):
            pool_api.refresh_conn(conn_tries=1)
        assert pool_api.conn is prev_api_conn
    finally:
        number_pool_module.number_pool_conn = prev_conn


def test_init_pools_sets_seven_day_ttl_on_legacy_sid_hash_once():
    from app.number_pool import NUMBER_POOL_MAX_RENEWAL_AGE

    hash_name = pool_api._get_session_number_hash_name(DEFAULT_POOL_ID)
    pool_api.conn.delete(hash_name)
    pool_api.conn.hset(hash_name, "legacy-sid", "5554441234")
    assert pool_api.conn.ttl(hash_name) == -1

    try:
        pool_api.init_pools(pool_ids=[DEFAULT_POOL_ID])
        ttl = pool_api.conn.ttl(hash_name)
        assert 0 < ttl <= NUMBER_POOL_MAX_RENEWAL_AGE

        # Subsequent init_pools must not extend an already-set TTL
        pool_api.conn.expire(hash_name, 120)
        pool_api.init_pools(pool_ids=[DEFAULT_POOL_ID])
        assert 0 < pool_api.conn.ttl(hash_name) <= 120
    finally:
        pool_api.conn.delete(hash_name)



