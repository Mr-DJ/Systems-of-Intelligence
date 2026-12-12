"""The public-data sampler (issue #104, stage 1): free public endpoints into tables, on a timer.
Run: .venv/bin/python -m pytest tests/dev1 -q"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ground_segment import observer  # noqa: E402
from ground_segment.ingestor import open_db  # noqa: E402


def macro(tick, beamed, compute=400.0):
    return {"tick": tick, "sectors": {
        "beamed_energy": {"tick_world_supply": beamed, "demand_capacity": 132.7, "clearing_price_usd": 480 / (1 + 0.65 * beamed / 132.7),
                          "base_price_usd": 480.0},
        "orbital_compute": {"tick_world_supply": compute, "demand_capacity": 104.0, "clearing_price_usd": 175.0, "base_price_usd": 620.0}}}


BOARD = {"tick": 3939, "leaderboard": [
    {"rank": 1, "score": {"company_id": "co-36927", "name": "Banjo Aeronautics", "net_economic_value": 52305168.5,
                          "physical_off_earth_assets_value": 12152822.1, "utility_revenue": 0.0, "contracts_completed": 3,
                          "rfp_wins": 0, "booster_recovered_count": 0, "cash": 0.0}},
    {"rank": 58, "score": {"company_id": "co-36919", "name": "Kevin Swarm", "net_economic_value": 2893496.3,
                           "physical_off_earth_assets_value": 12427.8, "utility_revenue": 0.0, "contracts_completed": 0}},
    {"rank": 59, "score": {"name": "no id"}}, "junk"]}
CATALOG = {"tick": 3884, "nodes": [
    {"id": "geo_ring", "collision_risk_pct": 3.115, "orbital_debris_t": 1.26},
    {"id": "sso_polar", "collision_risk_pct": 100.0, "orbital_debris_t": 400.0},
    {"id": "earth_andoya"}]}  # a spaceport: no risk figure, not stored


def test_rows_are_taken_from_real_payload_shapes():
    assert observer.market_rows(macro(3884, 242.8))[0][:3] == (3884, "beamed_energy", 242.8)
    rows = observer.leaderboard_rows(BOARD)
    assert [(r[1], r[3], r[4]) for r in rows] == [("co-36927", 1, 52305168.5), ("co-36919", 58, 2893496.3)]
    assert rows[1][8] is None  # a column the payload left out stays NULL
    assert observer.risk_rows(CATALOG) == [(3884, "geo_ring", 3.115, 1.26), (3884, "sso_polar", 100.0, 400.0)]


def test_a_payload_without_a_tick_stores_nothing():
    assert observer.market_rows({"sectors": {}}) == observer.leaderboard_rows({}) == observer.risk_rows({"nodes": []}) == []


def test_store_writes_each_table_and_a_repeat_of_a_tick_keeps_one_row(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    assert observer.store(conn, macro(3884, 242.8), BOARD, CATALOG) == {"market": 2, "leaderboard": 2, "risk": 2}
    observer.store(conn, macro(3884, 243.0), BOARD, CATALOG)
    assert conn.execute("SELECT COUNT(*), MAX(supply) FROM market_samples WHERE sector='beamed_energy'").fetchone()[:] == (1, 243.0)
    assert conn.execute("SELECT COUNT(*) FROM leaderboard_samples").fetchone()[0] == 2
    assert conn.execute("SELECT collision_risk_pct FROM shell_risk_samples WHERE node_id='geo_ring'").fetchone()[0] == 3.115


def test_listings_are_stored_only_when_their_content_changes(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    a = {"tick": 1, "listings": [{"id": "lst-1", "unit_price": 400.0}]}
    assert observer.store(conn, snapshots={"listings": a})["listings"] == 1
    assert observer.store(conn, snapshots={"listings": {**a, "tick": 2}})["listings"] == 0      # same board, later tick
    assert observer.store(conn, snapshots={"listings": {"tick": 3, "listings": []}})["listings"] == 1
    assert conn.execute("SELECT COUNT(*) FROM public_snapshots").fetchone()[0] == 2


def test_supply_trend_reproduces_the_measured_beamed_energy_jump(tmp_path):
    """The four hand samples posted on #54: 81 -> 117 -> 243 MWh at ticks 3358, 3656, 3884."""
    conn = open_db(str(tmp_path / "g.db"))
    for tick, supply in ((3358, 81.0), (3656, 117.0), (3884, 243.0)):
        observer.store(conn, macro(tick, supply))
    recent = observer.supply_trend(conn, "beamed_energy", window_ticks=300)
    assert (recent["from_tick"], recent["to_tick"]) == (3656, 3884)
    assert recent["supply_per_tick"] == round((243.0 - 117.0) / 228, 4) == 0.5526
    whole = observer.supply_trend(conn, "beamed_energy", window_ticks=1000)
    assert whole["from_tick"] == 3358 and whole["supply_per_tick"] == round(162.0 / 526, 4)
    assert round(whole["price_to"]) == 219


def test_supply_trend_needs_two_samples(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    assert observer.supply_trend(conn, "beamed_energy") is None
    observer.store(conn, macro(10, 5.0))
    assert observer.supply_trend(conn, "beamed_energy") is None


class FakeClient:
    """Answers like httpx.AsyncClient.get; one endpoint fails."""
    def __init__(self, pages): self.pages, self.asked = pages, []

    async def get(self, url):
        self.asked.append(url)
        path = url.split("//", 1)[1].split("/", 1)[1]
        if ("/" + path) not in self.pages:
            raise RuntimeError("503")
        body = self.pages["/" + path]

        class R:
            def raise_for_status(self): pass
            def json(self): return body
        return R()


def test_sample_once_sends_no_token_and_survives_a_failed_endpoint(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    client = FakeClient({"/v1/market/macro": macro(50, 20.0), "/v1/leaderboard": BOARD, "/v1/p2p/listings": {"tick": 50, "listings": []}})
    before = observer.STATE["errors"]
    counts = asyncio.run(observer.sample_once(client, "http://x", conn))
    assert counts == {"market": 2, "leaderboard": 2, "listings": 1}          # catalog and rfps failed: skipped
    assert observer.STATE["errors"] == before + 2 and observer.STATE["last_tick"] == 50
    assert sorted(u.split("/v1/")[1] for u in client.asked) == ["catalog", "leaderboard", "market/macro", "p2p/listings", "rfps"]


def test_run_returns_at_once_when_switched_off(monkeypatch):
    monkeypatch.setenv("OBSERVER_EVERY_S", "0")
    asyncio.run(asyncio.wait_for(observer.run(), timeout=2))
