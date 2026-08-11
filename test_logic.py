"""Unit tests for the deterministic valuation/margin logic (no network).

Run:  .venv/bin/python -m pytest -q
These lock in the guards that keep false positives out of the alert channels.
"""

from datetime import datetime, timedelta, timezone
import sqlite3
from types import SimpleNamespace

import pytest

import config
from margin import net_margin
from repair_costs import (
    DEFAULT_REPAIR,
    PEDAL_REPAIR_CAP,
    apply_diagnostic_reserve,
    assess_repair,
    detect_faults,
    estimate_repair,
)
from reverb_client import _extract_price
from valuation import (
    _active_asking_estimate,
    _category_family,
    _not_actual_item,
    _reconcile,
    estimate_resale,
)


# --- margin ----------------------------------------------------------------

def test_net_margin_basic():
    abs_, pct = net_margin(
        est_resale=100.0, asking=30.0, repair=25.0, shipping=15.0,
        resale_channel="reverb",
    )
    # fees = 100*(0.05+0.0319)+0.49 = 8.68 ; net = 100-30-25-15-8.68 = 21.32
    assert abs_ == 21.32
    assert round(pct, 1) == 71.1


def test_net_margin_zero_asking():
    abs_, pct = net_margin(100.0, 0.0, 0.0)
    assert pct == 0.0


def test_net_margin_includes_purchase_tax():
    abs_, _ = net_margin(
        100.0, 30.0, 10.0, shipping=10.0, purchase_tax=4.0,
        resale_channel="reverb",
    )
    # fees 8.68; net = 100 - 30 - 10 - 10 - 4 - 8.68
    assert abs_ == 37.32


def test_ebay_exit_uses_conservative_current_fee_base():
    from margin import selling_fees

    assert selling_fees(100.0, "ebay") == 15.156
    assert selling_fees(100.0, "ebay") > selling_fees(100.0, "reverb")


def test_ebay_calculated_shipping_uses_conservative_fallback():
    from ebay_browse import _normalize_item

    listing = _normalize_item(
        {
            "itemId": "v1|123456789012|0",
            "title": "Audient iD22",
            "price": {"value": "150.00"},
            "conditionId": "3000",
            "shippingOptions": [{"shippingCostType": "CALCULATED"}],
            "itemLocation": {"country": "US"},
        },
        "pro-audio",
    )
    assert listing is not None
    assert listing["inbound_shipping"] == config.SHIPPING_BY_TYPE["pro-audio"]
    assert listing["price"] == 180.0


# --- repair ----------------------------------------------------------------

def test_repair_unknown_fault_baseline():
    # Non-functioning with no named fault -> "unknown fault" baseline.
    est = assess_repair("effects-and-pedals", "non-functioning", {"title": "Boss DS-1"})
    assert est.cost == 30.0
    assert est.faults == []
    assert est.summary == "unknown fault"


def test_repair_detects_specific_faults():
    listing = {"title": "Boss DS-1", "description": "<p>No power and scratchy pot.</p>"}
    est = assess_repair("effects-and-pedals", "non-functioning", listing)
    names = {f.name for f in est.faults}
    assert {"no_power", "scratchy_pot"} <= names
    # 18 (no_power) + 12 (scratchy_pot)
    assert est.cost == 30.0
    assert est.difficulty == "easy"


def test_repair_detects_does_not_power_on_wording():
    est = assess_repair(
        "pro-audio",
        "non-functioning",
        {"description": "The interface does not power on with a known-good adapter."},
    )
    assert [fault.name for fault in est.faults] == ["no_power"]


def test_model_diagnostic_reserve_only_applies_to_unknown_cause():
    dead = assess_repair(
        "effects-and-pedals",
        "non-functioning",
        {"description": "The unit is dead and will not power on."},
    )
    reserved = apply_diagnostic_reserve(dead, "non-functioning", 180.0)
    assert reserved.cost == 180.0
    assert "model diagnostic reserve" in reserved.summary

    concrete = assess_repair(
        "effects-and-pedals",
        "non-functioning",
        {"description": "The USB port is physically broken."},
    )
    assert apply_diagnostic_reserve(
        concrete, "non-functioning", 180.0
    ).cost == concrete.cost


def test_studio_fault_classes_have_conservative_costs():
    est = assess_repair(
        "pro-audio",
        "poor",
        {
            "description": (
                "One channel is dead, the touchscreen is unresponsive, "
                "and the woofer is blown."
            )
        },
    )
    names = {fault.name for fault in est.faults}
    assert {"channel_fault", "touchscreen", "speaker"} <= names
    assert est.cost == 250.0
    assert est.difficulty == "hard"


def test_replacement_keyboard_key_is_not_a_complete_item():
    assert _not_actual_item({
        "title": "Arturia Replacement SHARP/BLACK Key for KeyStep Pro",
        "description": "Factory replacement part.",
    })


def test_high_value_parts_are_not_treated_as_complete_units():
    false_positive_titles = (
        "Roland Juno-106 Voice Chips (untested) ACCESSORY USED",
        "Roland Juno-106 Data Tape (Livewire Audio)",
        "Allen & Heath SQ 5, 6 or 7 Motorized fader PART# 004-949",
        "Yamaha DX7 Voice ROM 4 Cartridge",
        "Kiwi-106 Complete Upgrade Kit for Roland Juno-106",
        "Roland Juno 106 Modulation Board and Bender",
        "Roland Juno-106 ORIGINAL Data Cassette",
        "MPC Stuff Thick Fat Pads - Clear - Fits MPC One",
        "Akai MPC 1000 Fat Pads Roland 808 Style",
        "Teenage Engineering OP-1 Encoder Knob Underlay Mount Plate",
        "Yamaha NS-10M (Pair) Cabinets/Crossovers",
    )
    for title in false_positive_titles:
        assert _not_actual_item({"title": title}), title

    assert not _not_actual_item({
        "title": "Roland Juno-106 Synthesizer",
        "description": "Voice chip 3 is intermittent; otherwise complete.",
    })
    assert _not_actual_item({
        "title": "Rosen Sound Roland Juno 106 - Walnut",
        "description": "Premium real wood replacement end cheek panels.",
    })


def test_exact_target_rejects_sibling_edition_and_accepts_roman_mk_alias():
    from scan_deals import _matches_exact_target

    assert not _matches_exact_target(
        {"title": "Arturia BeatStep USB MIDI Controller"},
        "Arturia BeatStep Pro",
    )
    assert _matches_exact_target(
        {"title": "Akai APC40 MKIII Controller"},
        "Akai APC40 MK3",
    )
    assert not _matches_exact_target(
        {"title": "Korg Wavestation SR Rack Synthesizer"},
        "Korg Wavestate",
    )
    assert _matches_exact_target(
        {"title": "Roland SP-404 MKII Sampler"},
        "Roland SP-404MKII",
    )
    assert not _matches_exact_target(
        {
            "title": "Arturia KeyLab 49 MIDI Controller",
            "model": "KeyLab Essential 49",
        },
        "Arturia KeyLab 49 MkII",
    )
    assert not _matches_exact_target(
        {"title": "Boss BD-2W Waza Craft Blues Driver"},
        "Boss BD-2",
    )
    assert _matches_exact_target(
        {"title": "Boss BD-2 Blues Driver"},
        "Boss BD-2",
    )


def test_exact_target_query_overrides_bad_marketplace_model_metadata():
    from valuation import _listing_make_model

    assert _listing_make_model({
        "title": "Arturia BeatStep Pro Controller",
        "make": "Arturia",
        "model": "BeatStep",
        "_expected_query": "Arturia BeatStep Pro",
    }) == ("", "Arturia BeatStep Pro")


def test_repair_worst_difficulty_and_cap():
    listing = {"title": "Roland Space Echo",
               "description": "won't boot, blown output, tape transport seized, water damage"}
    est = assess_repair("effects-and-pedals", "non-functioning", listing)
    assert est.difficulty == "uneconomic"     # water_damage present
    assert est.repairable is False
    assert est.cost <= PEDAL_REPAIR_CAP        # capped


def test_repair_untested_buffer_and_html_strip():
    listing = {"title": "MXR pedal UNTESTED", "description": "<b>sold as-is</b>"}
    est = assess_repair("effects-and-pedals", "poor", listing)
    assert est.untested is True
    assert "untested" in est.summary


def test_explicitly_working_poor_item_uses_cosmetic_reserve():
    listing = {
        "title": "Yamaha DX21",
        "description": "Cosmetically rough, but it does work and play.",
    }
    est = assess_repair("keyboards-and-synths", "poor", listing)
    assert est.cost == 10.0
    assert est.faults == []
    assert est.summary == "working; cosmetic reserve"


def test_working_claim_does_not_hide_named_fault():
    listing = {
        "title": "Pioneer controller",
        "description": "Everything is fully functional except the broken output jack.",
    }
    est = assess_repair("dj-and-lighting", "poor", listing)
    assert any(f.name == "jack" for f in est.faults)
    assert est.cost == 12.0


def test_battery_corrosion_has_realistic_board_repair_reserve():
    est = assess_repair(
        "keyboards-and-synths",
        "fair",
        {"description": "Batteries leaked and the extent of corrosion is unknown."},
    )
    assert est.cost == 80.0
    assert est.difficulty == "hard"


def test_physical_pcb_damage_is_uneconomic():
    est = assess_repair(
        "pro-audio",
        "non-functioning",
        {"description": "Several components were ripped off the PCB."},
    )
    assert any(f.name == "pcb_damage" for f in est.faults)
    assert est.repairable is False
    assert est.difficulty == "uneconomic"


def test_display_not_falsely_flagged_and_hard_drive():
    from repair_costs import detect_faults
    # "loads to screens" = working screen, must NOT be a display fault
    mv = detect_faults("it boots up but there is no hard drive. it will load to screens")
    names = {f.name for f in mv}
    assert "display" not in names
    assert "hard_drive" in names
    # a real display fault still fires
    assert any(f.name == "display" for f in detect_faults("the screen is cracked, no backlight"))


def test_dead_word_boundary():
    # "dead" must fire on a real fault but not on "undead" (boundary check).
    assert any(f.name == "no_power" for f in detect_faults("the unit is dead"))
    assert detect_faults("the undead tone machine, fully working") == []


def test_estimate_repair_float_compat():
    assert estimate_repair("mystery-type", "good", {"title": "x"}) == DEFAULT_REPAIR


def test_controller_faults_have_specific_repair_costs():
    est = assess_repair(
        "keyboards-and-synths",
        "poor",
        {
            "title": "Launchpad Pro MK3",
            "description": "One unresponsive pad and a loose USB port.",
        },
    )
    assert {fault.name for fault in est.faults} == {"pad_contacts", "usb_port"}
    assert est.cost == 40.0
    assert est.difficulty == "moderate"


# --- LLM classification -> cost mapping (no network) ------------------------

def test_build_estimate_maps_llm_faults_to_cost_table():
    from repair_costs import FaultItem, build_estimate
    faults = [FaultItem("no_power", "No power", "easy"),
              FaultItem("scratchy_pot", "Scratchy pot", "easy")]
    est = build_estimate("effects-and-pedals", "non-functioning", faults, untested=False, source="llm")
    assert est.cost == 30.0          # 18 + 12, from YOUR table not the LLM
    assert est.source == "llm"


def test_build_estimate_novel_fault_uses_difficulty_default():
    from repair_costs import FaultItem, build_estimate
    # An "other" fault the table doesn't know -> priced by difficulty bucket.
    est = build_estimate("effects-and-pedals", "poor",
                         [FaultItem("other", "weird relay buzz", "moderate")],
                         untested=False, source="llm")
    assert est.cost == 30.0          # moderate default
    assert est.difficulty == "moderate"


def test_assess_repair_llm_falls_back_without_classifier():
    from llm_faults import assess_repair_llm
    listing = {"title": "Boss DS-1", "description": "no power"}
    est = assess_repair_llm("effects-and-pedals", "non-functioning", listing, classifier=None)
    assert est.source == "keyword"
    assert any(f.name == "no_power" for f in est.faults)


def test_fault_cache_roundtrip():
    import store
    conn = store.connect(":memory:")
    store.init_db(conn)
    assert store.get_fault_cache(conn, "abc") is None
    payload = {"faults": [{"type": "no_power", "label": "dead", "difficulty": "easy"}],
               "untested": True, "repairable": True, "summary": "dead"}
    store.put_fault_cache(conn, "abc", payload)
    assert store.get_fault_cache(conn, "abc") == payload


def test_inbound_shipping():
    import main as M
    # eBay: shipping already in the asking price -> 0 inbound
    assert M._inbound_shipping({}, "amps", "ebay") == 0.0
    # Reverb with an actual region rate -> use it
    listing = {"shipping": {"user_region_rate": {"rate": {"amount": "62.50"}}}}
    assert M._inbound_shipping(listing, "amps", "reverb") == 62.5
    # Reverb free shipping -> 0
    assert M._inbound_shipping({"shipping": {"free_expedited_shipping": True}}, "amps", "reverb") == 0.0
    # Reverb no rate -> category estimate
    import config
    assert M._inbound_shipping({}, "amps", "reverb") == config.SHIPPING_BY_TYPE["amps"]
    assert M._inbound_shipping(
        {}, "keyboards-and-synths", "reverb", fallback_shipping=18.0
    ) == 18.0


def test_reverb_local_pickup_only_detection():
    import main as M

    local_only = {
        "description": "This large console is available for local pickup only.",
        "shipping": {
            "local": True,
            "rates": [],
            "initial_offer_rate": {
                "rate": {"original": {"amount": "0.00"}}
            },
        },
    }
    assert M._is_local_pickup_only(local_only) is True
    assert M._is_local_pickup_only({
        "shipping": {
            "local": True,
            "rates": [{"region_code": "US_CON"}],
        }
    }) is False
    assert M._is_local_pickup_only({"shipping": {"local": False}}) is False
    assert M._is_local_pickup_only({"local_pickup_only": True}) is True


def test_ebay_browse_id_extraction():
    from ebay_browse import _ebay_item_id
    assert _ebay_item_id("v1|285930659431|0") == 285930659431
    assert _ebay_item_id("v1|123|456") == 123       # variation id ignored
    assert _ebay_item_id("garbage") is None


def test_ebay_browse_normalize():
    from ebay_browse import _normalize_item
    item = {
        "itemId": "v1|285930659431|0",
        "title": "Boss DD-3 FOR PARTS",
        "price": {"value": "29.99", "currency": "USD"},
        "conditionId": "7000",
        "itemWebUrl": "https://ebay.com/itm/285930659431",
        "shippingOptions": [{"shippingCost": {"value": "8.50"}}],
        "shortDescription": "no power",
        "categories": [{"categoryId": "41415", "categoryName": "Distortion & Overdrive"}],
    }
    n = _normalize_item(item, "effects-and-pedals")
    assert n["id"] == 285930659431
    assert n["price"] == 38.49                       # item + inbound shipping
    assert n["condition"] == "non-functioning"       # 7000 -> non-functioning
    assert n["source"] == "ebay"
    assert n["categories"][0]["full_name"] == "Effects and Pedals"  # for category gate
    assert n["ebay_categories"][0]["id"] == "41415"
    assert n["item_price"] == 29.99
    assert n["inbound_shipping"] == 8.5
    assert "no power" in n["description"]


def test_ebay_browse_search_restricts_to_music_category():
    from ebay_browse import EbayBrowseClient

    client = EbayBrowseClient(token="test")
    captured = []

    def fake_get(path, params):
        captured.append(params)
        return {"itemSummaries": []}

    client._get_with_auth = fake_get
    try:
        assert client.search(
            "mixer", "pro-audio", limit=5, category_id="4785"
        ) == []
    finally:
        client.close()
    assert len(captured) == 2
    assert all(params["category_ids"] == "4785" for params in captured)
    assert "conditionIds:{7000}" in captured[0]["filter"]
    assert "conditionIds:{3000}" in captured[1]["filter"]
    assert [params["limit"] for params in captured] == [3, 2]
    assert all(params["offset"] == 0 for params in captured)


def test_ebay_deep_search_uses_price_sort_and_offsets():
    from ebay_browse import EbayBrowseClient

    client = EbayBrowseClient(token="test")
    captured = []

    def fake_get(path, params):
        captured.append(params)
        return {
            "itemSummaries": [
                {
                    "itemId": f"v1|{len(captured)}{index}|0",
                    "title": "ADAM A7X",
                    "price": {"value": "100", "currency": "USD"},
                    "conditionId": "7000",
                    "itemWebUrl": "https://example.com/item",
                }
                for index in range(params["limit"])
            ]
        }

    client._get_with_auth = fake_get
    try:
        client.search(
            "ADAM A7X",
            "pro-audio",
            limit=4,
            category_id="47091",
            sort_orders=("newlyListed", "price"),
            pages_per_sort=2,
        )
    finally:
        client.close()

    assert len(captured) == 8
    assert {params["sort"] for params in captured} == {"newlyListed", "price"}
    assert {params["offset"] for params in captured} == {0, 2}


def test_ebay_search_honors_per_target_price_cap():
    from ebay_browse import EbayBrowseClient

    client = EbayBrowseClient(token="test")
    captured = []
    client._get_with_auth = lambda path, params: (
        captured.append(params) or {"itemSummaries": []}
    )
    try:
        client.search(
            "Universal Audio Apollo x6",
            "pro-audio",
            category_id="123445",
            price_max=800,
        )
    finally:
        client.close()

    assert captured
    assert all("price:[..800]" in params["filter"] for params in captured)


def test_exact_target_gate_rejects_search_siblings():
    from scan_deals import _matches_exact_target

    assert _matches_exact_target(
        {"title": "ADAM Audio A7X Active Studio Monitor"}, "ADAM A7X"
    )
    assert not _matches_exact_target(
        {"title": "ADAM Audio T5V Active Studio Monitor"}, "ADAM A7X"
    )
    assert _matches_exact_target(
        {"title": "Universal Audio Apollo Twin X QUAD"}, "Apollo Twin"
    )


def test_ebay_item_details_extracts_structured_identity():
    from ebay_browse import EbayBrowseClient

    client = EbayBrowseClient(token="test")
    client._get_with_auth = lambda path, params: {
        "brand": "Roland",
        "mpn": "PMA5",
        "localizedAspects": [
            {"name": "Brand", "value": "Roland"},
            {"name": "Model", "value": "Roland PMA-5"},
        ],
        "description": "<p>Does not power on.</p>",
        "itemLocation": {"country": "US"},
        "categoryId": "38071",
        "categoryPath": "Musical Instruments & Gear|Pro Audio Equipment|Synthesizers",
        "seller": {"feedbackScore": 5, "feedbackPercentage": "0.0"},
        "returnTerms": {"returnsAccepted": False},
        "estimatedAvailabilities": [{
            "deliveryOptions": ["SELLER_ARRANGED_LOCAL_PICKUP"]
        }],
    }
    try:
        details = client.get_item_details("v1|123|0")
        assert details["make"] == "Roland"
        assert details["model"] == "PMA-5"
        assert details["description"] == "Does not power on."
        assert details["seller_country"] == "US"
        assert details["local_pickup_only"] is True
        assert details["seller_feedback_score"] == 5
        assert details["seller_feedback_percentage"] == "0.0"
        assert details["returns_accepted"] is False
        # Cached: replacing the transport must not alter the result.
        client._get_with_auth = lambda path, params: None
        assert client.get_item_details("v1|123|0") == details
    finally:
        client.close()


def test_ebay_active_prices_are_category_scoped_and_cached_separately():
    from ebay_browse import EbayBrowseClient

    client = EbayBrowseClient(token="test")
    categories = []

    def fake_get(path, params):
        categories.append(params["category_ids"])
        return {
            "itemSummaries": [{
                "title": "Acoustic Model 114 amplifier",
                "price": {"value": "200"},
                "itemLocation": {"country": "US"},
            }]
        }

    client._get_with_auth = fake_get
    try:
        assert client.active_price_stats("Acoustic", "114", "38072")["n"] == 1
        assert client.active_price_stats("Acoustic", "114", "38072")["n"] == 1
        assert client.active_price_stats("Acoustic", "114", "3858")["n"] == 1
    finally:
        client.close()
    assert categories == ["38072", "3858"]


def test_ebay_active_prices_exclude_pairs_and_other_generations():
    from ebay_browse import EbayBrowseClient

    client = EbayBrowseClient(token="test")
    client._get_with_auth = lambda path, params: {
        "itemSummaries": [
            {
                "title": "Yamaha HS50M Studio Monitor",
                "price": {"value": "120"},
                "itemLocation": {"country": "US"},
            },
            {
                "title": "Yamaha HS50M Studio Monitors Pair",
                "price": {"value": "300"},
                "itemLocation": {"country": "US"},
            },
            {
                "title": "Traktor Kontrol S4 MK3",
                "price": {"value": "500"},
                "itemLocation": {"country": "US"},
            },
        ]
    }
    try:
        hs = client.active_price_stats("Yamaha", "HS50M", "47091")
        s4 = client.active_price_stats(
            "Native Instruments", "Traktor Kontrol S4", "182111"
        )
    finally:
        client.close()
    assert {key: hs[key] for key in ("median", "p25", "low", "n")} == {
        "median": 120.0, "p25": 120.0, "low": 120.0, "n": 1,
    }
    assert hs["complete"] is True
    assert s4 is None


def test_ebay_active_prices_exclude_waza_sibling_model():
    from ebay_browse import EbayBrowseClient

    client = EbayBrowseClient(token="test")
    client._get_with_auth = lambda path, params: {
        "itemSummaries": [
            {
                "itemId": "v1|standard|0",
                "title": "Boss BD-2 Blues Driver Pedal",
                "price": {"value": "70"},
                "itemLocation": {"country": "US"},
            },
            {
                "itemId": "v1|waza|0",
                "title": "Boss BD-2W Waza Craft Blues Driver Pedal",
                "price": {"value": "145"},
                "itemLocation": {"country": "US"},
            },
        ]
    }
    try:
        stats = client.active_price_stats("Boss", "BD-2", "41415")
    finally:
        client.close()

    assert stats["n"] == 1
    assert stats["median"] == 70.0
    assert [row["id"] for row in stats["inventory"]] == ["v1|standard|0"]


def test_ebay_active_prices_exclude_stale_inventory():
    from ebay_browse import EbayBrowseClient

    now = datetime.now(timezone.utc)
    client = EbayBrowseClient(token="test")
    client._get_with_auth = lambda path, params: {
        "itemSummaries": [
            {
                "itemId": "v1|220|0",
                "title": "Audient iD22 Audio Interface",
                "price": {"value": "220"},
                "itemLocation": {"country": "US"},
                "itemCreationDate": (now - timedelta(days=10)).isoformat(),
            },
            {
                "itemId": "v1|500|0",
                "title": "Audient iD22 Audio Interface",
                "price": {"value": "500"},
                "itemLocation": {"country": "US"},
                "itemCreationDate": (
                    now - timedelta(days=config.ACTIVE_ASK_MAX_AGE_DAYS + 1)
                ).isoformat(),
            },
        ]
    }
    try:
        stats = client.active_price_stats("Audient", "iD22", "123445")
    finally:
        client.close()

    assert stats["n"] == 1
    assert stats["median"] == 220.0
    assert len(stats["inventory"]) == 2
    assert 9.9 <= stats["median_age_days"] <= 10.1


def test_ebay_active_inventory_paginates_to_complete_snapshot():
    from ebay_browse import EbayBrowseClient

    now = datetime.now(timezone.utc).isoformat()
    offsets = []
    client = EbayBrowseClient(token="test")

    def fake_get(path, params):
        offsets.append(params["offset"])
        count = 30 if params["offset"] == 0 else 1
        return {"itemSummaries": [{
            "itemId": f"v1|{params['offset'] + index}|0",
            "title": "Audient iD22 Audio Interface",
            "price": {"value": "220"},
            "itemLocation": {"country": "US"},
            "itemCreationDate": now,
        } for index in range(count)]}

    client._get_with_auth = fake_get
    try:
        stats = client.active_price_stats("Audient", "iD22", "123445")
    finally:
        client.close()

    assert offsets == [0, 30]
    assert stats["complete"] is True
    assert len(stats["inventory"]) == 31


def test_ebay_mints_application_token_from_client_credentials():
    import httpx
    import config
    from ebay_browse import EbayBrowseClient

    seen = {}

    def handler(request):
        seen["authorization"] = request.headers["authorization"]
        seen["body"] = request.content.decode()
        return httpx.Response(200, json={"access_token": "fresh-token"})

    original = (
        config.EBAY_CLIENT_ID,
        config.EBAY_CLIENT_SECRET,
        config.EBAY_REFRESH_TOKEN,
    )
    config.EBAY_CLIENT_ID = "app-id"
    config.EBAY_CLIENT_SECRET = "cert-id"
    config.EBAY_REFRESH_TOKEN = ""
    client = EbayBrowseClient(token="")
    client._client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        assert client._refresh_token() is True
        assert client._token == "fresh-token"
    finally:
        client.close()
        (
            config.EBAY_CLIENT_ID,
            config.EBAY_CLIENT_SECRET,
            config.EBAY_REFRESH_TOKEN,
        ) = original
    assert seen["authorization"].startswith("Basic ")
    assert "grant_type=client_credentials" in seen["body"]


def test_ebay_circuit_breaker_trips_and_skips():
    import config
    from ebay_client import EbayClient
    e = EbayClient.__new__(EbayClient)   # avoid opening a real client
    e._consecutive_failures = 0
    e._tripped = False
    for _ in range(config.EBAY_CIRCUIT_BREAKER_THRESHOLD):
        e._record_failure()
    assert e._tripped is True
    # Once tripped, get_sold_stats short-circuits without a network call.
    assert e.get_sold_stats("anything") is None


def test_assess_repair_llm_uses_classifier_and_your_costs():
    from llm_faults import Classification, assess_repair_llm
    from repair_costs import FaultItem
    import config

    class FakeClassifier:
        def classify(self, listing, store_conn=None):
            return Classification(
                faults=[FaultItem("digital_dsp", "won't boot", "hard")],
                untested=True, repairable=True, summary="won't boot",
            )

    # LLM_FAULTS_ENABLED gates the path; force it on for the test.
    orig = config.LLM_FAULTS_ENABLED
    config.LLM_FAULTS_ENABLED = True
    try:
        est = assess_repair_llm("effects-and-pedals", "non-functioning",
                                {"title": "x", "description": "y"}, FakeClassifier())
    finally:
        config.LLM_FAULTS_ENABLED = orig
    assert est.source == "llm"
    assert est.untested is True
    assert est.cost == 90.0          # conservative DSP reserve, capped for pedals
    assert est.difficulty == "hard"


def test_assess_repair_llm_skips_healthy_working_listing():
    from llm_faults import assess_repair_llm
    import config

    class FailingClassifier:
        def classify(self, listing, store_conn=None):
            raise AssertionError("healthy working inventory should not call Gemini")

    orig = config.LLM_FAULTS_ENABLED
    config.LLM_FAULTS_ENABLED = True
    try:
        est = assess_repair_llm(
            "pro-audio",
            "excellent",
            {"title": "MOTU M4", "description": "Excellent cosmetic condition."},
            FailingClassifier(),
        )
    finally:
        config.LLM_FAULTS_ENABLED = orig
    assert est.cost == 0.0
    assert est.faults == []


def test_llm_cannot_erase_catastrophic_keyword_fault():
    from llm_faults import Classification, assess_repair_llm
    import config

    class OptimisticClassifier:
        def classify(self, listing, store_conn=None):
            return Classification(
                faults=[],
                untested=False,
                repairable=True,
                summary="No fault.",
            )

    orig = config.LLM_FAULTS_ENABLED
    config.LLM_FAULTS_ENABLED = True
    try:
        est = assess_repair_llm(
            "pro-audio",
            "non-functioning",
            {"description": "Multiple components were ripped off the PCB."},
            OptimisticClassifier(),
        )
    finally:
        config.LLM_FAULTS_ENABLED = orig
    assert est.repairable is False
    assert any(f.name == "pcb_damage" for f in est.faults)


def test_broken_symptom_keeps_category_unknown_cause_reserve():
    from repair_costs import FaultItem, build_estimate

    estimate = build_estimate(
        "amps",
        "non-functioning",
        [FaultItem("no_power", "Does not power on", "easy")],
        untested=True,
    )
    assert estimate.cost == 90.0


def test_generic_parts_only_llm_fault_is_discarded():
    from llm_faults import _to_classification

    result = _to_classification({
        "faults": [{
            "type": "other",
            "label": "Unit sold as-is for parts",
            "difficulty": "easy",
        }],
        "untested": True,
        "repairable": True,
        "summary": "No specific fault identified.",
    })
    assert result.faults == []


def test_gemini_key_is_sent_in_header_not_url():
    import json
    import httpx
    from llm_faults import GeminiFaultClassifier

    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-goog-api-key")
        body = {
            "candidates": [{"content": {"parts": [{"text": json.dumps({
                "faults": [], "untested": False,
                "repairable": True, "summary": "working",
            })}]}}]
        }
        return httpx.Response(200, json=body)

    classifier = GeminiFaultClassifier(api_key="secret-test-key")
    classifier._client.close()
    classifier._client = httpx.Client(transport=httpx.MockTransport(handler))
    classifier._client.headers["x-goog-api-key"] = "secret-test-key"
    try:
        assert classifier._call("A sufficiently detailed listing description") is not None
    finally:
        classifier.close()
    assert seen["key"] == "secret-test-key"
    assert "secret-test-key" not in seen["url"]


# --- price parsing ---------------------------------------------------------

def test_extract_price_prefers_price_final():
    rec = {"price_ask": {"amount": "50.00"}, "price_final": {"amount": "45.00"}}
    assert _extract_price(rec) == 45.0


def test_extract_price_amount_cents():
    assert _extract_price({"price": {"amount_cents": 4400}}) == 44.0


def test_extract_price_string():
    assert _extract_price({"price": "$1,234.50"}) == 1234.5


# --- category family -------------------------------------------------------

def test_year_extraction():
    from valuation import _year
    assert _year("1982") == 1982
    assert _year("1980s") == 1980
    assert _year("1994 - Present") == 1994
    assert _year("Various") is None
    assert _year(None) is None


def test_condition_matches_set():
    from reverb_client import _condition_matches
    band = {"good", "very good", "excellent"}
    assert _condition_matches({"condition": "Very Good"}, band) is True
    assert _condition_matches({"condition": {"display_name": "Excellent"}}, band) is True
    assert _condition_matches({"condition": {"slug": "mint"}}, band) is False  # mint excluded
    assert _condition_matches({"condition": {"slug": "non-functioning"}}, band) is False


def test_model_tokens():
    from valuation import _model_tokens
    assert _model_tokens("ADAM Audio A7X") == {"a7x"}
    assert _model_tokens("Mackie 1642-VLZ Pro") == {"1642"}
    assert _model_tokens("Behringer UFX1204 Mixer") == {"ufx1204"}
    assert _model_tokens("Way Huge Overdrive Pedal") == set()   # no model number


def test_listing_make_model_falls_back_from_brand_only_to_title():
    from valuation import _listing_make_model

    assert _listing_make_model({
        "make": "Eventide",
        "model": "",
        "title": "Eventide UltraTap Delay / Reverb Multi-Tap",
    }) == ("Eventide", "UltraTap Delay / Reverb Multi-Tap")
    assert _listing_make_model({
        "make": "Eventide",
        "model": "",
        "title": "Eventide",
    }) == ("", "")


def test_pair_detection_is_explicit():
    from valuation import _is_pair_text
    assert _is_pair_text("ADAM A7X monitors (Pair)") is True
    assert _is_pair_text("Adam A7X coppia EXDEMO") is True
    assert _is_pair_text("ADAM A7X single monitor") is False


def test_structured_model_conflict():
    from valuation import _model_identity_conflict
    assert _model_identity_conflict(
        "Yamaha", "HS80M", "Yamaha HS50M Active Studio Monitor"
    ) is True
    assert _model_identity_conflict(
        "Denon", "MCX8000", "Denon MCX8000 DJ Controller"
    ) is False


def test_explicit_generation_variant_conflict():
    from valuation import _entry_variant_conflict
    assert _entry_variant_conflict(
        "Native Instruments Traktor Kontrol S4",
        "Native Instruments Traktor Kontrol S4 MK3",
    ) is True
    assert _entry_variant_conflict(
        "Native Instruments Traktor Kontrol S4 MK3",
        "Native Instruments Traktor Kontrol S4 MK3",
    ) is False


def test_portastudio_colored_knob_is_not_a_complete_item():
    from valuation import _not_actual_item

    assert _not_actual_item({
        "title": "TASCAM Portastudio 424 MKII knob blue",
        "description": "Used replacement knob.",
    })


def test_reverb_active_market_domestic_filter():
    from reverb_client import _is_us_market_listing
    assert _is_us_market_listing({
        "shipping": {"initial_offer_rate": {
            "region_code": "US_CON",
            "rate": {"original": {"currency": "USD"}},
        }}
    }) is True
    assert _is_us_market_listing({
        "shipping": {"initial_offer_rate": {
            "region_code": "IT",
            "rate": {"original": {"currency": "EUR"}},
        }}
    }) is False


def test_reverb_active_market_excludes_stale_inventory():
    from reverb_client import ReverbClient

    now = datetime.now(timezone.utc)
    client = ReverbClient(token="test")
    client._get = lambda path, params=None: {
        "listings": [
            {
                "id": 220,
                "title": "Audient iD22 Desktop USB Audio Interface",
                "state": {"slug": "live"},
                "condition": {"slug": "good"},
                "price": {"amount": "220"},
                "published_at": (now - timedelta(days=10)).isoformat(),
                "shipping": {"initial_offer_rate": {
                    "region_code": "US_CON",
                    "rate": {"original": {"currency": "USD"}},
                }},
            },
            {
                "id": 240,
                "title": "Audient iD22 Desktop USB Audio Interface",
                "state": {"slug": "live"},
                "condition": {"slug": "excellent"},
                "price": {"amount": "240"},
                "published_at": (now - timedelta(days=20)).isoformat(),
                "shipping": {"initial_offer_rate": {
                    "region_code": "US_CON",
                    "rate": {"original": {"currency": "USD"}},
                }},
            },
            {
                "id": 500,
                "title": "Audient iD22 Desktop USB Audio Interface",
                "state": {"slug": "live"},
                "condition": {"slug": "excellent"},
                "price": {"amount": "500"},
                "published_at": (
                    now - timedelta(days=config.ACTIVE_ASK_MAX_AGE_DAYS + 1)
                ).isoformat(),
                "shipping": {"initial_offer_rate": {
                    "region_code": "US_CON",
                    "rate": {"original": {"currency": "USD"}},
                }},
            },
        ]
    }
    entry = {
        "title": "Audient iD22 Desktop USB Audio Interface",
        "_links": {"listings": {
            "href": "https://api.reverb.com/api/listings/all?cp_ids%5B%5D=123"
        }},
    }
    try:
        stats = client.get_active_product_stats(
            entry, conditions=config.RESALE_COMP_CONDITIONS
        )
    finally:
        client.close()

    assert stats["n"] == 2
    assert stats["median"] == 230.0
    assert stats["high"] == 240.0
    assert len(stats["inventory"]) == 3
    assert 14.9 <= stats["median_age_days"] <= 15.1


def test_reverb_active_inventory_paginates_to_complete_snapshot():
    from reverb_client import ReverbClient

    pages = []
    client = ReverbClient(token="test")

    def fake_get(path, params=None):
        pages.append(params["page"])
        count = 50 if params["page"] == 1 else 1
        return {"listings": [{
            "id": params["page"] * 1000 + index,
            "title": "Audient iD22 Desktop USB Audio Interface",
            "state": {"slug": "live"},
            "condition": {"slug": "good"},
            "price": {"amount": "220"},
            "published_at": datetime.now(timezone.utc).isoformat(),
            "shipping": {"initial_offer_rate": {
                "region_code": "US_CON",
                "rate": {"original": {"currency": "USD"}},
            }},
        } for index in range(count)]}

    client._get = fake_get
    entry = {
        "title": "Audient iD22 Desktop USB Audio Interface",
        "_links": {"listings": {
            "href": "https://api.reverb.com/api/listings/all?cp_ids%5B%5D=123"
        }},
    }
    try:
        stats = client.get_active_product_stats(
            entry, conditions=config.RESALE_COMP_CONDITIONS
        )
    finally:
        client.close()

    assert pages == [1, 2]
    assert stats["complete"] is True
    assert len(stats["inventory"]) == 51


def test_stale_active_asks_receive_extra_liquidation_discount():
    fresh = _active_asking_estimate(
        {"median": 295.0, "p25": 295.0, "n": 5, "median_age_days": 5},
        config.REVERB_ACTIVE_FALLBACK_DISCOUNT,
    )
    stale = _active_asking_estimate(
        {"median": 295.0, "p25": 295.0, "n": 5, "median_age_days": 66},
        config.REVERB_ACTIVE_FALLBACK_DISCOUNT,
    )
    assert fresh == 236.0
    assert stale < 225.0
    assert stale < fresh


def test_sparse_reverb_asks_do_not_create_resale_estimate():
    class FakeReverb:
        price_guide_available = False

        @staticmethod
        def search_price_guide_entries(query):
            return [{
                "id": 123,
                "title": "Audient iD22 Desktop USB Audio Interface",
                "make": "Audient",
                "model": "iD22 Desktop USB Audio Interface",
                "product_type": "pro-audio",
                "_links": {"listings": {
                    "href": "https://api.reverb.com/api/listings/all?cp_ids%5B%5D=123"
                }},
            }]

        @staticmethod
        def get_active_product_stats(entry, conditions=None):
            return {
                "median": 372.5,
                "p25": 295.0,
                "low": 295.0,
                "high": 450.0,
                "n": 2,
                "median_age_days": 66.0,
            }

    result = estimate_resale(FakeReverb(), {
        "title": "Audient iD22 Desktop USB Audio Interface",
        "make": "Audient",
        "model": "iD22 Desktop USB Audio Interface",
        "product_type": "pro-audio",
    })

    assert result.est_resale is None
    assert result.reverb_market_n == 2
    assert "sample too small" in result.notes


def test_ebay_fallback_accepts_validated_target_without_structured_make():
    class FakeReverb:
        price_guide_available = False

        @staticmethod
        def search_price_guide_entries(query):
            return []

    class FakeBrowse:
        @staticmethod
        def active_price_stats(make, model, category_id=None):
            assert make == ""
            assert model == "Roland Juno-Gi"
            return {"median": 400.0, "p25": 350.0, "n": 6}

    result = estimate_resale(
        FakeReverb(),
        {"title": "JUNO-Gi Mobile Synthesizer", "_expected_query": "Roland Juno-Gi"},
        browse_client=FakeBrowse(),
    )
    assert result.est_resale is not None
    assert result.confidence == "fuzzy"
    assert result.match_score == 80.0
    assert "active eBay asking fallback" in result.notes


def test_sparse_ebay_fallback_retains_evidence_for_advisor_corroboration():
    from valuation import apply_advisor_ceiling

    class FakeReverb:
        price_guide_available = False

        @staticmethod
        def search_price_guide_entries(query):
            return []

    class FakeBrowse:
        @staticmethod
        def active_price_stats(make, model, category_id=None):
            return {
                "median": 350.0,
                "p25": 350.0,
                "n": 3,
                "dispersion_ratio": 0.2,
                "median_age_days": 6,
                "inventory": [],
                "complete": True,
            }

    result = estimate_resale(
        FakeReverb(),
        {"title": "ADAM A7X", "_expected_query": "ADAM A7X"},
        browse_client=FakeBrowse(),
    )

    assert result.est_resale is None
    assert result.ebay_n == 3
    assert result.ebay_active_estimate == 280.0
    assert result.market_inventory["ebay"]["n"] == 3
    assert "retained for corroboration" in result.notes
    corroborated = apply_advisor_ceiling(
        result,
        {"sell_fast": 275.0, "condition": "Good"},
    )
    assert corroborated.est_resale == 275.0
    assert corroborated.comp_n == 0


def test_availability_or_comp_count_does_not_create_liquidity_credit():
    from scan_deals import _rank

    no_inventory = _rank(100, 60, 0, "easy", "exact")
    lots_available = _rank(100, 60, 100, "easy", "exact")
    measured_turnover = _rank(
        100, 60, 0, "easy", "exact", liquidity_score=0.75
    )
    assert lots_available == no_inventory
    assert measured_turnover > lots_available + 10


def test_specialist_advantage_uses_fault_skill_and_category_independently():
    from opportunity import specialist_advantage

    settings = {
        "default_fault_skill": 0.4,
        "fault_skills": {"power_rail": {"score": 0.9}},
        "category_advantage": {
            "pro-audio": 0.9,
            "pedals/processors": 0.3,
            "other": 0.4,
        },
    }
    repair = SimpleNamespace(faults=[SimpleNamespace(name="power_rail")])
    interface = specialist_advantage(repair, "pro-audio", settings)
    pedal = specialist_advantage(repair, "effects-and-pedals", settings)

    assert interface.fault_skill == 0.9
    assert interface.category == "pro-audio"
    assert interface.score == 0.9
    assert pedal.score == 0.72


def test_specialist_advantage_uses_weakest_required_fault_skill():
    from opportunity import specialist_advantage

    settings = {
        "default_fault_skill": 0.4,
        "fault_skills": {
            "encoder": {"score": 0.95},
            "bga_main_ic": {"score": 0.1},
        },
        "category_advantage": {"pro-audio": 0.9, "other": 0.4},
    }
    repair = SimpleNamespace(faults=[
        SimpleNamespace(name="encoder"),
        SimpleNamespace(name="bga_main_ic"),
    ])
    result = specialist_advantage(repair, "pro-audio", settings)

    assert result.fault_skill == 0.1
    assert result.score == 0.34


def test_specialist_alias_can_refine_a_symptom_only_firmware_fault():
    from opportunity import specialist_advantage

    settings = {
        "default_fault_skill": 0.4,
        "fault_skills": {
            "digital_dsp": {"score": 0.2},
            "firmware": {
                "score": 0.9,
                "aliases": ["firmware update failed"],
            },
        },
        "category_advantage": {"pro-audio": 0.9, "other": 0.4},
    }
    repair = SimpleNamespace(faults=[SimpleNamespace(name="digital_dsp")])
    result = specialist_advantage(
        repair,
        "pro-audio",
        settings,
        listing={"description": "The firmware update failed and it no longer boots."},
    )

    assert result.fault_skill == 0.9
    assert result.matched_faults == ("firmware",)


def test_seller_uncertainty_is_small_and_source_weighted():
    from opportunity import seller_opportunity

    settings = {
        "fault_skills": {},
        "category_advantage": {},
        "seller_signals": {
            "matches_for_full_score": 2,
            "source_multipliers": {"ebay": 1.0, "reverb": 0.6, "default": 0.8},
            "phrases": ["found in storage", "unable to test"],
        },
    }
    listing = {"description": "Found in storage and unable to test."}
    ebay = seller_opportunity(listing, "ebay", settings)
    reverb = seller_opportunity(listing, "reverb", settings)

    assert ebay.score == 1.0
    assert reverb.score == 0.6
    assert ebay.matches == ("found in storage", "unable to test")


def test_fee_drag_flags_flat_fee_share_and_local_has_none():
    from opportunity import fee_drag

    ebay = fee_drag(10.0, "ebay")
    local = fee_drag(10.0, "local")

    assert ebay.flat_fee == config.EBAY_FINAL_VALUE_FEE_FLAT
    assert ebay.profit_ratio == 0.04
    assert ebay.flagged is True
    assert ebay.rank_penalty > 0
    assert local.flat_fee == 0.0
    assert local.flagged is False


def test_rank_prefers_specialist_fit_without_changing_economics():
    from scan_deals import _rank

    low_fit = _rank(
        100, 60, evidence_score=70, repairability_score=0.8,
        specialist_score=0.2,
    )
    high_fit = _rank(
        100, 60, evidence_score=70, repairability_score=0.8,
        specialist_score=0.9,
    )
    assert high_fit > low_fit + 10


def test_target_priority_runs_exact_complex_gear_before_broad_pedals():
    from opportunity import target_scan_priority

    exact_synth = target_scan_priority(
        config.BROAD_TARGET_COUNT + 1,
        {"product_type": "keyboards-and-synths"},
    )
    broad_pedal = target_scan_priority(
        1, {"product_type": "effects-and-pedals"}
    )
    assert exact_synth < broad_pedal


def test_category_stats_reports_win_rate_and_source_split():
    from scan_deals import CategoryStats

    stats = CategoryStats(
        evaluated=5,
        filtered=2,
        fully_priced=3,
        actionable=1,
        near_misses=1,
        evidence_total=180.0,
        repairability_total=2.1,
    )
    stats.sources.update({"reverb": 3, "ebay": 2})
    row = stats.as_dict()

    assert row["win_rate_pct"] == 33.3
    assert row["average_evidence"] == 60.0
    assert row["average_repairability_pct"] == 70.0
    assert row["reverb_evaluated"] == 3
    assert row["ebay_evaluated"] == 2
    assert row["sources"] == {"ebay": 2, "reverb": 3}


def test_store_persists_opportunity_diagnostics():
    import store

    conn = store.connect(":memory:")
    store.init_db(conn)
    store.mark_seen(conn, {
        "listing_id": 9001,
        "source": "ebay",
        "category": "pro-audio",
        "specialist_advantage": 0.91,
        "fault_skill_score": 0.92,
        "category_advantage": 0.9,
        "seller_opportunity_score": 0.5,
        "seller_signal_matches": ["unable to test"],
        "flat_fee": 0.4,
        "fee_drag_pct": 1.3,
        "fee_drag_flagged": False,
    })
    row = conn.execute(
        "SELECT * FROM seen_listings WHERE source='ebay' AND listing_id=9001"
    ).fetchone()
    assert row["category"] == "pro-audio"
    assert row["specialist_advantage"] == 0.91
    assert row["seller_signal_matches"] == '["unable to test"]'
    conn.close()


def test_liquidity_needs_longitudinal_exits_not_supply_count():
    import store
    from liquidity import assess_liquidity

    conn = store.connect(":memory:")
    store.init_db(conn)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    try:
        store.record_market_snapshot(
            conn, "product-1", "reverb",
            [{"id": str(i), "price": 100 + i} for i in range(100)],
            complete=True, observed_at=start.isoformat(),
        )
        first = assess_liquidity(conn, "product-1")
        assert first.score is None
        assert first.availability_n == 100

        store.record_market_snapshot(
            conn, "product-1", "reverb",
            [{"id": str(i), "price": 100 + i} for i in range(100)],
            complete=True, observed_at=(start + timedelta(days=4)).isoformat(),
        )
        store.record_market_snapshot(
            conn, "product-1", "reverb",
            [{"id": str(i), "price": 100 + i} for i in range(20, 100)],
            complete=True, observed_at=(start + timedelta(days=8)).isoformat(),
        )
        result = assess_liquidity(conn, "product-1")
    finally:
        conn.close()

    assert result.availability_n == 80
    assert result.observed_exits == 20
    assert result.score is not None
    assert result.source == "reverb:observed_exits_not_confirmed_sales"


def test_price_advisor_supplies_liquidity_without_becoming_a_sold_comp():
    import store
    from liquidity import assess_liquidity

    conn = store.connect(":memory:")
    store.init_db(conn)
    try:
        store.record_market_advisor(conn, "Audient iD22", "sweetwater", {
            "url": "https://www.sweetwater.com/used/guide/id22",
            "condition": "Good",
            "sell_fast": 259,
            "recommended": 279,
            "max_value": 309,
            "days_low": 5,
            "days_high": 10,
        })
        result = assess_liquidity(conn, "Audient iD22")
    finally:
        conn.close()

    assert result.score is not None and 0.7 < result.score < 0.9
    assert result.source == "sweetwater:price_advisor_sales_model"
    assert "sample count undisclosed" in result.label


def test_sweetwater_advisor_parser_and_downward_only_ceiling():
    from market_advisors import parse_sweetwater_advisor
    from valuation import Valuation, apply_advisor_ceiling

    body = """
    <price-advisor
      :conditions="[{&quot;id&quot;:3,&quot;name&quot;:&quot;Mint&quot;},{&quot;id&quot;:1,&quot;name&quot;:&quot;Good&quot;}]"
      :price-by-condition="{&quot;3&quot;:{&quot;min&quot;:324,&quot;mid&quot;:349,&quot;max&quot;:384},&quot;1&quot;:{&quot;min&quot;:259,&quot;mid&quot;:279,&quot;max&quot;:309}}">
    """
    advisor = parse_sweetwater_advisor(body, "https://www.sweetwater.com/used/guide/id22")
    assert advisor.condition == "Good"
    assert advisor.sell_fast == 259

    high = apply_advisor_ceiling(
        Valuation(est_resale=325, comp_n=0, confidence="fuzzy", match_score=90),
        {**advisor.as_record(), "source": "sweetwater"},
    )
    low = apply_advisor_ceiling(
        Valuation(est_resale=225, comp_n=0, confidence="fuzzy", match_score=90),
        {**advisor.as_record(), "source": "sweetwater"},
    )
    assert high.est_resale == 259
    assert low.est_resale == 225


def test_power_rail_is_ranked_above_custom_main_chip():
    power = assess_repair(
        "pro-audio", "non-functioning",
        {"description": "Diagnosed shorted power rail and failed voltage regulator."},
    )
    main_chip = assess_repair(
        "pro-audio", "non-functioning",
        {"description": "The main processor failed; confirmed BGA failure."},
    )
    assert power.repairability_score >= 0.7
    assert power.repairable is True
    assert "power rail" in power.repair_path
    assert main_chip.repairability_score < 0.1
    assert main_chip.repairable is False


def test_general_web_parser_normalizes_jsonld_product():
    from web_sources import WebSource, _normalize, _parse_html

    html = """
    <script type="application/ld+json">
    {"@context":"https://schema.org","@type":"Product","name":"Boss BD-2 broken",
     "description":"Does not power on", "url":"/item/123",
     "offers":{"@type":"Offer","price":"45.00","priceCurrency":"USD"}}
    </script>
    """
    records = _parse_html(html, "https://market.example/search", {})
    source = WebSource(
        name="test", search_url="https://market.example?q={query}",
        allowed_domains=("market.example",),
    )
    listing = _normalize(records[0], source, "effects-and-pedals")
    assert listing["price"] == 45.0
    assert listing["condition"] == "non-functioning"
    assert listing["web_url"] == "https://market.example/item/123"


def test_general_web_source_loads_detail_hydration_config(tmp_path):
    from web_sources import load_sources

    path = tmp_path / "sources.json"
    path.write_text(
        '{"sources":[{"name":"local","search_url":"https://example.com/search?q={query}",'
        '"allowed_domains":["example.com"],"detail_limit":3,'
        '"detail_selectors":{"description":"#body","condition":".condition"}}]}'
    )
    source = load_sources(path)[0]
    assert source.detail_limit == 3
    assert source.detail_selectors["description"] == "#body"


def test_general_web_parser_falls_back_when_jsonld_item_has_no_url():
    from web_sources import _parse_html

    html = """
    <script type="application/ld+json">
    {"@type":"Product","name":"Search-only item","offers":{"price":"300"}}
    </script>
    <li class="result"><a href="/item/real"><span class="title">Real unit</span>
      <span class="price">$300</span></a></li>
    """
    records = _parse_html(
        html,
        "https://market.example/search",
        {"container": ".result", "title": ".title", "url": "a", "price": ".price"},
    )
    assert records[0]["url"] == "https://market.example/item/real"


def test_general_web_normalizes_like_new_condition():
    from web_sources import WebSource, _normalize

    source = WebSource(
        name="local", search_url="https://example.com?q={query}",
        allowed_domains=("example.com",),
    )
    listing = _normalize(
        {"title": "Working synth", "url": "https://example.com/item/1",
         "price": 200, "condition": "like new", "description": "fully working"},
        source,
        "keyboards-and-synths",
    )
    assert listing["condition"] == "excellent"


def test_comparison_page_normalization_and_canonical_id():
    from reverb_client import _canonical_product_ids, _normalize_comparison_page
    page = {
        "id": 6798,
        "price_guide_id": 20750,
        "title": "ADAM Audio A7X Active Monitor (Single)",
        "brand": {"name": "ADAM Audio"},
        "root_category_slug": "pro-audio",
        "_links": {
            "listings": {
                "href": "https://api.reverb.com/api/listings/all?cp_ids%5B%5D=19405"
            }
        },
    }
    entry = _normalize_comparison_page(page)
    assert entry["id"] == 20750
    assert entry["csp_id"] == 6798
    assert entry["make"] == "ADAM Audio"
    assert entry["model"] == "A7X Active Monitor (Single)"
    assert _canonical_product_ids(entry) == ["19405"]


def test_not_actual_item_flags_docs_and_boards():
    for title in ["ACCESS Virus C Series User Manual",
                  "Ampeg Portaflex PF-500 Main Board",
                  "Roland Jupiter-8 Service Manual",
                  "Vintage Moog Poster"]:
        assert _not_actual_item({"title": title}) is True
    assert _not_actual_item({
        "title": "Pioneer CDJ-2000",
        "description": "This main board was pulled from another player.",
    }) is True
    assert _not_actual_item({
        "title": "Akai MPC1000 Music Production Center",
        "description": "Great condition original MPC 1000 screen. I upgraded the LCD.",
    }) is True


def test_category_family():
    obj = {"categories": [{"full_name": "Effects and Pedals / Distortion"}]}
    assert _category_family(obj) == "effects and pedals"


def test_category_family_missing():
    assert _category_family({}) == ""


# --- not-actual-item -------------------------------------------------------

def test_not_actual_item_flags_junk():
    for title in ["Ibanez MT10 *Empty Enclosure*", "BOX for Strymon Brig",
                  "Binson Gehäuse -", "Boss DS-1 PCB only"]:
        assert _not_actual_item({"title": title}) is True


def test_not_actual_item_passes_real_unit():
    assert _not_actual_item({"title": "Boss DS-1 MIJ 1982 - Orange"}) is False


def test_working_condition_has_no_unknown_repair_reserve():
    est = assess_repair(
        "pro-audio",
        "very-good",
        {"title": "Audient iD22 USB Audio Interface"},
    )
    assert est.cost == 0.0
    assert est.difficulty == "easy"
    assert "working-condition" in est.summary


def test_not_actual_item_flags_parts_accessories():
    for title in [
        "Roland XP-80 Expansion Board Cover Plate",
        "Proco RFS-2 dual foot switch for R2DU",
        "Korg Poly-61 CPU Board",
        "Power supply for Roland JV-30",
        "Teenage Engineering OP-1 White Piano Key Replacement",
        "Korg MicroKORG Replacement Battery Cover Part Only",
        "Fender Hot Rod Deluxe Amp Cover",
        "Mchoi Case for MPC One",
        "tascam portastudio 424 mkii slider orange",
        "Akai MPC One/One+ Pads and Sensor",
        "Teenage Engineering OP-1 Key Cap for Keyboard with Scissor Clip",
        "Replacement 1/4 Inch Input Jacks for Focusrite Clarett 8Pre X",
        "Felt Ring for Yamaha NS-10M Studio JA0518A Tweeter",
        "Pro X for Rane One Special Edition Flight Case",
        "Akai MPC One Headphone Board",
    ]:
        assert _not_actual_item({"title": title}) is True


def test_exact_target_rejects_maschine_mikro_sibling():
    from scan_deals import _matches_exact_target

    assert not _matches_exact_target(
        {"title": "Native Instruments Maschine Mk3 mini With power Cord"},
        "Native Instruments Maschine MK3",
    )


def test_not_actual_item_flags_disguised_components():
    assert _not_actual_item({
        "title": "Oberheim Matrix 6R Rackmount Synthesizer",
        "description": "<p>Front Panel. Known tested good.</p>",
    }) is True
    assert _not_actual_item({
        "title": "Akai MPC2000 MIDI Production Center Case",
    }) is True
    assert _not_actual_item({
        "title": "Genuine Original Handle for Crumar Synth Part",
    }) is True
    # A complete amplifier head is still the product, not an accessory.
    assert _not_actual_item({
        "title": "Boss Katana Artist MkII Head Only - For Parts",
        "description": "Won't turn on",
    }) is False


@pytest.mark.parametrize(
    "title",
    [
        "Alesis HR-16 v1.09 Firmware and Sound Chips",
        "Alesis HR-16 & MMT-8 Instruction Manual",
        "Alesis HR-16 parts - Novation Drumstation ROM chipset",
        "Alesis HR-16 EPROM Upgrade - Linn Drum Sounds",
        "Boss DR-550 Service Notes [Three Wave Music]",
        "Apogee Duet 2 Box & Accessories",
        "KRK Rokit Powered 8 Studio Monitor Speaker tweeter Only Replacement",
        "KRK Rokit 8 Replacement Front Metal Trim Plate",
        "Mod Service (No Pedal): Line 6 DL4 Footswitch Upgrade",
        "1 Roland Alpha Juno 2 Push Button Tact Switch",
        "Roland Alpha Juno 1 PARTS Button Caps Lot of 2",
        "Roland Alpha Juno 1+2 Switch Control Panel A + B",
        "Roland Alpha Juno-1 Wiring Harness",
    ],
)
def test_not_actual_item_rejects_model_specific_accessories(title):
    assert _not_actual_item({"title": title, "description": ""}) is True


def test_country_filter():
    from main import _is_allowed_country, _seller_country
    assert _seller_country({"seller_country": "us"}) == "US"
    assert _seller_country({"location": {"country_code": "ES"}}) == "ES"
    assert _is_allowed_country({"seller_country": "US"}) is True
    assert _is_allowed_country({"seller_country": "ES"}) is False


# --- reconcile -------------------------------------------------------------

def test_reconcile_reverb_only_plausible():
    est, conf, agree, _ = _reconcile(100.0, None, 50.0, 120.0, "exact")
    assert est == 100.0 and conf == "exact" and agree is None


def test_reconcile_reverb_only_suspect_above_band():
    # 500 >> 100 * ESTIMATED_VALUE_MAX_RATIO -> suspect, but value kept (not clamped)
    est, conf, _, notes = _reconcile(500.0, None, 40.0, 100.0, "exact")
    assert conf == "suspect"
    assert est == 500.0
    assert "verify match" in notes


def test_reconcile_sources_agree_blend():
    est, conf, agree, _ = _reconcile(100.0, 110.0, 50.0, 120.0, "exact")
    assert agree is True
    assert conf == "exact"
    # blended with EBAY_BLEND_WEIGHT
    expected = 100.0 * (1 - config.EBAY_BLEND_WEIGHT) + 110.0 * config.EBAY_BLEND_WEIGHT
    assert est == round(expected, 2)


def test_reconcile_sources_disagree_conservative():
    est, conf, agree, _ = _reconcile(300.0, 100.0, 50.0, 400.0, "exact")
    assert agree is False
    assert est == 100.0           # conservative min
    assert conf == "suspect"      # downgraded from exact


def test_reconcile_ebay_only():
    est, conf, _, _ = _reconcile(None, 80.0, None, None, "exact")
    assert est == 80.0 and conf == "fuzzy"


def test_reconcile_estimated_value_only():
    est, conf, _, _ = _reconcile(None, None, 40.0, 60.0, "exact")
    assert est == 50.0 and conf == "fuzzy"


def test_reconcile_nothing():
    est, conf, _, _ = _reconcile(None, None, None, None, "fuzzy")
    assert est is None


# --- decision architecture regressions ------------------------------------

def _active_market_valuation(**overrides):
    values = {
        "comp_n": 0,
        "confidence": "exact",
        "match_score": 96.0,
        "reverb_market_n": 12,
        "ebay_n": 10,
        "reverb_active_estimate": 500.0,
        "ebay_active_estimate": 510.0,
        "active_source_agreement": 0.02,
        "advisor_agreement": None,
        "market_inventory": {
            "reverb_active": {
                "n": 12,
                "dispersion_ratio": 0.10,
                "median_age_days": 4.0,
            },
            "ebay_active": {
                "n": 10,
                "dispersion_ratio": 0.12,
                "median_age_days": 5.0,
            },
        },
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_strong_tier_is_reachable_without_sold_transaction_comps():
    from decision import STRONG_CANDIDATE, classify_deal, score_evidence
    from liquidity import LiquidityEvidence

    val = _active_market_valuation()
    liquidity = LiquidityEvidence(
        score=None,
        label="liquidity unknown",
        source="unknown",
        availability_n=22,
    )
    evidence = score_evidence(val, None, liquidity)
    repair = SimpleNamespace(
        repairable=True,
        repairability_score=0.80,
        cost_capped=False,
    )

    decision = classify_deal(
        val=val,
        evidence=evidence,
        profit=125.0,
        roi_pct=60.0,
        repair=repair,
    )

    assert val.comp_n == 0
    assert evidence.total >= config.STRONG_EVIDENCE_SCORE
    assert decision.tier == STRONG_CANDIDATE


def test_unknown_liquidity_scores_neutral_not_zero():
    from decision import score_evidence
    from liquidity import LiquidityEvidence

    evidence = score_evidence(
        _active_market_valuation(),
        None,
        LiquidityEvidence(None, "unknown", "unknown", availability_n=500),
    )

    assert evidence.liquidity == 7.5
    assert evidence.liquidity_unknown is True


def test_seen_identity_is_source_scoped_and_price_drop_reopens():
    import store

    conn = store.connect(":memory:")
    store.init_db(conn)
    store.mark_seen(conn, {"listing_id": 42, "source": "reverb", "asking_price": 200})

    assert store.is_seen(conn, 42, "reverb", 200) is True
    assert store.is_seen(conn, 42, "ebay", 200) is False

    store.mark_seen(conn, {"listing_id": 42, "source": "ebay", "asking_price": 150})
    assert store.is_seen(conn, 42, "ebay", 150) is True
    assert store.is_seen(conn, 42, "ebay", 149.50) is True
    assert store.is_seen(conn, 42, "ebay", 148.00) is False


def test_legacy_seen_table_migrates_to_composite_identity():
    import store

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE seen_listings (listing_id INTEGER PRIMARY KEY, "
        "source TEXT, asking_price REAL, title TEXT)"
    )
    conn.execute(
        "INSERT INTO seen_listings VALUES (7, 'ebay', 99.0, 'Legacy listing')"
    )

    store.init_db(conn)

    primary = [
        row["name"]
        for row in sorted(
            (row for row in conn.execute("PRAGMA table_info(seen_listings)") if row["pk"]),
            key=lambda row: row["pk"],
        )
    ]
    assert primary == ["source", "listing_id"]
    assert store.is_seen(conn, 7, "ebay", 99.0) is True
    assert store.is_seen(conn, 7, "reverb", 99.0) is False


def test_fault_cache_key_changes_with_model_or_prompt_version():
    from llm_faults import _cache_key

    original = _cache_key("no power", "gemini-a", "prompt-v1")
    assert _cache_key("no power", "gemini-b", "prompt-v1") != original
    assert _cache_key("no power", "gemini-a", "prompt-v2") != original


def test_expired_web_listing_is_rejected_during_revalidation():
    import httpx
    from web_sources import GeneralWebClient, WebSource

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        return httpx.Response(200, text="<html>This listing is no longer available</html>")

    client = GeneralWebClient()
    client._client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(handler))
    source = WebSource(
        name="test",
        search_url="https://example.com/search?q={query}",
        allowed_domains=("example.com",),
        min_interval_sec=0,
    )
    try:
        assert client.is_listing_active("https://example.com/item/1", source) is False
    finally:
        client.close()


def test_capped_diagnostic_reserve_is_explicit_and_blocks_strong_tier():
    from decision import NEEDS_VERIFICATION, classify_deal, score_evidence
    from liquidity import LiquidityEvidence

    repair = apply_diagnostic_reserve(
        assess_repair(
            "pro-audio",
            "non-functioning",
            {"description": "Unit is dead and will not power on."},
        ),
        "non-functioning",
        400.0,
    )
    val = _active_market_valuation()
    evidence = score_evidence(
        val,
        None,
        LiquidityEvidence(None, "unknown", "unknown", availability_n=0),
    )
    decision = classify_deal(
        val=val,
        evidence=evidence,
        profit=125.0,
        roi_pct=60.0,
        repair=repair,
    )

    assert repair.cost == 250.0
    assert repair.uncapped_cost == 400.0
    assert repair.cost_capped is True
    assert decision.tier == NEEDS_VERIFICATION
    assert any("capped" in reason for reason in decision.reasons)


def test_shared_economics_accounts_for_ebay_tax_and_both_shipping_legs():
    from decision import calculate_economics

    result = calculate_economics(
        listing={"price": 200.0, "inbound_shipping": 30.0},
        source="ebay",
        product_type="pro-audio",
        asking=230.0,
        resale=500.0,
        repair=50.0,
        outbound_shipping=40.0,
    )

    assert result.purchase_tax == round(230.0 * config.PURCHASE_TAX_PCT, 2)
    assert result.transaction_cost == 40.0
    assert result.exit_channel == config.DEFAULT_RESALE_CHANNEL


def test_shared_inbound_shipping_preserves_explicit_zero_rate():
    from decision import inbound_shipping

    listing = {
        "shipping": {"user_region_rate": {"rate": {"amount": 0.0}}}
    }
    assert inbound_shipping(listing, "pro-audio", "manual:facebook") == 0.0


def test_manual_intake_normalizes_without_fetching_marketplace(tmp_path):
    from manual_source import load_manual_listings

    path = tmp_path / "manual.json"
    path.write_text(
        '{"listings":[{"marketplace":"facebook","target":"ADAM A7X",'
        '"title":"ADAM A7X no woofer output","description":"Tweeter works",'
        '"condition":"non-functioning","price":150,"shipping":20,'
        '"url":"https://facebook.com/marketplace/item/123"}]}'
    )
    targets = [{"query": "ADAM A7X", "product_type": "pro-audio"}]

    listing = load_manual_listings(path, targets)[0]

    assert listing["source"] == "manual:facebook"
    assert listing["price"] == 150.0
    assert listing["shipping"]["user_region_rate"]["rate"]["amount"] == 20.0
    assert listing["_expected_query"] == "ADAM A7X"
    assert listing["listing_active"] is True


def test_manual_intake_rejects_unknown_targets(tmp_path):
    from manual_source import load_manual_listings

    path = tmp_path / "manual.json"
    path.write_text(
        '[{"marketplace":"facebook","target":"Made Up Synth",'
        '"title":"Made Up Synth","condition":"poor","price":10,'
        '"url":"https://example.com/item/1"}]'
    )
    with pytest.raises(ValueError, match="unknown configured target"):
        load_manual_listings(path, [])


def test_likely_candidate_reports_closest_strong_gate_by_normalized_gap():
    from decision import LIKELY_PROFITABLE, classify_deal

    val = _active_market_valuation()
    evidence = SimpleNamespace(total=68.0, liquidity_unknown=False)
    repair = SimpleNamespace(
        repairable=True,
        repairability_score=0.80,
        cost_capped=False,
    )
    decision = classify_deal(
        val=val,
        evidence=evidence,
        profit=48.0,
        roi_pct=35.0,
        repair=repair,
    )

    assert decision.tier == LIKELY_PROFITABLE
    assert decision.target_tier == "strong_candidate"
    assert {gate.name for gate in decision.failed_gates} == {
        "evidence", "roi", "profit"
    }
    assert decision.closest_failed_gate.name == "profit"
    assert decision.closest_failed_gate.actual == 48.0
    assert decision.closest_failed_gate.threshold == 50.0


def test_needs_verification_reports_closest_likely_gate():
    from decision import NEEDS_VERIFICATION, classify_deal

    val = _active_market_valuation()
    evidence = SimpleNamespace(total=70.0, liquidity_unknown=False)
    repair = SimpleNamespace(
        repairable=True,
        repairability_score=0.42,
        cost_capped=False,
    )
    decision = classify_deal(
        val=val,
        evidence=evidence,
        profit=60.0,
        roi_pct=45.0,
        repair=repair,
    )

    assert decision.tier == NEEDS_VERIFICATION
    assert decision.target_tier == "likely_profitable"
    assert [gate.name for gate in decision.failed_gates] == ["repairability"]
    assert decision.closest_failed_gate.name == "repairability"


def test_negative_margin_is_a_hard_eligibility_diagnostic():
    from decision import REJECTED, classify_deal

    decision = classify_deal(
        val=_active_market_valuation(),
        evidence=SimpleNamespace(total=80.0, liquidity_unknown=False),
        profit=-5.0,
        roi_pct=-2.0,
        repair=SimpleNamespace(
            repairable=True,
            repairability_score=0.80,
            cost_capped=False,
        ),
    )

    assert decision.tier == REJECTED
    assert decision.target_tier == "eligibility"
    assert decision.closest_failed_gate.name == "positive_margin"


def test_gate_audit_records_failure_and_closest_histograms():
    from collections import Counter
    from decision import classify_deal
    from scan_deals import _record_gate_audit

    decision = classify_deal(
        val=_active_market_valuation(),
        evidence=SimpleNamespace(total=68.0, liquidity_unknown=False),
        profit=48.0,
        roi_pct=35.0,
        repair=SimpleNamespace(
            repairable=True,
            repairability_score=0.80,
            cost_capped=False,
        ),
    )
    audit = Counter()
    _record_gate_audit(audit, decision)

    assert audit["gate_failed::strong_candidate::evidence"] == 1
    assert audit["gate_failed::strong_candidate::roi"] == 1
    assert audit["closest_gate::strong_candidate::profit"] == 1


def test_store_persists_gate_diagnostics_as_json():
    import json
    import store

    conn = store.connect(":memory:")
    store.init_db(conn)
    store.mark_seen(conn, {
        "listing_id": 99,
        "source": "ebay",
        "decision_tier": "likely_profitable",
        "decision_target": "strong_candidate",
        "failed_gates": [{"name": "profit", "actual": 48, "threshold": 50}],
        "closest_failed_gate": "profit",
        "closest_failed_detail": {
            "name": "profit", "actual": 48, "threshold": 50
        },
    })
    row = conn.execute(
        "SELECT * FROM seen_listings WHERE source='ebay' AND listing_id=99"
    ).fetchone()

    assert row["decision_target"] == "strong_candidate"
    assert json.loads(row["failed_gates"])[0]["name"] == "profit"
    assert json.loads(row["closest_failed_detail"])["threshold"] == 50


def test_entity_gate_separates_complete_for_parts_unit_from_component():
    from entity_classifier import (
        COMPLETE_UNIT,
        REPLACEMENT_COMPONENT,
        deterministic_entity_assessment,
    )

    unit = deterministic_entity_assessment(
        {"title": "ADAM A7X Powered Monitor For Parts / Not Working"},
        "ADAM A7X",
    )
    part = deterministic_entity_assessment(
        {"title": "ADAM A7X Replacement Woofer Driver For Parts"},
        "ADAM A7X",
    )

    assert unit.entity_type == COMPLETE_UNIT
    assert unit.complete_probability >= 0.90
    assert unit.valuation_allowed is True
    assert part.entity_type == REPLACEMENT_COMPONENT
    assert part.valuation_allowed is False


def test_pair_target_requires_explicit_pair_quantity():
    from entity_classifier import deterministic_entity_assessment

    result = deterministic_entity_assessment(
        {"title": "Yamaha NS-10M Studio Monitor"},
        "Yamaha NS-10M Pair",
    )

    assert result.complete_probability < 0.90
    assert result.requires_verification is True
    assert result.expected_quantity == 2
    assert result.quantity_compatible is False
    assert result.valuation_allowed is False


def test_gemini_cannot_apply_pair_value_to_confirmed_single_unit():
    from types import SimpleNamespace

    from entity_classifier import assess_entity

    class Classifier:
        def classify(self, listing, store_conn=None):
            return SimpleNamespace(
                entity_type="complete_unit",
                complete_probability=1.0,
                entity_reasons=("Listing explicitly contains one monitor",),
            )

    result = assess_entity(
        {"title": "Vintage Yamaha NS-10M Single Studio Monitor"},
        "Yamaha NS-10M",
        classifier=Classifier(),
    )

    assert result.expected_quantity == 2
    assert result.observed_quantity == 1
    assert result.quantity_compatible is False
    assert result.valuation_allowed is False


def test_gemini_can_confirm_ambiguous_pair_quantity():
    from types import SimpleNamespace

    from entity_classifier import COMPLETE_PAIR, assess_entity

    class Classifier:
        def classify(self, listing, store_conn=None):
            return SimpleNamespace(
                entity_type="complete_pair",
                complete_probability=1.0,
                entity_reasons=("Description confirms two monitors",),
            )

    result = assess_entity(
        {"title": "Yamaha NS-10M", "description": "Includes two monitors."},
        "Yamaha NS-10M",
        classifier=Classifier(),
    )

    assert result.entity_type == COMPLETE_PAIR
    assert result.observed_quantity == 2
    assert result.quantity_compatible is True
    assert result.valuation_allowed is True


def test_factory_usb_cable_cannot_inherit_target_product_value():
    from entity_classifier import ACCESSORY, deterministic_entity_assessment

    result = deterministic_entity_assessment(
        {
            "title": (
                "Teenage Engineering OP-1 Factory USB Cable - "
                "Original OEM Charge and Data"
            )
        },
        "Teenage Engineering OP-1",
    )

    assert result.entity_type == ACCESSORY
    assert result.valuation_allowed is False


@pytest.mark.parametrize("title", [
    "512MB RAM Memory DIMM for Roland MV-8000 Sampler",
    "Korg MS2000 Headphone Jack - Replacement Parts",
    "Moog Mother-32/DFAM Three-Tier Rack Kit",
    "Roland D-50 VFD Display Module Original Screen",
    "Original Yamaha NS10M Speaker Grilles",
    "Matched Pair of NS-10M Studio Crossovers",
    "Yamaha NS10M JA-1801 Woofer Speaker",
    "Zoom MSH-6 Microphone Capsule for H6",
    "Teenage Engineering OP-1 OLED Display - Rev 2 - OEM Pull",
    "Teenage Engineering OP-1 DSP Board - Tested Working",
])
def test_historical_component_titles_never_inherit_complete_value(title):
    from entity_classifier import deterministic_entity_assessment

    result = deterministic_entity_assessment({"title": title}, "Yamaha NS-10M")

    assert result.valuation_allowed is False


@pytest.mark.parametrize(("title", "target"), [
    (
        "KORG 3-Yellow/White D,F,A Group Keys for Krome 61/73 M50 PA900",
        "Korg M50",
    ),
    ("Roland D-50 Memory Card Board", "Roland D-50"),
    (
        "Genuine Pioneer DJ Filter Color Rotary Knob DAA1386 DDJ-1000",
        "Pioneer DDJ-1000",
    ),
    (
        "Filter Color Rotary Knob DAA1386 For Pioneer DJ Controller DDJ-1000",
        "Pioneer DDJ-1000",
    ),
    ("Fender Hot Rod Deluxe III Guitar Amplifier Black Cover", "Fender Hot Rod Deluxe"),
    (
        "Fender Schumacher Output Transformer for Blues Junior 15 Watt Tube Amp",
        "Fender Blues Junior",
    ),
    ("Fender Blues Junior 3 Amplifier Manual And Tag", "Fender Blues Junior"),
])
def test_live_scan_parts_and_accessories_never_inherit_complete_value(title, target):
    from entity_classifier import deterministic_entity_assessment

    result = deterministic_entity_assessment({"title": title}, target)

    assert result.valuation_allowed is False


def test_structured_model_cannot_hide_an_empty_amp_enclosure():
    from entity_classifier import REPLACEMENT_COMPONENT, deterministic_entity_assessment

    result = deterministic_entity_assessment(
        {
            "title": "Fender Hot Rod Deluxe",
            "model": "Hot Rod Deluxe Enclosure",
            "description": (
                "Includes rear cover and handle. No chassis, reverb tank, "
                "or speaker included."
            ),
        },
        "Fender Hot Rod Deluxe",
    )

    assert result.entity_type == REPLACEMENT_COMPONENT
    assert result.valuation_allowed is False


def test_amp_cab_abbreviation_cannot_inherit_combo_amp_value():
    from entity_classifier import REPLACEMENT_COMPONENT, deterministic_entity_assessment

    result = deterministic_entity_assessment(
        {"title": "Pre-Owned Fender Hot Rod Deluxe Cab - Tweed"},
        "Fender Hot Rod Deluxe",
    )

    assert result.entity_type == REPLACEMENT_COMPONENT
    assert result.valuation_allowed is False


def test_cabinet_target_is_not_rejected_for_being_a_cabinet():
    from entity_classifier import deterministic_entity_assessment

    result = deterministic_entity_assessment(
        {
            "title": "Marshall 1960A 4x12 Speaker Cabinet",
            "model": "1960A Cabinet",
        },
        "Marshall 1960A Cabinet",
    )

    assert result.entity_type == "complete_unit"
    assert result.valuation_allowed is True


@pytest.mark.parametrize(("title", "target"), [
    ("ZOOM XYH-6 XY Stereo Mic For Zoom Handy Recorders H6 H5 H8", "Zoom H6"),
    ("Yamaha DX7 Vol 1 Master Group Voice Data ROM", "Yamaha DX7"),
    ("1980s Ensoniq ESQ-1 Synthesizer Cartridge", "Ensoniq ESQ-1"),
    ("Korg MPC-03 + MSC-03 Data Card Bundle for M1", "Korg M1"),
])
def test_target_named_accessories_do_not_inherit_complete_unit_value(title, target):
    from entity_classifier import deterministic_entity_assessment

    result = deterministic_entity_assessment({"title": title}, target)

    assert result.valuation_allowed is False


def test_missing_power_cord_is_not_device_no_power_fault():
    from repair_costs import detect_faults

    faults = detect_faults("Mackie mixer tested working, no power cord included")
    names = {fault.name for fault in faults}

    assert "power_supply" in names
    assert "no_power" not in names


def test_alias_generator_emits_mislisting_variants_with_provenance():
    from acquisition import (
        build_alias_targets,
        expected_query_for_target,
        generate_search_aliases,
        search_strategy_for_target,
    )

    aliases = generate_search_aliases(
        "Elektron Analog Four MKII",
        overrides=("Analog4 MKII", "A4 MKII"),
    )
    assert "Analog4 MKII" in aliases
    assert "A4 MKII" in aliases

    target = build_alias_targets(
        [{"query": "Elektron Analog Four MKII", "product_type": "keyboards-and-synths"}],
        overrides={"Elektron Analog Four MKII": ("A4 MKII",)},
        aliases_per_target=1,
    )[0]
    assert target["search_query"] == "A4 MKII"
    assert expected_query_for_target(target, 999, 19) == "Elektron Analog Four MKII"
    assert search_strategy_for_target(target, 999, 19) == "alias"


def test_alias_retrieval_rejects_structured_third_party_product_identity():
    from acquisition import alias_identity_conflict
    from scan_deals import _matches_target_retrieval

    listing = {
        "title": "Jet Pedals Micro HX Stomp Controller",
        "make": "Jet Pedals",
        "model": "Micro MIDI Controller",
    }

    assert alias_identity_conflict(
        listing, "Line 6 HX Stomp", "HX Stomp"
    ) is True
    assert _matches_target_retrieval(
        listing, "Line 6 HX Stomp", "HX Stomp"
    ) is False


def test_alias_retrieval_allows_missing_brand_for_target_identity_review():
    from acquisition import alias_identity_conflict
    from scan_deals import _matches_target_retrieval

    listing = {"title": "A4 MKII analog synthesizer - works", "make": ""}

    assert alias_identity_conflict(
        listing, "Elektron Analog Four MKII", "A4 MKII"
    ) is False
    assert _matches_target_retrieval(
        listing, "Elektron Analog Four MKII", "A4 MKII"
    ) is True


def test_generated_alias_can_retrieve_canonical_target_without_auto_approval():
    from entity_classifier import deterministic_entity_assessment
    from scan_deals import _matches_target_retrieval

    listing = {
        "title": "A4 MKII analog synthesizer - works",
        "_retrieval_alias": "A4 MKII",
    }
    assert _matches_target_retrieval(
        listing, "Elektron Analog Four MKII", "A4 MKII"
    )
    entity = deterministic_entity_assessment(
        listing, "Elektron Analog Four MKII"
    )
    assert entity.valuation_allowed is True
    assert entity.complete_probability < config.MIN_COMPLETE_PRODUCT_PROBABILITY_FOR_ACTION


def test_alias_entity_confidence_requires_target_identity_not_just_completeness():
    from entity_classifier import UNKNOWN, assess_entity

    class CompleteWrongProductClassifier:
        def classify(self, listing, store_conn=None):
            return SimpleNamespace(
                entity_type="complete_unit",
                complete_probability=1.0,
                target_identity_probability=0.05,
                entity_reasons=("Complete standalone MIDI controller for the target.",),
            )

    listing = {
        "title": "Jet Pedals Micro HX Stomp Controller",
        "description": "A complete standalone MIDI controller for HX Stomp.",
        "_retrieval_alias": "HX Stomp",
        "_expected_query": "Line 6 HX Stomp",
    }
    entity = assess_entity(
        listing,
        expected_query="Line 6 HX Stomp",
        classifier=CompleteWrongProductClassifier(),
    )

    assert entity.entity_type == UNKNOWN
    assert entity.complete_probability == 0.05
    assert entity.valuation_allowed is False


def test_zero_target_identity_probability_is_not_coerced_to_neutral():
    from entity_classifier import UNKNOWN, assess_entity

    class ZeroIdentityClassifier:
        def classify(self, listing, store_conn=None):
            return SimpleNamespace(
                entity_type="complete_unit",
                complete_probability=1.0,
                target_identity_probability=0.0,
                entity_reasons=("Complete accessory, not the target.",),
            )

    entity = assess_entity(
        {
            "title": "Third-party HX Stomp MIDI mate",
            "description": "Standalone controller for the target.",
            "_retrieval_alias": "HX Stomp",
        },
        expected_query="Line 6 HX Stomp",
        classifier=ZeroIdentityClassifier(),
    )

    assert entity.entity_type == UNKNOWN
    assert entity.complete_probability == 0.0


def test_alias_entity_confidence_accepts_complete_target_identity():
    from entity_classifier import assess_entity

    class CompleteTargetClassifier:
        def classify(self, listing, store_conn=None):
            return SimpleNamespace(
                entity_type="complete_unit",
                complete_probability=0.98,
                target_identity_probability=0.97,
                entity_reasons=("Listing is the complete target product.",),
            )

    listing = {
        "title": "A4 MKII analog synthesizer - works",
        "description": "Complete tabletop synth in working condition.",
        "_retrieval_alias": "A4 MKII",
        "_expected_query": "Elektron Analog Four MKII",
    }
    entity = assess_entity(
        listing,
        expected_query="Elektron Analog Four MKII",
        classifier=CompleteTargetClassifier(),
    )

    assert entity.entity_type == "complete_unit"
    assert entity.complete_probability == 0.97
    assert entity.valuation_allowed is True


def test_small_price_gap_becomes_negotiate_not_offer_or_buy():
    from decision import NEGOTIATE, RepairExpectedValue, classify_deal

    expected = RepairExpectedValue(
        strategy="working",
        p_success=1.0,
        success_profit=-5.91,
        failure_profit=-5.91,
        expected_cash_profit=-5.91,
        expected_roi_pct=-0.77,
        labor_hours=0.0,
        labor_cost=0.0,
        economic_profit=-5.91,
        cash_at_risk=770.0,
        salvage_value=760.0,
    )
    repair = SimpleNamespace(
        repairable=True,
        repairability_score=1.0,
        cost_capped=False,
    )
    decision = classify_deal(
        val=_active_market_valuation(match_score=100.0),
        evidence=SimpleNamespace(total=60.5, liquidity_unknown=True),
        profit=-5.91,
        roi_pct=-0.77,
        repair=repair,
        expected_value=expected,
        entity_probability=0.97,
        transaction_risk=0.0,
        required_discount=10.5,
        downside_profit=-20.0,
    )

    assert decision.tier == NEGOTIATE
    assert decision.label == "NEGOTIATE"
    assert decision.near_miss_classification == "PRICE_FIXABLE"


def test_low_success_shutdown_fault_is_classified_as_repair_risk():
    from decision import NEEDS_VERIFICATION, RepairExpectedValue, classify_deal

    expected = RepairExpectedValue(
        strategy="repair",
        p_success=0.26,
        success_profit=65.25,
        failure_profit=-19.04,
        expected_cash_profit=2.88,
        expected_roi_pct=2.9,
        labor_hours=2.35,
        labor_cost=58.75,
        economic_profit=-55.87,
        cash_at_risk=99.26,
        salvage_value=84.96,
    )
    repair = SimpleNamespace(
        repairable=True,
        repairability_score=0.26,
        cost_capped=False,
    )
    decision = classify_deal(
        val=_active_market_valuation(match_score=100.0),
        evidence=SimpleNamespace(total=61.5, liquidity_unknown=True),
        profit=65.25,
        roi_pct=145.0,
        repair=repair,
        expected_value=expected,
        entity_probability=0.97,
        transaction_risk=0.0,
        required_discount=100.0,
        downside_profit=39.18,
    )

    assert decision.tier == NEEDS_VERIFICATION
    assert decision.near_miss_classification == "REPAIR_RISK"


def test_competitor_keyword_stuffing_is_not_an_exact_target_match():
    from valuation import matches_exact_target

    assert not matches_exact_target(
        {
            "title": (
                "Sonulab StompStation Pro Kemper, Quad Cortex Neural DSP, "
                "Nano Cortex, Line6 Helix, AxeFX, ToneX killer"
            )
        },
        "Neural DSP Quad Cortex",
    )


def test_complete_product_with_display_feature_is_not_a_loose_display():
    from entity_classifier import deterministic_entity_assessment

    result = deterministic_entity_assessment(
        {"title": "Synthesizer with OLED Display"},
        "Example Synthesizer",
    )

    assert result.entity_type == "complete_unit"
    assert result.valuation_allowed is True


def test_single_digit_model_code_does_not_match_another_model_number():
    from valuation import matches_exact_target

    assert not matches_exact_target(
        {
            "title": (
                "Teenage Engineering MK-16 Digital Desktop Synthesizer "
                "16-Key Touch Sequencer"
            )
        },
        "Teenage Engineering OP-1",
    )


def test_repair_expected_value_includes_failure_salvage_and_labor():
    from decision import calculate_economics, calculate_repair_expected_value
    from repair_costs import assess_repair

    listing = {
        "price": 250.0,
        "title": "Interface does not power on",
        "description": "The complete unit is dead and sold as is.",
    }
    repair = assess_repair("pro-audio", "non-functioning", listing)
    economics = calculate_economics(
        listing=listing,
        source="reverb",
        product_type="pro-audio",
        asking=250.0,
        resale=700.0,
        repair=repair.cost,
        outbound_shipping=30.0,
        optimize_exit=True,
    )
    expected = calculate_repair_expected_value(
        listing=listing,
        source="reverb",
        product_type="pro-audio",
        asking=250.0,
        resale=700.0,
        repair=repair,
        economics=economics,
        outbound_shipping=30.0,
    )

    assert expected.strategy == "repair"
    assert expected.failure_profit < 0
    assert expected.expected_cash_profit < expected.success_profit
    assert expected.economic_profit < expected.expected_cash_profit
    assert expected.salvage_value == 280.0


def test_uncertain_complete_product_cannot_be_buy_now():
    from decision import NEEDS_VERIFICATION, calculate_economics
    from decision import calculate_repair_expected_value, classify_deal
    from repair_costs import assess_repair

    listing = {"title": "ADAM monitor works perfectly", "price": 100.0}
    repair = assess_repair("pro-audio", "good", listing)
    economics = calculate_economics(
        listing=listing,
        source="reverb",
        product_type="pro-audio",
        asking=100.0,
        resale=400.0,
        repair=repair.cost,
        optimize_exit=True,
    )
    expected = calculate_repair_expected_value(
        listing=listing,
        source="reverb",
        product_type="pro-audio",
        asking=100.0,
        resale=400.0,
        repair=repair,
        economics=economics,
    )
    decision = classify_deal(
        val=_active_market_valuation(match_score=95.0),
        evidence=SimpleNamespace(total=90.0, liquidity_unknown=False),
        profit=economics.profit,
        roi_pct=economics.roi_pct,
        repair=repair,
        expected_value=expected,
        entity_probability=0.82,
    )

    assert decision.tier == NEEDS_VERIFICATION
    assert decision.label == "VERIFY"
    assert any(gate.name == "complete_product" for gate in decision.failed_gates)


def test_exit_optimizer_compares_ebay_reverb_and_local():
    from decision import calculate_economics

    result = calculate_economics(
        listing={"price": 200.0},
        source="reverb",
        product_type="pro-audio",
        asking=200.0,
        resale=500.0,
        repair=0.0,
        outbound_shipping=30.0,
        optimize_exit=True,
    )

    assert set(result.exit_options) == {"ebay", "reverb", "local"}
    assert result.profit == max(
        option["profit"] for option in result.exit_options.values()
    )


def test_information_asymmetry_and_transaction_risk_are_separate():
    from opportunity import seller_opportunity

    settings = {
        "fault_skills": {},
        "category_advantage": {},
        "seller_signals": {
            "matches_for_full_score": 1,
            "source_multipliers": {"ebay": 1.0},
            "phrases": ["found in storage"],
        },
        "transaction_risk_signals": {
            "matches_for_full_score": 1,
            "phrases": ["stock photo"],
        },
    }
    result = seller_opportunity(
        {"description": "Found in storage. Stock photo; actual unit differs."},
        "ebay",
        settings,
    )

    assert result.score == 1.0
    assert result.transaction_risk == 1.0
    assert result.matches == ("found in storage",)
    assert result.risk_matches == ("stock photo",)


def test_ebay_seller_metadata_contributes_transaction_risk():
    from opportunity import seller_opportunity

    settings = {
        "seller_signals": {
            "matches_for_full_score": 1,
            "source_multipliers": {"ebay": 1.0},
            "phrases": [],
        },
        "transaction_risk_signals": {
            "matches_for_full_score": 2,
            "phrases": [],
        },
    }
    result = seller_opportunity(
        {
            "seller_feedback_score": 5,
            "seller_feedback_percentage": "0.0",
            "returns_accepted": False,
        },
        "ebay",
        settings,
    )

    assert result.transaction_risk == 1.0
    assert "seller feedback below 10" in result.risk_matches
    assert "seller feedback below 95%" in result.risk_matches
    assert "no returns" in result.risk_matches


def test_high_transaction_risk_cannot_be_buy_now():
    from decision import NEEDS_VERIFICATION, calculate_economics
    from decision import calculate_repair_expected_value, classify_deal
    from repair_costs import assess_repair

    listing = {"title": "Yamaha NS-10M pair works", "price": 100.0}
    repair = assess_repair("pro-audio", "good", listing)
    economics = calculate_economics(
        listing=listing,
        source="ebay",
        product_type="pro-audio",
        asking=100.0,
        resale=500.0,
        repair=repair.cost,
        optimize_exit=True,
    )
    expected = calculate_repair_expected_value(
        listing=listing,
        source="ebay",
        product_type="pro-audio",
        asking=100.0,
        resale=500.0,
        repair=repair,
        economics=economics,
    )
    decision = classify_deal(
        val=_active_market_valuation(match_score=95.0),
        evidence=SimpleNamespace(total=90.0, liquidity_unknown=False),
        profit=economics.profit,
        roi_pct=economics.roi_pct,
        repair=repair,
        expected_value=expected,
        entity_probability=1.0,
        transaction_risk=1.0,
    )

    assert decision.tier == NEEDS_VERIFICATION
    assert decision.label == "VERIFY"
    assert any(gate.name == "transaction_risk" for gate in decision.failed_gates)


def test_negotiation_helpers_measure_gap_to_walkaway():
    from decision import (
        negotiation_band,
        recommended_offer_price,
        required_discount_pct,
    )

    discount = required_discount_pct(200.0, 174.0)
    assert discount == 13.0
    assert negotiation_band(discount) == "credible_offer"
    assert recommended_offer_price(200.0, 174.0, "ebay") <= 174.0


def test_repair_symptom_preserves_fault_distribution_and_parts_uncertainty():
    estimate = assess_repair(
        "pro-audio",
        "non-functioning",
        {"description": "The interface suddenly stopped and has no power."},
    )

    assert estimate.seller_symptoms == ["no_power"]
    assert sum(
        item["probability"] for item in estimate.fault_hypotheses
        if item["symptom"] == "no_power"
    ) == pytest.approx(1.0)
    assert estimate.parts_source == "symptom_weighted_generic_reserve"
    assert estimate.parts_available_now is None


def test_valuation_exposes_market_fast_and_downside_values():
    from valuation import Valuation

    valuation = Valuation(
        est_resale=320.0,
        comp_n=0,
        confidence="exact",
        match_score=95.0,
        reverb_market_n=6,
        reverb_active_estimate=320.0,
    )

    assert valuation.fast_sale_value == 320.0
    assert valuation.market_value >= valuation.fast_sale_value
    assert valuation.downside_value < valuation.fast_sale_value


def test_retail_used_crosscheck_is_discounted_and_not_a_sold_comp():
    from valuation import Valuation, apply_retail_used_crosscheck

    valuation = Valuation(
        est_resale=1500.0,
        comp_n=0,
        confidence="exact",
        match_score=95.0,
    )
    checked = apply_retail_used_crosscheck(
        valuation,
        {
            "source": "Dealer Used",
            "asking_price": 1000.0,
            "observed_at": datetime.now(timezone.utc).date().isoformat(),
            "url": "https://example.com/item",
        },
    )

    assert checked.fast_sale_value == 1000.0 * config.RETAIL_USED_MARKET_VALUE_ASK_RATIO
    assert checked.comp_n == 0
    assert checked.retail_used_source == "Dealer Used"


def test_target_performance_keeps_availability_separate_from_opportunity():
    import store

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    store.init_db(conn)
    store.record_target_observation(
        conn,
        target_key="Test Synth",
        lane="repair",
        category="synth/keyboard",
        evaluated=20,
        fully_priced=10,
        actionable=2,
        offer_candidates=1,
        buy_candidates=1,
        required_discounts=[5.0, 10.0],
    )

    row = store.target_performance(conn)[0]
    assert row["opportunity_rate_pct"] == 20.0
    assert "availability" not in row

    conn.execute(
        """
        INSERT INTO target_observations (
            target_key, lane, category, observed_at, fully_priced,
            actionable, policy_version
        ) VALUES ('Test Synth', 'repair', 'synth/keyboard', 'legacy', 1, 1, 'legacy')
        """
    )
    assert store.target_performance(conn)[0]["fully_priced"] == 10


def test_active_ask_only_valuation_separates_market_fast_and_liquidation():
    from valuation import Valuation, calibrate_underwriting_values

    valuation = Valuation(
        est_resale=959.20,
        comp_n=0,
        confidence="fuzzy",
        match_score=100.0,
        reverb_market_n=11,
        reverb_active_estimate=959.20,
        market_value=1103.08,
        downside_value=815.32,
    )

    calibrated = calibrate_underwriting_values(valuation)

    assert calibrated.market_value == 959.20
    assert calibrated.fast_sale_value == round(
        959.20 * config.ACTIVE_ONLY_FAST_SALE_RATIO, 2
    )
    assert calibrated.liquidation_value == round(
        calibrated.fast_sale_value * config.ACTIVE_ONLY_LIQUIDATION_RATIO, 2
    )
    assert calibrated.est_resale == calibrated.fast_sale_value
    assert "active_asks" in calibrated.notes


def test_sold_transaction_valuation_does_not_receive_active_only_haircut():
    from valuation import Valuation, calibrate_underwriting_values

    valuation = Valuation(
        est_resale=500.0,
        comp_n=8,
        confidence="exact",
        match_score=100.0,
        reverb_median=500.0,
        downside_value=425.0,
    )

    calibrated = calibrate_underwriting_values(valuation)

    assert calibrated.fast_sale_value == 500.0
    assert calibrated.liquidation_value == 425.0


def test_complete_probability_below_95_percent_is_verify_not_offer():
    from decision import NEEDS_VERIFICATION, calculate_economics
    from decision import calculate_repair_expected_value, classify_deal
    from repair_costs import assess_repair

    listing = {"title": "Working synth", "price": 100.0}
    repair = assess_repair("keyboards-and-synths", "excellent", listing)
    economics = calculate_economics(
        listing=listing,
        source="reverb",
        product_type="keyboards-and-synths",
        asking=100.0,
        resale=500.0,
        repair=0.0,
        optimize_exit=True,
    )
    expected = calculate_repair_expected_value(
        listing=listing,
        source="reverb",
        product_type="keyboards-and-synths",
        asking=100.0,
        resale=500.0,
        repair=repair,
        economics=economics,
    )
    decision = classify_deal(
        val=_active_market_valuation(match_score=96.0),
        evidence=SimpleNamespace(total=90.0, liquidity_unknown=False),
        profit=economics.profit,
        roi_pct=economics.roi_pct,
        repair=repair,
        expected_value=expected,
        entity_probability=0.94,
        required_discount=0.0,
        downside_profit=100.0,
    )

    assert decision.tier == NEEDS_VERIFICATION
    assert decision.label == "VERIFY"
    entity_gate = next(
        gate for gate in decision.failed_gates
        if gate.name == "complete_product"
    )
    assert entity_gate.threshold == 95.0


def test_marketplace_alpha_and_flip_calibration_are_persisted():
    import store

    conn = store.connect(":memory:")
    store.init_db(conn)
    store.record_source_observation(
        conn,
        source="ebay",
        evaluated=20,
        fully_priced=10,
        actionable=2,
        offer_candidates=2,
        buy_candidates=0,
        required_discounts=[10.0, 20.0],
    )
    offer_id = store.log_offer(
        conn,
        source="ebay",
        offer_price=150.0,
        asking_price=180.0,
        item="Test Interface",
    )
    store.resolve_offer(conn, offer_id, "accepted")
    flip_id = store.log_purchase(
        conn,
        listing_id=123,
        item="Test Interface",
        purchase_price=150.0,
        target_key="Test Interface",
        source="ebay",
        predicted_resale=300.0,
        predicted_repair_cost=20.0,
        predicted_labor_hours=1.5,
        predicted_profit=75.0,
        predicted_repair_source="known_fault",
    )
    realized = store.close_flip(
        conn,
        flip_id,
        sold_price=290.0,
        repair_cost=25.0,
        selling_fees=30.0,
        outbound_shipping=15.0,
        actual_labor_hours=2.0,
    )

    source_row = store.source_performance(conn)[0]
    calibration = store.flip_calibration(conn)[0]
    flip = conn.execute("SELECT * FROM flips WHERE id = ?", (flip_id,)).fetchone()

    assert realized == 70.0
    assert source_row["source"] == "ebay"
    assert source_row["opportunity_rate_pct"] == 20.0
    assert source_row["offers_made"] == 1
    assert source_row["offers_accepted"] == 1
    assert source_row["realized_profit"] == 70.0
    assert flip["predicted_profit"] == 75.0
    assert flip["actual_labor_hours"] == 2.0
    assert flip["days_held"] >= 0.0
    assert calibration["repair_source"] == "known_fault"
    assert calibration["avg_repair_cost_error"] == 5.0
    assert calibration["avg_realized_profit"] == 70.0


def test_positive_alert_precision_reports_actionable_and_review_separately():
    from scan_deals import _identity_precision

    deals = [
        SimpleNamespace(
            decision_tier="likely_profitable",
            entity_type="complete_unit",
            complete_probability=0.97,
        ),
        SimpleNamespace(
            decision_tier="needs_verification",
            entity_type="complete_bundle",
            complete_probability=0.91,
        ),
    ]

    precision = _identity_precision(deals)

    assert precision["offer_buy_precision_pct"] == 100.0
    assert precision["positive_precision_pct"] == 50.0


def test_deep_repair_analysis_is_economically_prefiltered():
    from llm_faults import should_deep_classify_repair

    broken = assess_repair(
        "pro-audio",
        "non-functioning",
        {"description": "Does not power on."},
    )
    untested = assess_repair(
        "pro-audio",
        "non-functioning",
        {"description": "Untested and sold as-is."},
    )

    assert should_deep_classify_repair(
        condition="non-functioning",
        asking=300.0,
        fast_sale_value=500.0,
        keyword_estimate=broken,
    ) is True
    assert should_deep_classify_repair(
        condition="non-functioning",
        asking=475.0,
        fast_sale_value=500.0,
        keyword_estimate=broken,
    ) is False
    assert should_deep_classify_repair(
        condition="non-functioning",
        asking=400.0,
        fast_sale_value=500.0,
        keyword_estimate=untested,
        force=True,
    ) is True
