"""Pad fee from the public board: the price is computed by a rule, never picked."""
import json

import httpx
import pytest

from ground_segment import daemon, dispatcher
from ground_segment.client import Client
from ground_segment.daemon import Quote, board_quote, pad_tariff_actions

US = "co-us"


def pad(price, company="co-a", node="earth_x", kind="launch_rideshare", lid="lst-1"):
    return {"id": lid, "company_id": company, "node_id": node, "service_kind": kind, "unit_price": price,
            "capacity": 4.0, "description": "pad"}


def quote(listings, floor=0.0, **kw):
    return board_quote(listings, service_kind="launch_rideshare", own_company_id=US, floor=floor, **kw)


def test_the_price_matches_the_lowest_competitor():
    q = quote([pad(3500.0, lid="a"), pad(700.0, "co-b", lid="b"), pad(4500.0, "co-c", lid="c")])
    assert q.price == 700.0 and q.matched["id"] == "b" and q.considered == 3


def test_our_own_listing_is_not_a_competitor():
    assert quote([pad(100.0, company=US), pad(900.0)]).price == 900.0


def test_other_service_kinds_are_ignored():
    assert quote([pad(5.0, kind="survey_intel"), pad(900.0)]).price == 900.0


def test_the_price_never_goes_under_the_floor():
    q = quote([pad(400.0)], floor=1000.0)
    assert q.price == 1000.0 and q.matched is None and q.floor == 1000.0


def test_no_competitor_means_no_price():
    assert quote([]) is None
    assert quote([pad(100.0, company=US), pad(50.0, kind="haulage")]) is None


@pytest.mark.parametrize("bad", [0, -5.0, None, "700", True])
def test_listings_without_a_usable_price_are_ignored(bad):
    assert quote([pad(bad), pad(800.0, "co-b")]).price == 800.0


def test_only_the_given_nodes_are_comparable():
    board = [pad(400.0, node="earth_vandenberg"), pad(3500.0, "co-b", "earth_saxavord")]
    assert quote(board, nodes={"earth_saxavord", "earth_plesetsk"}).price == 3500.0


def test_a_price_cap_keeps_per_tonne_rides_out_of_the_comparison():
    board = [pad(26000.0), pad(30000.0, "co-b")]
    assert quote(board, max_price=10000.0) is None


def test_ties_are_broken_the_same_way_every_time():
    board = [pad(700.0, "co-b", lid="lst-9"), pad(700.0, "co-a", lid="lst-2")]
    assert quote(board).matched["id"] == "lst-2" and quote(list(reversed(board))).matched["id"] == "lst-2"


def test_the_quote_becomes_two_separate_batches_that_match_the_server_schema():
    spec = dispatcher.load_spec(dispatcher.BUNDLED_SCHEMA_PATH)
    batches = pad_tariff_actions(Quote(700.0, None, 3, 0.0), "earth_andoya", "pad access")
    assert [len(b) for b in batches] == [1, 1]
    assert [b[0]["kind"] for b in batches] == ["set_earth_pad_tariff", "publish_service_listing"]
    assert batches[0][0]["launch_fee_usd"] == 700.0 == batches[1][0]["unit_price"]
    assert "dish_peering_fee_usd" not in batches[0][0]  # we own no dish
    assert [e for b in batches for a in b for e in dispatcher.validate_action(a, spec)] == []


def test_the_rule_on_a_recorded_board(tmp_path):
    """The board as recorded at tick 2222 (prices and nodes only)."""
    board = [pad(4500.0, "co-36899", "earth_mojave", lid="1"), pad(4500.0, "co-36899", "earth_plesetsk", lid="2"),
             pad(3900.0, "co-36906", "earth_woomera", lid="3"), pad(3500.0, "co-36910", "earth_saxavord", lid="4"),
             pad(26000.0, "co-36931", "earth_vandenberg", lid="5"), pad(700.0, "co-36931", "earth_vandenberg", lid="6")]
    assert quote(board, max_price=10000.0).price == 700.0
    assert quote(board, max_price=10000.0, nodes={"earth_saxavord", "earth_plesetsk"}).price == 3500.0


def test_the_listings_read_is_a_plain_get_with_no_body():
    seen = []

    def handler(req):
        seen.append((req.method, req.url.path, req.read()))
        return httpx.Response(200, json={"listings": [], "tick": 1})
    client = Client("https://example.test", "sr-secret", transport=httpx.MockTransport(handler), backoff_s=(0, 0, 0))
    import asyncio
    status, body = asyncio.run(client.listings())
    assert status == 200 and body == {"listings": [], "tick": 1}
    assert seen == [("GET", "/v1/p2p/listings", b"")]
