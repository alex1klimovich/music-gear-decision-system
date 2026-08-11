"""Static configuration: targets, thresholds, fees.

Secrets (tokens, webhook URLs) live in .env and are loaded here via python-dotenv
so the rest of the app can import them from one place.
"""

import os

from dotenv import load_dotenv

from acquisition import build_alias_targets

load_dotenv()

# --- Secrets (from .env) ---------------------------------------------------

REVERB_TOKEN = os.getenv("REVERB_TOKEN", "")

# ntfy.sh push notifications. Subscribe in the ntfy app to the same topic.
NTFY_SERVER = os.getenv("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC = os.getenv("NTFY_TOPIC", "")
# Optional separate topic for low-confidence finds; falls back to main topic.
NTFY_REVIEW_TOPIC = os.getenv("NTFY_REVIEW_TOPIC", "") or NTFY_TOPIC

# --- API ------------------------------------------------------------------

REVERB_API_BASE = "https://api.reverb.com/api"
# Reverb retired the public Price Guide search/transaction endpoints in July
# 2026. Comparison Shopping Pages remain available and provide an exact product
# mapping plus current same-product inventory. Active asks are discounted and
# evidence-scored; they are never represented as sold comps.
REVERB_ACTIVE_FALLBACK_ENABLED = os.getenv(
    "REVERB_ACTIVE_FALLBACK_ENABLED", "1"
) != "0"
REVERB_ACTIVE_FALLBACK_DISCOUNT = 0.80
REVERB_ACTIVE_FALLBACK_MIN_N = 5
# Active asks are not sales. Old inventory is especially misleading: a high
# price that has sat for months is evidence against that valuation, not for it.
# Exclude very old used asks and progressively discount the remaining sample.
ACTIVE_ASK_MAX_AGE_DAYS = 90
ACTIVE_ASK_STALE_AFTER_DAYS = 14
ACTIVE_ASK_STALE_DISCOUNT_PER_30_DAYS = 0.10
ACTIVE_ASK_MIN_STALE_FACTOR = 0.70
# Liquidity needs time-series evidence. Supply count alone is never demand.
# A week/three snapshots is only enough for a low-confidence turnover signal;
# confidence improves after a month and multiple observed exits.
LIQUIDITY_MIN_SNAPSHOTS = int(os.getenv("LIQUIDITY_MIN_SNAPSHOTS", "3"))
LIQUIDITY_MIN_OBSERVATION_DAYS = float(
    os.getenv("LIQUIDITY_MIN_OBSERVATION_DAYS", "7")
)
MIN_REPAIRABILITY_SCORE_FOR_BUY = float(
    os.getenv("MIN_REPAIRABILITY_SCORE_FOR_BUY", "0.55")
)
MIN_COMPLETE_PRODUCT_PROBABILITY_FOR_ACTION = float(
    os.getenv("MIN_COMPLETE_PRODUCT_PROBABILITY_FOR_ACTION", "0.95")
)
# Decision policy: working arbitrage can tolerate a lower percentage return
# because no bench outcome is required. Repair arbitrage must survive failure,
# salvage, and labor assumptions before it becomes a buy alert.
WORKING_BUY_MIN_PROFIT = float(os.getenv("WORKING_BUY_MIN_PROFIT", "75"))
WORKING_BUY_MIN_ROI_PCT = float(os.getenv("WORKING_BUY_MIN_ROI_PCT", "20"))
REPAIR_BUY_MIN_EV_PROFIT = float(os.getenv("REPAIR_BUY_MIN_EV_PROFIT", "80"))
REPAIR_BUY_MIN_EV_ROI_PCT = float(os.getenv("REPAIR_BUY_MIN_EV_ROI_PCT", "40"))
REPAIR_BUY_MIN_SUCCESS_PROFIT = float(
    os.getenv("REPAIR_BUY_MIN_SUCCESS_PROFIT", "125")
)
REPAIR_BUY_MIN_SUCCESS_PCT = float(
    os.getenv("REPAIR_BUY_MIN_SUCCESS_PCT", "65")
)
# Seller-contact threshold only. Passing this creates a NEGOTIATE lead, never
# acquisition approval; valuation and at-price economics must still be cleared.
NEGOTIATE_MAX_REQUIRED_DISCOUNT_PCT = float(
    os.getenv("NEGOTIATE_MAX_REQUIRED_DISCOUNT_PCT", "15")
)
INTERNAL_LABOR_RATE = float(os.getenv("INTERNAL_LABOR_RATE", "25"))
LIQUIDITY_SNAPSHOT_INTERVAL_HOURS = float(
    os.getenv("LIQUIDITY_SNAPSHOT_INTERVAL_HOURS", "6")
)
LIQUIDITY_PROBE_LIMIT_PER_PASS = int(
    os.getenv("LIQUIDITY_PROBE_LIMIT_PER_PASS", "30")
)
# Public Sweetwater Price Advisor pages describe their recommendations as based
# on aggregated sales history and speed of sale. They do not expose sample
# counts, so this is supporting liquidity evidence and a resale ceiling, never
# a replacement for transaction-level sold comps.
PRICE_ADVISOR_REFRESH_HOURS = float(
    os.getenv("PRICE_ADVISOR_REFRESH_HOURS", "24")
)
PRICE_ADVISOR_CONDITION = os.getenv("PRICE_ADVISOR_CONDITION", "Good")
PRICE_ADVISOR_SELL_FAST_DAYS_LOW = 5
PRICE_ADVISOR_SELL_FAST_DAYS_HIGH = 10
SWEETWATER_PRICE_GUIDES = {
    "Audient iD22": "https://www.sweetwater.com/used/guide/iD22--audient-id22",
    "Boss BD-2": "https://www.sweetwater.com/used/guide/BD2--boss-bd-2-blues-driver-pedal",
    "Boss RC-20XL": "https://www.sweetwater.com/used/guide/RC20XL--boss-rc-20xl",
    "Roland SP-404MKII": "https://www.sweetwater.com/used/guide/SP404mkII--roland-sp-404mkii-linear-wave-sampler",
    "Roland TR-6S": "https://www.sweetwater.com/used/guide/TR6S--roland-tr-6s-rhythm-performer",
    "Elektron Digitakt": "https://www.sweetwater.com/used/guide/Digitakt--elektron-digitakt-8-voice-drum-computer-and-sampler",
    "Line 6 HX Stomp": "https://www.sweetwater.com/used/guide/HXStomp--line-6-hx-stomp-guitar-multi-effects-floor-processor",
    "ADAM T7V": "https://www.sweetwater.com/used/guide/T7V--adam-audio-t7v-7-inch-powered-studio-monitor",
    "Avantone Active MixCube": "https://www.sweetwater.com/used/guide/MixCubeAEaCrm--avantone-pro-active-mixcube-5.25-inch-powered-studio-monitor-retro-cream-each",
    "Genelec 8030": "https://www.sweetwater.com/used/guide/8030A--genelec-8030a",
    "Korg M50 61": "https://www.sweetwater.com/used/guide/M50-61--korg-m50-61",
}
# Some product pages group dozens of color/finish variants. Limit live-market
# expansion so one fuzzy match cannot trigger dozens of API calls.
REVERB_MAX_CANONICAL_IDS = 5
MARKET_SNAPSHOT_MAX_PAGES = int(os.getenv("MARKET_SNAPSHOT_MAX_PAGES", "3"))
# Set to 1 only if Reverb restores /priceguide/{id}/transactions. It currently
# returns 403 "This endpoint is no longer publicly available."
REVERB_SOLD_API_ENABLED = os.getenv("REVERB_SOLD_API_ENABLED", "0") == "1"
# Local-pickup-only listings cannot be costed accurately without routing and
# travel-time data. Keep them out of deal rankings unless explicitly enabled.
ALLOW_LOCAL_PICKUP_ONLY = os.getenv("ALLOW_LOCAL_PICKUP_ONLY", "0") == "1"

# --- Search targets -------------------------------------------------------
# Curated for cheap/easy fixes + good resale margins. The repair edge is in
# repair_costs.py (per-category fault costs).
TARGETS = [
    # Pedals — jacks/switches/pots are quick, cheap fixes.
    {"query": "overdrive pedal", "product_type": "effects-and-pedals", "ebay_category_id": "41415"},
    {"query": "delay pedal", "product_type": "effects-and-pedals", "ebay_category_id": "41415"},
    {"query": "fuzz pedal", "product_type": "effects-and-pedals", "ebay_category_id": "41415"},
    {"query": "reverb pedal", "product_type": "effects-and-pedals", "ebay_category_id": "41415"},
    {"query": "multi effects pedal", "product_type": "effects-and-pedals", "ebay_category_id": "41415"},
    # Synths / drum machines / samplers — pots/sliders, key contacts, pads, power.
    {"query": "synthesizer", "product_type": "keyboards-and-synths", "ebay_category_id": "38071"},
    {"query": "analog synth", "product_type": "keyboards-and-synths", "ebay_category_id": "38071"},
    {"query": "drum machine", "product_type": "keyboards-and-synths", "ebay_category_id": "38069"},
    {"query": "sampler", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "akai mpc", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    # Amps — tubes, fuses, jacks, scratchy pots, reverb tanks.
    {"query": "tube amp", "product_type": "amps", "ebay_category_id": "38072"},
    {"query": "guitar combo amp", "product_type": "amps", "ebay_category_id": "38072"},
    {"query": "bass amp", "product_type": "amps", "ebay_category_id": "38072"},
    # Pro audio — interfaces (USB/power), monitors (fuse, re-foam), mixers (faders).
    {"query": "audio interface", "product_type": "pro-audio", "ebay_category_id": "123445"},
    {"query": "studio monitor", "product_type": "pro-audio", "ebay_category_id": "47091"},
    {"query": "mixer", "product_type": "pro-audio", "ebay_category_id": "4785"},
    # DJ — turntables (pitch/motor/cartridge), CDJs & controllers (jog/faders/USB).
    {"query": "turntable", "product_type": "dj-and-lighting", "ebay_category_id": "48460"},
    {"query": "pioneer cdj", "product_type": "dj-and-lighting", "ebay_category_id": "91384"},
    {"query": "dj controller", "product_type": "dj-and-lighting", "ebay_category_id": "182111"},
    # Model-specific searches keep older, high-value repair candidates from
    # being crowded out by the newest generic-category listings.
    {"query": "ADAM A7X", "product_type": "pro-audio", "ebay_category_id": "47091"},
    {"query": "ADAM A5X", "product_type": "pro-audio", "ebay_category_id": "47091"},
    {"query": "ADAM A8X", "product_type": "pro-audio", "ebay_category_id": "47091"},
    {"query": "Yamaha HS8", "product_type": "pro-audio", "ebay_category_id": "47091"},
    {"query": "Yamaha HS7", "product_type": "pro-audio", "ebay_category_id": "47091"},
    {"query": "Yamaha HS80M", "product_type": "pro-audio", "ebay_category_id": "47091"},
    {"query": "KRK Rokit 8", "product_type": "pro-audio", "ebay_category_id": "47091"},
    {"query": "Genelec 8030", "product_type": "pro-audio", "ebay_category_id": "47091"},
    {"query": "Focal Alpha 65", "product_type": "pro-audio", "ebay_category_id": "47091"},
    {"query": "Universal Audio Apollo Twin", "product_type": "pro-audio", "ebay_category_id": "123445"},
    {"query": "Focusrite Scarlett 18i20", "product_type": "pro-audio", "ebay_category_id": "123445"},
    {"query": "Focusrite Clarett 8Pre", "product_type": "pro-audio", "ebay_category_id": "123445"},
    {"query": "Audient iD22", "product_type": "pro-audio", "ebay_category_id": "123445"},
    {"query": "Audient iD44", "product_type": "pro-audio", "ebay_category_id": "123445"},
    {"query": "RME Fireface UCX", "product_type": "pro-audio", "ebay_category_id": "123445"},
    {"query": "MOTU 828", "product_type": "pro-audio", "ebay_category_id": "123445"},
    {"query": "Zoom R24", "product_type": "pro-audio", "ebay_category_id": "15199"},
    {"query": "Tascam Portastudio", "product_type": "pro-audio", "ebay_category_id": "15199"},
    {"query": "Tascam 424", "product_type": "pro-audio", "ebay_category_id": "15199"},
    {"query": "Tascam 488", "product_type": "pro-audio", "ebay_category_id": "15199"},
    {"query": "Mackie 1642 VLZ", "product_type": "pro-audio", "ebay_category_id": "4785"},
    {"query": "Behringer UFX1204", "product_type": "pro-audio", "ebay_category_id": "4785"},
    {"query": "Roland SP-404", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Roland SP-404MKII", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Roland TR-8S", "product_type": "keyboards-and-synths", "ebay_category_id": "38069"},
    {"query": "Roland MV-8000", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Roland MV-8800", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Roland MC-909", "product_type": "keyboards-and-synths", "ebay_category_id": "38069"},
    {"query": "Akai MPC Live", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Akai MPC Live II", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Akai MPC One", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Akai MPC1000", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Akai MPC2500", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Elektron Digitakt", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Elektron Digitone", "product_type": "keyboards-and-synths", "ebay_category_id": "38071"},
    {"query": "Elektron Syntakt", "product_type": "keyboards-and-synths", "ebay_category_id": "38069"},
    {"query": "Elektron Octatrack", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Elektron Analog Rytm", "product_type": "keyboards-and-synths", "ebay_category_id": "38069"},
    {"query": "Yamaha RS7000", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Korg MS2000", "product_type": "keyboards-and-synths", "ebay_category_id": "38071"},
    {"query": "Korg Minilogue", "product_type": "keyboards-and-synths", "ebay_category_id": "38071"},
    {"query": "Korg Minilogue XD", "product_type": "keyboards-and-synths", "ebay_category_id": "38071"},
    {"query": "Elektron Analog Four MKII", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 1000, "outbound_shipping": 28, "diagnostic_reserve": 100},
    {"query": "Roland Alpha Juno 1", "web_query": "Alpha Juno", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 500, "outbound_shipping": 55, "diagnostic_reserve": 80},
    {"query": "Korg M50 61", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 500, "outbound_shipping": 60, "diagnostic_reserve": 100},
    {"query": "Yamaha RX-15", "product_type": "keyboards-and-synths", "ebay_category_id": "38069", "price_max": 130, "outbound_shipping": 20, "diagnostic_reserve": 50},
    {"query": "Roland Juno-Gi", "web_query": "JUNO-Gi", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 500, "outbound_shipping": 60, "diagnostic_reserve": 100},
    {"query": "microKORG", "product_type": "keyboards-and-synths", "ebay_category_id": "38071"},
    {"query": "Arturia MicroFreak", "product_type": "keyboards-and-synths", "ebay_category_id": "38071"},
    {"query": "Teenage Engineering OP-1", "product_type": "keyboards-and-synths", "ebay_category_id": "38071"},
    {"query": "Ableton Push 2", "product_type": "keyboards-and-synths", "ebay_category_id": "178896", "outbound_shipping": 22},
    {"query": "Native Instruments Maschine MK3", "product_type": "keyboards-and-synths", "ebay_category_id": "178896", "outbound_shipping": 20},
    {"query": "Native Instruments Maschine Plus", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "outbound_shipping": 20},
    # Compact controllers and grooveboxes with enough working value to absorb
    # fees and shipping. Entry-level Launchpads and mini keyboards are omitted:
    # their typical $40-$75 working prices leave little viable repair margin.
    {"query": "Novation Launchpad Pro MK3", "product_type": "keyboards-and-synths", "ebay_category_id": "178896", "outbound_shipping": 18},
    {"query": "Arturia KeyStep Pro", "product_type": "keyboards-and-synths", "ebay_category_id": "178896", "outbound_shipping": 24},
    {"query": "Arturia BeatStep Pro", "product_type": "keyboards-and-synths", "ebay_category_id": "178896", "outbound_shipping": 18},
    {"query": "Akai APC40 MKII", "product_type": "keyboards-and-synths", "ebay_category_id": "178896", "outbound_shipping": 24},
    {"query": "Novation Circuit Tracks", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "outbound_shipping": 18},
    {"query": "Novation Circuit Rhythm", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "outbound_shipping": 18},
    {"query": "Elektron Model Samples", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "outbound_shipping": 18},
    {"query": "Elektron Model Cycles", "product_type": "keyboards-and-synths", "ebay_category_id": "38069", "outbound_shipping": 18},
    {"query": "Roland MC-101", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "outbound_shipping": 18},
    {"query": "Yamaha Reface CS", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "outbound_shipping": 24},
    {"query": "Yamaha Reface DX", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "outbound_shipping": 24},
    {"query": "Yamaha Reface CP", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "outbound_shipping": 24},
    {"query": "Boss RC-505", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "outbound_shipping": 22},
    {"query": "Boss RC-505 MKII", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "outbound_shipping": 22},
    {"query": "Zoom LiveTrak L-8", "product_type": "pro-audio", "ebay_category_id": "4785", "outbound_shipping": 24},
    # Larger controllers can still work, but their target-specific shipping is
    # intentionally much higher than the compact-device estimate.
    {"query": "Akai MPK249", "product_type": "keyboards-and-synths", "ebay_category_id": "178896", "outbound_shipping": 42},
    {"query": "Arturia KeyLab 49 MkII", "product_type": "keyboards-and-synths", "ebay_category_id": "178896", "price_max": 500, "outbound_shipping": 42},
    {"query": "Native Instruments Komplete Kontrol S49 MK2", "product_type": "keyboards-and-synths", "ebay_category_id": "178896", "price_max": 500, "outbound_shipping": 42},
    {"query": "Novation 49SL MKIII", "product_type": "keyboards-and-synths", "ebay_category_id": "178896", "price_max": 550, "outbound_shipping": 42},
    {"query": "Korg Wavestate", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 500, "outbound_shipping": 36},
    {"query": "Korg Opsix", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 500, "outbound_shipping": 36},
    {"query": "Korg Modwave", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 500, "outbound_shipping": 36},
    {"query": "Ensoniq ESQ-1", "product_type": "keyboards-and-synths", "ebay_category_id": "38071"},
    {"query": "Technics SL-1200", "product_type": "dj-and-lighting", "ebay_category_id": "48460"},
    {"query": "Pioneer DDJ-1000", "product_type": "dj-and-lighting", "ebay_category_id": "182111"},
    {"query": "Pioneer XDJ-RX", "product_type": "dj-and-lighting", "ebay_category_id": "182111"},
    {"query": "Denon MCX8000", "product_type": "dj-and-lighting", "ebay_category_id": "182111"},
    {"query": "Fender Hot Rod Deluxe", "product_type": "amps", "ebay_category_id": "38072"},
    {"query": "Fender Blues Junior", "product_type": "amps", "ebay_category_id": "38072"},
    {"query": "Ampeg PF-500", "product_type": "amps", "ebay_category_id": "38072"},
    {"query": "Line 6 HX Stomp", "product_type": "effects-and-pedals", "ebay_category_id": "41415"},
    # High-liquidity additions from Reverb's used-gear sales rankings. Explicit
    # caps let the scanner cover valuable units without raising every search.
    {"query": "Focusrite Scarlett 18i20 3rd Gen", "product_type": "pro-audio", "ebay_category_id": "123445"},
    {"query": "Behringer XR18", "product_type": "pro-audio", "ebay_category_id": "4785"},
    {"query": "Tascam Model 12", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 550},
    {"query": "Zoom LiveTrak L-12", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 500},
    {"query": "RME Babyface Pro FS", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 700},
    {"query": "Universal Audio Apollo x6", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 800},
    {"query": "Neumann KH 120", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 700},
    {"query": "Genelec 8040", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 700},
    {"query": "Yamaha NS-10M", "product_type": "pro-audio", "ebay_category_id": "47091"},
    {"query": "Strymon BigSky", "product_type": "effects-and-pedals", "ebay_category_id": "41415"},
    {"query": "Strymon Timeline", "product_type": "effects-and-pedals", "ebay_category_id": "41415"},
    {"query": "Strymon Iridium", "product_type": "effects-and-pedals", "ebay_category_id": "41415"},
    {"query": "Hologram Microcosm", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 500},
    {"query": "Line 6 HX Stomp XL", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 550},
    {"query": "Line 6 Helix LT", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 700},
    {"query": "Boss RE-202", "product_type": "effects-and-pedals", "ebay_category_id": "41415"},
    {"query": "Moog DFAM", "product_type": "keyboards-and-synths", "ebay_category_id": "38069", "price_max": 500},
    {"query": "Moog Mother-32", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 500},
    {"query": "Polyend Tracker", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Dirtywave M8", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "price_max": 650},
    {"query": "Korg Drumlogue", "product_type": "keyboards-and-synths", "ebay_category_id": "38069"},
    {"query": "Teenage Engineering EP-133", "product_type": "keyboards-and-synths", "ebay_category_id": "38070"},
    {"query": "Teenage Engineering OP-1 Field", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "price_max": 850},
    {"query": "Akai Force", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "price_max": 650},
    {"query": "Novation Peak", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 800},
    {"query": "ASM Hydrasynth Desktop", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 600},
    {"query": "Pioneer DDJ-800", "product_type": "dj-and-lighting", "ebay_category_id": "182111", "price_max": 700},
    {"query": "Rane One", "product_type": "dj-and-lighting", "ebay_category_id": "182111", "price_max": 800},
    # High-value studio monitors. Driver faults carry a substantial reserve in
    # repair_costs.py; PSU/capacitor faults remain the preferred buys.
    {"query": "Mackie HR824", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 500, "outbound_shipping": 48, "diagnostic_reserve": 110},
    {"query": "Dynaudio BM5A", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 600, "outbound_shipping": 45, "diagnostic_reserve": 125},
    {"query": "Focal Shape 65", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 750, "outbound_shipping": 48, "diagnostic_reserve": 150},
    {"query": "Kali IN-8", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 500, "outbound_shipping": 48, "diagnostic_reserve": 125},
    # Interfaces/converters. No-boot listings are board-level gambles, so these
    # reserves are intentionally much higher than a named jack or PSU fault.
    {"query": "Universal Audio Apollo x8", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 1200, "outbound_shipping": 35, "diagnostic_reserve": 200},
    {"query": "Universal Audio Apollo x8p", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 1300, "outbound_shipping": 35, "diagnostic_reserve": 220},
    {"query": "RME Fireface 802", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 1100, "outbound_shipping": 32, "diagnostic_reserve": 180},
    {"query": "RME Fireface UFX II", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 1400, "outbound_shipping": 35, "diagnostic_reserve": 220},
    {"query": "Apogee Quartet", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 650, "outbound_shipping": 25, "diagnostic_reserve": 150},
    {"query": "Apogee Ensemble Thunderbolt", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 900, "outbound_shipping": 35, "diagnostic_reserve": 180},
    {"query": "PreSonus Quantum HD2", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 550, "outbound_shipping": 22, "diagnostic_reserve": 130},
    # Digital mixers are liquid and modular enough for fader, encoder, I/O, and
    # power repairs. Mainboard, DSP, and unknown no-boot faults stay expensive.
    {"query": "Behringer X32 Rack", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 900, "outbound_shipping": 42, "diagnostic_reserve": 175},
    {"query": "Behringer X32 Producer", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 950, "outbound_shipping": 65, "diagnostic_reserve": 190},
    {"query": "Soundcraft Ui24R", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 750, "outbound_shipping": 35, "diagnostic_reserve": 160},
    {"query": "Allen Heath QU-16", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 1000, "outbound_shipping": 85, "diagnostic_reserve": 220},
    {"query": "Allen Heath SQ-5", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 1500, "outbound_shipping": 95, "diagnostic_reserve": 250},
    {"query": "Mackie DL32R", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 650, "outbound_shipping": 38, "diagnostic_reserve": 150},
    {"query": "Zoom LiveTrak L-20", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 650, "outbound_shipping": 55, "diagnostic_reserve": 150},
    # Analog outboard is a strong bench-repair category: discrete signal paths,
    # conventional PSUs, pots, relays, tubes, and widely available passives.
    {"query": "Empirical Labs Distressor EL8", "product_type": "pro-audio", "ebay_category_id": "619", "price_max": 1000, "outbound_shipping": 28, "diagnostic_reserve": 140},
    {"query": "Focusrite ISA One", "product_type": "pro-audio", "ebay_category_id": "619", "price_max": 450, "outbound_shipping": 32, "diagnostic_reserve": 100},
    {"query": "dbx 160A", "product_type": "pro-audio", "ebay_category_id": "619", "price_max": 350, "outbound_shipping": 25, "diagnostic_reserve": 90},
    {"query": "Warm Audio WA76", "product_type": "pro-audio", "ebay_category_id": "619", "price_max": 500, "outbound_shipping": 30, "diagnostic_reserve": 110},
    {"query": "Avalon VT-737SP", "product_type": "pro-audio", "ebay_category_id": "619", "price_max": 1400, "outbound_shipping": 38, "diagnostic_reserve": 200},
    # Rack effects retain value, but only explicit PSU, display, encoder, or I/O
    # faults are attractive. Unknown DSP failures receive a large reserve.
    {"query": "Lexicon PCM 81", "product_type": "pro-audio", "ebay_category_id": "619", "price_max": 700, "outbound_shipping": 28, "diagnostic_reserve": 175},
    {"query": "Eventide Eclipse", "product_type": "pro-audio", "ebay_category_id": "619", "price_max": 850, "outbound_shipping": 28, "diagnostic_reserve": 200},
    # Current modelers sell quickly, but proprietary DSP boards make blind
    # no-power bets unsuitable. Mechanical and connector faults remain viable.
    {"query": "Neural DSP Quad Cortex", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 1200, "outbound_shipping": 28, "diagnostic_reserve": 220},
    {"query": "Line 6 Helix Floor", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 850, "outbound_shipping": 35, "diagnostic_reserve": 180},
    {"query": "Fractal Audio FM3", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 750, "outbound_shipping": 25, "diagnostic_reserve": 180},
    {"query": "Fractal Audio FM9", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 1200, "outbound_shipping": 35, "diagnostic_reserve": 220},
    {"query": "Kemper Profiler Stage", "product_type": "amps", "ebay_category_id": "619", "price_max": 1000, "outbound_shipping": 38, "diagnostic_reserve": 220},
    {"query": "Kemper Profiler Head", "product_type": "amps", "ebay_category_id": "619", "price_max": 950, "outbound_shipping": 42, "diagnostic_reserve": 220},
    # Club-standard DJ hardware has strong resale and replaceable faders,
    # buttons, encoders, drives, and I/O boards. Liquid damage remains rejected.
    {"query": "Pioneer CDJ-2000NXS", "product_type": "dj-and-lighting", "ebay_category_id": "91384", "price_max": 1000, "outbound_shipping": 45, "diagnostic_reserve": 180},
    {"query": "Pioneer CDJ-2000NXS2", "product_type": "dj-and-lighting", "ebay_category_id": "91384", "price_max": 1400, "outbound_shipping": 45, "diagnostic_reserve": 220},
    {"query": "Pioneer DJM-900NXS", "product_type": "dj-and-lighting", "ebay_category_id": "19699", "price_max": 1000, "outbound_shipping": 40, "diagnostic_reserve": 180},
    {"query": "Pioneer XDJ-RX2", "product_type": "dj-and-lighting", "ebay_category_id": "182111", "price_max": 1100, "outbound_shipping": 70, "diagnostic_reserve": 200},
    {"query": "Allen Heath Xone 92", "product_type": "dj-and-lighting", "ebay_category_id": "19699", "price_max": 900, "outbound_shipping": 42, "diagnostic_reserve": 160},
    # Legacy synths with known service paths: contacts, batteries, displays,
    # sliders, PSUs, and (for the Juno-106) available replacement voice modules.
    {"query": "Roland Juno-106", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 1400, "outbound_shipping": 75, "diagnostic_reserve": 200},
    {"query": "Yamaha DX7", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 550, "outbound_shipping": 65, "diagnostic_reserve": 130},
    {"query": "Roland D-50", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 650, "outbound_shipping": 70, "diagnostic_reserve": 150},
    {"query": "Korg M1", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 550, "outbound_shipping": 70, "diagnostic_reserve": 140},
    {"query": "Access Virus TI Desktop", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 1000, "outbound_shipping": 28, "diagnostic_reserve": 220},
    {"query": "Nord Lead 2X", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 950, "outbound_shipping": 65, "diagnostic_reserve": 180},
    # Portable field recorders are compact and liquid; explicit USB, encoder,
    # battery-contact, and channel faults are the preferred repair cases.
    {"query": "Sound Devices MixPre-6 II", "product_type": "pro-audio", "ebay_category_id": "15199", "price_max": 800, "outbound_shipping": 20, "diagnostic_reserve": 180},
    {"query": "Zoom F6", "product_type": "pro-audio", "ebay_category_id": "15199", "price_max": 500, "outbound_shipping": 20, "diagnostic_reserve": 130},
    # Compact tube heads avoid combo-amp freight while preserving straightforward
    # tube, fuse, jack, pot, and power-supply repair opportunities.
    {"query": "Orange Tiny Terror", "product_type": "amps", "ebay_category_id": "38072", "price_max": 450, "outbound_shipping": 35, "diagnostic_reserve": 120},
    {"query": "Marshall DSL20HR", "product_type": "amps", "ebay_category_id": "38072", "price_max": 500, "outbound_shipping": 38, "diagnostic_reserve": 140},
    # Compact demand-led additions. Recent Reverb bestseller data supports the
    # pedal/sampler families; the rest emphasize replaceable controls, ports,
    # storage, external supplies, conventional PSU rails, and manageable freight.
    {"query": "Boss BD-2", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "outbound_shipping": 12},
    {"query": "Boss GE-7", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "outbound_shipping": 12},
    {"query": "Boss DD-7", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "outbound_shipping": 12},
    {"query": "Boss RV-6", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "outbound_shipping": 12},
    {"query": "Boss RC-5", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "outbound_shipping": 12},
    {"query": "Boss RC-500", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "outbound_shipping": 16},
    {"query": "MXR Carbon Copy M169", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "outbound_shipping": 12},
    {"query": "DigiTech Drop", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "outbound_shipping": 12},
    {"query": "Keeley Compressor Plus", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "outbound_shipping": 12},
    {"query": "Line 6 HX Effects", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 500, "outbound_shipping": 24, "diagnostic_reserve": 150},
    {"query": "Eventide H9", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 500, "outbound_shipping": 16, "diagnostic_reserve": 130},
    {"query": "Arturia MiniFreak", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 500, "outbound_shipping": 34, "diagnostic_reserve": 130},
    {"query": "Novation Bass Station II", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 450, "outbound_shipping": 34, "diagnostic_reserve": 110},
    {"query": "Korg Monologue", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "outbound_shipping": 30, "diagnostic_reserve": 100},
    {"query": "Roland SP-404SX", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "outbound_shipping": 18, "diagnostic_reserve": 100},
    {"query": "Roland MC-707", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "price_max": 650, "outbound_shipping": 24, "diagnostic_reserve": 150},
    {"query": "Roland TR-6S", "product_type": "keyboards-and-synths", "ebay_category_id": "38069", "outbound_shipping": 18, "diagnostic_reserve": 110},
    {"query": "Roland JU-06A", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "outbound_shipping": 16, "diagnostic_reserve": 110},
    {"query": "Akai MPC One Plus", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "price_max": 600, "outbound_shipping": 24, "diagnostic_reserve": 150},
    {"query": "Elektron Digitakt II", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "price_max": 750, "outbound_shipping": 18, "diagnostic_reserve": 180},
    {"query": "Synthstrom Deluge", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "price_max": 850, "outbound_shipping": 20, "diagnostic_reserve": 180},
    {"query": "RME Babyface Pro", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 650, "outbound_shipping": 18, "diagnostic_reserve": 160},
    {"query": "MOTU UltraLite mk5", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 550, "outbound_shipping": 18, "diagnostic_reserve": 150},
    {"query": "Focusrite Clarett+ 8Pre", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 650, "outbound_shipping": 30, "diagnostic_reserve": 160},
    {"query": "SSL 12 Audio Interface", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 450, "outbound_shipping": 20, "diagnostic_reserve": 120},
    {"query": "Audient EVO 16", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 450, "outbound_shipping": 22, "diagnostic_reserve": 130},
    {"query": "Apogee Duet 3", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 500, "outbound_shipping": 18, "diagnostic_reserve": 150},
    {"query": "Zoom H6", "product_type": "pro-audio", "ebay_category_id": "15199", "outbound_shipping": 16, "diagnostic_reserve": 90},
    {"query": "Zoom H8", "product_type": "pro-audio", "ebay_category_id": "15199", "outbound_shipping": 18, "diagnostic_reserve": 110},
    {"query": "Tascam Portacapture X8", "product_type": "pro-audio", "ebay_category_id": "15199", "price_max": 450, "outbound_shipping": 18, "diagnostic_reserve": 130},
    {"query": "dbx 286s", "product_type": "pro-audio", "ebay_category_id": "619", "outbound_shipping": 24, "diagnostic_reserve": 80},
    {"query": "ART Pro MPA II", "product_type": "pro-audio", "ebay_category_id": "619", "price_max": 400, "outbound_shipping": 30, "diagnostic_reserve": 100},
    {"query": "Pioneer DDJ-FLX6", "product_type": "dj-and-lighting", "ebay_category_id": "182111", "price_max": 550, "outbound_shipping": 42, "diagnostic_reserve": 140},
    {"query": "Native Instruments Traktor Kontrol S4 MK3", "product_type": "dj-and-lighting", "ebay_category_id": "182111", "price_max": 550, "outbound_shipping": 34, "diagnostic_reserve": 140},
    {"query": "Orange Micro Dark", "product_type": "amps", "ebay_category_id": "38072", "outbound_shipping": 20, "diagnostic_reserve": 80},
    {"query": "PRS MT 15", "product_type": "amps", "ebay_category_id": "38072", "price_max": 550, "outbound_shipping": 35, "diagnostic_reserve": 130},
    {"query": "EVH 5150 III LBX", "product_type": "amps", "ebay_category_id": "38072", "price_max": 600, "outbound_shipping": 38, "diagnostic_reserve": 150},
    # Models surfaced by broad fault-phrase discovery. Exact searches keep
    # older repair listings visible after they fall out of newest-first pages.
    {"query": "Avantone Active MixCube", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 250, "outbound_shipping": 20, "diagnostic_reserve": 60},
    {"query": "Casio CZ-1000", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 300, "outbound_shipping": 55, "diagnostic_reserve": 120},
    {"query": "Korg Kaoss Pad KP2", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "price_max": 250, "outbound_shipping": 18, "diagnostic_reserve": 80},
    {"query": "Korg Electribe ER-1", "product_type": "keyboards-and-synths", "ebay_category_id": "38069", "price_max": 300, "outbound_shipping": 22, "diagnostic_reserve": 90},
    {"query": "Alesis HR-16", "product_type": "keyboards-and-synths", "ebay_category_id": "38069", "price_max": 250, "outbound_shipping": 20, "diagnostic_reserve": 70},
    {"query": "Line 6 DL4", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 300, "outbound_shipping": 14, "diagnostic_reserve": 70},
    {"query": "Mackie ProFX16v2", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 400, "outbound_shipping": 45, "diagnostic_reserve": 110},
    {"query": "Universal Audio Apollo Solo USB", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 500, "outbound_shipping": 18, "diagnostic_reserve": 160},
    {"query": "ADAM T7V", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 300, "outbound_shipping": 30, "diagnostic_reserve": 90},
    {"query": "IK Multimedia iLoud MTM", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 300, "outbound_shipping": 22, "diagnostic_reserve": 100},
    {"query": "Apogee Duet 2", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 300, "outbound_shipping": 18, "diagnostic_reserve": 100},
    {"query": "Boss RC-20XL", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 220, "outbound_shipping": 14, "diagnostic_reserve": 90},
    {"query": "Korg DDM-110", "product_type": "keyboards-and-synths", "ebay_category_id": "38069", "price_max": 180, "outbound_shipping": 18, "diagnostic_reserve": 70},
    {"query": "Boss DR-550", "product_type": "keyboards-and-synths", "ebay_category_id": "38069", "price_max": 180, "outbound_shipping": 18, "diagnostic_reserve": 70},
    {"query": "Korg M3R", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 250, "outbound_shipping": 20, "diagnostic_reserve": 80},
    {"query": "Roland JV-1080", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 350, "outbound_shipping": 24, "diagnostic_reserve": 90},
    {"query": "Roland U-20", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 300, "outbound_shipping": 55, "diagnostic_reserve": 110},
    {"query": "PAiA FatMan", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 300, "outbound_shipping": 24, "diagnostic_reserve": 80},
    {"query": "Alesis M1 Active MKII", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 250, "outbound_shipping": 38, "diagnostic_reserve": 90},
]

# Discovery by seller-observed symptom. These queries intentionally avoid root
# cause terms such as "capacitor" so the bot can surface repair opportunities
# before a seller or competing buyer has diagnosed them.
REPAIR_HUNTER_TARGETS = [
    {"query": "audio interface no power", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 450, "outbound_shipping": 18, "repair_hunter": True},
    {"query": "audio interface broken usb", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 450, "outbound_shipping": 18, "repair_hunter": True},
    {"query": "studio monitor no power", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 400, "outbound_shipping": 35, "repair_hunter": True},
    {"query": "studio monitor no sound", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 400, "outbound_shipping": 35, "repair_hunter": True},
    {"query": "mixer dead channel", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 450, "outbound_shipping": 45, "repair_hunter": True},
    {"query": "mixer no power", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 450, "outbound_shipping": 45, "repair_hunter": True},
    {"query": "synthesizer no power", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 500, "outbound_shipping": 55, "repair_hunter": True},
    {"query": "synthesizer powers on no sound", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 500, "outbound_shipping": 55, "repair_hunter": True},
    {"query": "synthesizer broken encoder", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 500, "outbound_shipping": 55, "repair_hunter": True},
    {"query": "drum machine buttons not working", "product_type": "keyboards-and-synths", "ebay_category_id": "38069", "price_max": 450, "outbound_shipping": 24, "repair_hunter": True},
    {"query": "sampler no power", "product_type": "keyboards-and-synths", "ebay_category_id": "38069", "price_max": 500, "outbound_shipping": 28, "repair_hunter": True},
    {"query": "MIDI controller broken USB", "product_type": "keyboards-and-synths", "ebay_category_id": "38072", "price_max": 250, "outbound_shipping": 30, "repair_hunter": True},
    {"query": "DJ controller no power", "product_type": "dj-and-lighting", "ebay_category_id": "48458", "price_max": 500, "outbound_shipping": 35, "repair_hunter": True},
    {"query": "DJ controller broken USB", "product_type": "dj-and-lighting", "ebay_category_id": "48458", "price_max": 500, "outbound_shipping": 35, "repair_hunter": True},
    {"query": "turntable not spinning", "product_type": "dj-and-lighting", "ebay_category_id": "48647", "price_max": 450, "outbound_shipping": 45, "repair_hunter": True},
    {"query": "guitar amp no power", "product_type": "amps", "ebay_category_id": "38072", "price_max": 500, "outbound_shipping": 55, "repair_hunter": True},
    {"query": "rack effects no sound", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 400, "outbound_shipping": 24, "repair_hunter": True},
    {"query": "multi effects pedal no power", "product_type": "effects-and-pedals", "ebay_category_id": "41415", "price_max": 350, "outbound_shipping": 18, "repair_hunter": True},
    {"query": "synthesizer for parts", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 550, "outbound_shipping": 55, "repair_hunter": True},
    {"query": "sampler broken", "product_type": "keyboards-and-synths", "ebay_category_id": "38070", "price_max": 550, "outbound_shipping": 28, "repair_hunter": True},
    {"query": "drum machine not working", "product_type": "keyboards-and-synths", "ebay_category_id": "38069", "price_max": 500, "outbound_shipping": 24, "repair_hunter": True},
    {"query": "recorder shuts off", "product_type": "pro-audio", "ebay_category_id": "15199", "price_max": 500, "outbound_shipping": 24, "repair_hunter": True},
    {"query": "mixer bad fader", "product_type": "pro-audio", "ebay_category_id": "4785", "price_max": 500, "outbound_shipping": 45, "repair_hunter": True},
    {"query": "DJ controller for parts", "product_type": "dj-and-lighting", "ebay_category_id": "182111", "price_max": 600, "outbound_shipping": 42, "repair_hunter": True},
    {"query": "audio interface intermittent", "product_type": "pro-audio", "ebay_category_id": "123445", "price_max": 500, "outbound_shipping": 18, "repair_hunter": True},
    {"query": "studio monitor intermittent", "product_type": "pro-audio", "ebay_category_id": "47091", "price_max": 450, "outbound_shipping": 35, "repair_hunter": True},
]
TARGETS.extend(REPAIR_HUNTER_TARGETS)
# Entries before this index are broad discovery queries. Deep scans apply
# lowest-price ordering and extra pages only to the exact-model watchlist after
# this point, avoiding pages of mounts, accessories, and unrelated "monitor"
# products.
BROAD_TARGET_COUNT = 19

# Vague seller-language searches target cleanouts and poorly identified gear.
# Product resolution and all normal entity/evidence gates still run afterward.
MISLISTING_HUNTER_TARGETS = [
    {"query": "old synthesizer", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 650, "outbound_shipping": 55, "discovery_hunter": True, "search_strategy": "vague", "scan_lane": "mislisting"},
    {"query": "analog keyboard", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 650, "outbound_shipping": 55, "discovery_hunter": True, "search_strategy": "vague", "scan_lane": "mislisting"},
    {"query": "studio equipment", "product_type": "pro-audio", "ebay_category_id": "619", "price_max": 650, "outbound_shipping": 35, "discovery_hunter": True, "search_strategy": "vague", "scan_lane": "mislisting"},
    {"query": "recording equipment", "product_type": "pro-audio", "ebay_category_id": "619", "price_max": 650, "outbound_shipping": 35, "discovery_hunter": True, "search_strategy": "vague", "scan_lane": "mislisting"},
    {"query": "audio gear lot", "product_type": "pro-audio", "ebay_category_id": "619", "price_max": 700, "outbound_shipping": 40, "discovery_hunter": True, "search_strategy": "vague", "scan_lane": "mislisting"},
    {"query": "studio cleanout", "product_type": "pro-audio", "ebay_category_id": "619", "price_max": 700, "outbound_shipping": 40, "discovery_hunter": True, "search_strategy": "vague", "scan_lane": "mislisting"},
    {"query": "untested synthesizer", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 650, "outbound_shipping": 55, "discovery_hunter": True, "search_strategy": "vague", "scan_lane": "mislisting"},
    {"query": "keyboard equipment", "product_type": "keyboards-and-synths", "ebay_category_id": "38071", "price_max": 650, "outbound_shipping": 55, "discovery_hunter": True, "search_strategy": "vague", "scan_lane": "mislisting"},
    {"query": "DJ equipment", "product_type": "dj-and-lighting", "ebay_category_id": "619", "price_max": 700, "outbound_shipping": 42, "discovery_hunter": True, "search_strategy": "vague", "scan_lane": "mislisting"},
]

SEARCH_ALIAS_OVERRIDES = {
    "Elektron Analog Four MKII": ("Analog4 MKII", "A4 MKII", "A4 MK2"),
    "Universal Audio Apollo Twin": ("UA Apollo Twin", "UAD Apollo Twin"),
    "Universal Audio Apollo x8": ("UA Apollo x8", "UAD Apollo x8"),
    "Roland SP-404MKII": ("SP404 MK2", "SP 404 MKII"),
    "Roland MV-8000": ("MV8000", "Roland MV 8000"),
    "Pioneer CDJ-2000NXS2": ("CDJ2000 NXS2", "CDJ 2000 Nexus 2"),
}
ALIASES_PER_TARGET = int(os.getenv("ALIASES_PER_TARGET", "3"))
_ALIAS_BASE_TARGETS = [
    target for target in TARGETS[BROAD_TARGET_COUNT:]
    if not target.get("repair_hunter")
]
MISLISTING_ALIAS_TARGETS = build_alias_targets(
    _ALIAS_BASE_TARGETS,
    overrides=SEARCH_ALIAS_OVERRIDES,
    aliases_per_target=ALIASES_PER_TARGET,
)
TARGETS.extend(MISLISTING_HUNTER_TARGETS)
TARGETS.extend(MISLISTING_ALIAS_TARGETS)

# Fast lane: compact, liquid, high-value exact models that justify frequent API
# checks. Broad queries and long-tail models remain in the discovery lane.
FAST_TARGET_QUERIES = {
    "ADAM A7X", "ADAM A5X", "Genelec 8030", "Neumann KH 120",
    "Universal Audio Apollo Twin", "Audient iD22", "Audient iD44",
    "RME Fireface UCX", "RME Babyface Pro", "RME Babyface Pro FS",
    "Focusrite Scarlett 18i20 3rd Gen", "Behringer XR18", "Tascam Model 12",
    "Soundcraft Ui24R", "Behringer X32 Rack", "Empirical Labs Distressor EL8",
    "Focusrite ISA One", "dbx 160A", "Warm Audio WA76",
    "Roland SP-404MKII", "Roland SP-404SX", "Roland TR-8S", "Roland MC-707",
    "Akai MPC Live II", "Akai MPC One", "Akai MPC One Plus", "Akai Force",
    "Elektron Digitakt", "Elektron Digitakt II", "Elektron Digitone",
    "Elektron Syntakt", "Elektron Octatrack", "Elektron Analog Four MKII",
    "Novation Peak", "ASM Hydrasynth Desktop", "Arturia MicroFreak",
    "Arturia MiniFreak", "Teenage Engineering OP-1", "Teenage Engineering OP-1 Field",
    "Synthstrom Deluge", "Dirtywave M8", "Ableton Push 2",
    "Line 6 HX Stomp", "Line 6 HX Stomp XL", "Line 6 Helix Floor",
    "Neural DSP Quad Cortex", "Fractal Audio FM3", "Eventide H9",
    "Strymon BigSky", "Hologram Microcosm", "Pioneer CDJ-2000NXS2",
    "Pioneer XDJ-RX2", "Allen Heath Xone 92", "Technics SL-1200",
    "Sound Devices MixPre-6 II", "Zoom F6", "Yamaha NS-10M",
}
# Commodity pedals consistently produced zero post-fee opportunities in the
# measured scan. Keep their historical definitions in config, but do not spend
# API calls on them unless this exclusion is deliberately changed.
DISABLED_LOW_VALUE_TARGETS = {
    "Boss BD-2", "Boss GE-7", "Boss DD-7", "Boss RV-6", "Boss RC-5",
    "MXR Carbon Copy M169", "DigiTech Drop", "Keeley Compressor Plus",
    "Boss RC-20XL", "Line 6 DL4",
}
DISCOVERY_PASS_INTERVAL = int(os.getenv("DISCOVERY_PASS_INTERVAL", "12"))
REPAIR_PASS_INTERVAL = int(os.getenv("REPAIR_PASS_INTERVAL", "4"))
MISLISTING_PASS_INTERVAL = int(os.getenv("MISLISTING_PASS_INTERVAL", "8"))

# Avoid default scans whose expected outbound freight exceeds the practical
# mail-order limit. Raise explicitly if local pickup or commercial rates apply.
MAX_TARGET_OUTBOUND_SHIPPING = float(
    os.getenv("MAX_TARGET_OUTBOUND_SHIPPING", "75")
)

# Editable skill/category preferences used only to rank economically valid
# repair opportunities. They never override margin or repairability gates.
SKILLS_FILE = os.getenv(
    "SKILLS_FILE", os.path.join(os.path.dirname(__file__), "skills.json")
)

# Broad discovery stays focused on repair candidates. Exact-model searches also
# include healthy inventory so unusually cheap working units are not missed.
REPAIR_SEARCH_CONDITIONS = ("non-functioning", "poor", "fair", "good")
WORKING_SEARCH_CONDITIONS = ("very-good", "excellent")
WATCH_CONDITIONS = REPAIR_SEARCH_CONDITIONS + WORKING_SEARCH_CONDITIONS

# Conditions to use for the RESALE comp (what it's worth WORKING). A band of
# realistic sellable conditions — excludes "mint" (aspirational, skews high) and
# the broken end we buy at, and gives more comps than a single condition.
RESALE_COMP_CONDITIONS = ("good", "very-good", "excellent")

# --- Thresholds -----------------------------------------------------------

MARGIN_THRESHOLD_PCT = 40.0     # start strict; loosen as repair estimates improve
LIKELY_MARGIN_THRESHOLD_PCT = float(
    os.getenv("LIKELY_MARGIN_THRESHOLD_PCT", "25.0")
)
STRONG_EVIDENCE_SCORE = float(os.getenv("STRONG_EVIDENCE_SCORE", "72.0"))
LIKELY_EVIDENCE_SCORE = float(os.getenv("LIKELY_EVIDENCE_SCORE", "55.0"))
STRONG_MIN_PROFIT = float(os.getenv("STRONG_MIN_PROFIT", "50.0"))
LIKELY_MIN_PROFIT = float(os.getenv("LIKELY_MIN_PROFIT", "30.0"))
OFFER_MAX_REQUIRED_DISCOUNT_PCT = float(
    os.getenv("OFFER_MAX_REQUIRED_DISCOUNT_PCT", "15.0")
)
AGGRESSIVE_OFFER_MAX_REQUIRED_DISCOUNT_PCT = float(
    os.getenv("AGGRESSIVE_OFFER_MAX_REQUIRED_DISCOUNT_PCT", "25.0")
)
# Even when expected value is attractive, an automatic buy must retain most of
# the cash at risk under the conservative resale scenario.
MAX_DOWNSIDE_LOSS_PCT = float(os.getenv("MAX_DOWNSIDE_LOSS_PCT", "25.0"))
MAX_ASKING_PRICE = 400          # synths/amps need headroom vs pedals
POLL_INTERVAL_SEC = 300         # 5 min
MAX_PAGES = 5                   # pages per (target, condition) per poll

# --- Confidence and evidence gating ---------------------------------------
# Genuine sold transactions are one valid valuation basis when an endpoint or
# licensed source supplies them. They are optional and never gate action tiers.
MIN_SOLD_COMPS_FOR_VALUATION = 3
MIN_MATCH_SCORE = 85.0          # rapidfuzz score (0-100) for an "exact/high" match
MIN_GUIDE_MATCH_FLOOR = 70.0    # below this, treat as no usable guide match
# A margin this high is almost always a model mismatch (accessory/wrong model
# matched to a pricey unit) -> route to review for a human glance, not auto-deal.
MARGIN_SUSPICIOUS_PCT = 200.0

# --- Valuation cross-check ------------------------------------------------
# Any available sold median is sanity-checked against the product's own
# estimated-value band and optional secondary market data. A median far above
# the high estimate is treated as a likely model-match false positive.
ESTIMATED_VALUE_MAX_RATIO = 1.75   # median > high * ratio => implausible
# Two sources "agree" when they're within this fraction of their mean.
SOURCE_AGREEMENT_PCT = 0.30
# How much to weight eBay vs Reverb when blending the final resale estimate.
EBAY_BLEND_WEIGHT = 0.5

# --- LLM fault classifier (Gemini Flash) ----------------------------------
# Classifies faults from free-text descriptions; costs still come from your
# table in repair_costs.py. Falls back to the keyword engine when disabled or
# on any API error. Cache keys include description, model, and prompt version.
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
LLM_FAULTS_ENABLED = bool(GEMINI_API_KEY) and os.getenv("LLM_FAULTS_ENABLED", "1") != "0"
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")  # 15 RPM / 500 RPD on this tier
GEMINI_PROMPT_VERSION = os.getenv("GEMINI_PROMPT_VERSION", "2026-08-10-target-identity-v4")
DECISION_POLICY_VERSION = os.getenv(
    "DECISION_POLICY_VERSION", "2026-08-10-acquisition-identity-v1"
)
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_TIMEOUT_SEC = 20.0
GEMINI_IMAGE_TIMEOUT_SEC = float(os.getenv("GEMINI_IMAGE_TIMEOUT_SEC", "8"))
GEMINI_MAX_IMAGE_BYTES = int(os.getenv("GEMINI_MAX_IMAGE_BYTES", "4000000"))
GEMINI_IMAGE_ALLOWED_HOST_SUFFIXES = tuple(
    value.strip().casefold()
    for value in os.getenv(
        "GEMINI_IMAGE_ALLOWED_HOST_SUFFIXES",
        "reverb.com,ebayimg.com,ebaystatic.com",
    ).split(",")
    if value.strip()
)
GEMINI_MIN_DESC_CHARS = 25      # skip the API for near-empty descriptions
LLM_REPAIR_DEEP_MAX_ASK_TO_FAST_RATIO = float(
    os.getenv("LLM_REPAIR_DEEP_MAX_ASK_TO_FAST_RATIO", "0.85")
)
LLM_REPAIR_DEEP_UNTESTED_MAX_RATIO = float(
    os.getenv("LLM_REPAIR_DEEP_UNTESTED_MAX_RATIO", "0.55")
)
GEMINI_MAX_RETRIES = 3          # retry transient 429/503 before falling back
GEMINI_RETRY_BACKOFF_SEC = 2.0
# Flash Lite's current free-tier limit is 15 requests/minute. Keep a small
# buffer so long scans do not burst into avoidable 429s.
GEMINI_MIN_REQUEST_INTERVAL_SEC = float(
    os.getenv("GEMINI_MIN_REQUEST_INTERVAL_SEC", "5.0")
)
GEMINI_QUOTA_COOLDOWN_SEC = float(
    os.getenv("GEMINI_QUOTA_COOLDOWN_SEC", "300")
)

# --- eBay sold-comp scraper (legacy, off) ---------------------------------
# eBay blocks server-side scraping and official sold data needs the gated
# Marketplace Insights API. This legacy scraper therefore remains disabled.
EBAY_ENABLED = False
EBAY_SOLD_MAX_RESULTS = 60
EBAY_MIN_REQUEST_INTERVAL_SEC = 2.0
EBAY_CIRCUIT_BREAKER_THRESHOLD = 3

# --- eBay Browse API as a DEAL SOURCE -------------------------------------
# Pull live eBay listings (broken/used gear) and value them against canonical
# Reverb product data and conservative active-market fallbacks.
# A pasted token works temporarily; Production app
# credentials let the client mint and renew Browse tokens automatically.
EBAY_TOKEN = os.getenv("EBAY_TOKEN", "")
# EBAY_ID is accepted as an alias for the App ID name shown in eBay's portal.
EBAY_CLIENT_ID = os.getenv("EBAY_CLIENT_ID") or os.getenv("EBAY_ID", "")
EBAY_CLIENT_SECRET = os.getenv("EBAY_CLIENT_SECRET", "")
EBAY_REFRESH_TOKEN = os.getenv("EBAY_REFRESH_TOKEN", "")
EBAY_SOURCE_ENABLED = bool(
    EBAY_TOKEN or (EBAY_CLIENT_ID and EBAY_CLIENT_SECRET)
) and os.getenv("EBAY_SOURCE_ENABLED", "1") != "0"
EBAY_API_BASE = "https://api.ebay.com"
EBAY_MARKETPLACE = os.getenv("EBAY_MARKETPLACE", "EBAY_US")
# Root category 619 is "Musical Instruments & Gear". Applying it at search
# time prevents generic terms such as "mixer" from returning kitchen products.
EBAY_ROOT_CATEGORY_ID = os.getenv("EBAY_ROOT_CATEGORY_ID", "619")
BUYER_COUNTRY_CODE = os.getenv("BUYER_COUNTRY_CODE", "US").upper()
ALLOW_INTERNATIONAL = os.getenv("ALLOW_INTERNATIONAL", "0") == "1"
# conditionIds: 7000=for parts/not working, 3000=used (the flip targets).
EBAY_CONDITION_IDS = os.getenv("EBAY_CONDITION_IDS", "3000|7000")
EBAY_SOURCE_MAX_RESULTS = 50          # per query per pass
EBAY_BROWSE_TIMEOUT_SEC = 25.0

# Optional standards-based public-web sources. Copy web_sources.example.json to
# web_sources.json and enable only sites whose terms/robots permit monitoring.
WEB_SOURCES_FILE = os.getenv("WEB_SOURCES_FILE", "web_sources.json")
WEB_SOURCE_TIMEOUT_SEC = float(os.getenv("WEB_SOURCE_TIMEOUT_SEC", "20"))
WEB_SOURCE_MAX_RESULTS = int(os.getenv("WEB_SOURCE_MAX_RESULTS", "20"))

# eBay price cross-check: query active eBay asks by the matched model and use
# them to sanity-check the Reverb resale. Asking prices skew high, so if the
# Reverb sold comp sits far ABOVE current eBay asks, the match is likely wrong.
EBAY_PRICECHECK_ENABLED = (
    EBAY_SOURCE_ENABLED
    and os.getenv("EBAY_PRICECHECK_ENABLED", "1") != "0"
)
EBAY_PRICECHECK_MIN_N = 3              # need a few active listings to trust it
EBAY_ASKING_PLAUSIBILITY_RATIO = 1.6  # reverb resale > eBay ask * this => suspect
EBAY_ASKING_FALLBACK_ENABLED = os.getenv("EBAY_ASKING_FALLBACK_ENABLED", "1") != "0"
EBAY_ASKING_FALLBACK_DISCOUNT = 0.80
EBAY_ASKING_FALLBACK_MIN_N = 5
# Valuation is expressed as patient market, competitive fast-sale, and forced
# liquidation values. Purchase decisions always use fast-sale value.
REVERB_MARKET_VALUE_ASK_RATIO = float(
    os.getenv("REVERB_MARKET_VALUE_ASK_RATIO", "0.92")
)
EBAY_MARKET_VALUE_ASK_RATIO = float(
    os.getenv("EBAY_MARKET_VALUE_ASK_RATIO", "0.90")
)
RETAIL_USED_MARKET_VALUE_ASK_RATIO = float(
    os.getenv("RETAIL_USED_MARKET_VALUE_ASK_RATIO", "0.78")
)
DOWNSIDE_VALUE_RATIO = float(os.getenv("DOWNSIDE_VALUE_RATIO", "0.85"))
# Active asks can establish a plausible market reference, but not a reliable
# liquidation price. With no transaction-level sold sample, apply explicit
# additional haircuts after all market/advisor cross-checks have run.
ACTIVE_ONLY_FAST_SALE_RATIO = float(
    os.getenv("ACTIVE_ONLY_FAST_SALE_RATIO", "0.90")
)
ACTIVE_ONLY_LIQUIDATION_RATIO = float(
    os.getenv("ACTIVE_ONLY_LIQUIDATION_RATIO", "0.90")
)
GUIDE_ONLY_FAST_SALE_RATIO = float(
    os.getenv("GUIDE_ONLY_FAST_SALE_RATIO", "0.85")
)
RETAIL_USED_MAX_AGE_DAYS = int(os.getenv("RETAIL_USED_MAX_AGE_DAYS", "45"))
# Dated manual facts are used only where a retailer blocks automated search.
# They expire automatically and are discounted for dealer warranty/returns and
# asking-price bias. This is supporting evidence, never a sold comp.
RETAIL_USED_CROSSCHECKS = {
    "Pioneer CDJ-2000NXS2": {
        "source": "Guitar Center Used",
        "asking_price": 1579.99,
        "observed_at": "2026-08-09",
        "url": "https://www.guitarcenter.com/Used/Pioneer-DJ/Used-Pioneer-DJ-CDJ2000-Nxs2-DJ-Controller-121973640.gc",
    },
}
EBAY_REQUIRE_SPECIFIC_FAULT = os.getenv(
    "EBAY_REQUIRE_SPECIFIC_FAULT", "1"
) != "0"
# A nonfunctioning unit with no described symptom cannot be costed. This applies
# to both marketplaces; the legacy eBay setting remains as an env-compatible alias.
REQUIRE_SPECIFIC_FAULT = os.getenv(
    "REQUIRE_SPECIFIC_FAULT",
    "1" if EBAY_REQUIRE_SPECIFIC_FAULT else "0",
) != "0"

# --- Reverb fees (VERIFY current values at build time) ---------------------

SELLING_FEE_PCT = 0.05
PAYMENT_FEE_PCT = 0.0319
PAYMENT_FEE_FLAT = 0.49
# Most studio/electronic gear falls under eBay's general category rate rather
# than the lower Guitars & Basses exception. eBay also assesses the percentage
# on buyer tax, so use an estimated tax factor for conservative exit math.
EBAY_FINAL_VALUE_FEE_PCT = float(os.getenv("EBAY_FINAL_VALUE_FEE_PCT", "0.136"))
EBAY_FINAL_VALUE_FEE_FLAT = float(os.getenv("EBAY_FINAL_VALUE_FEE_FLAT", "0.40"))
ESTIMATED_BUYER_TAX_PCT = float(os.getenv("ESTIMATED_BUYER_TAX_PCT", "0.085"))
SWEETWATER_GEAR_EXCHANGE_FEE_PCT = 0.075
DEFAULT_RESALE_CHANNEL = os.getenv("DEFAULT_RESALE_CHANNEL", "ebay").lower()
# Local classified exits avoid marketplace fees and freight but generally need
# a lower price to move. The fixed cost covers fuel/time for two meetups.
LOCAL_RESALE_DISCOUNT = float(os.getenv("LOCAL_RESALE_DISCOUNT", "0.85"))
LOCAL_TRANSACTION_COST = float(os.getenv("LOCAL_TRANSACTION_COST", "20"))
PURCHASE_TAX_PCT = float(os.getenv("PURCHASE_TAX_PCT", "0.10"))
DEFAULT_SHIPPING_COST = 15.0    # used when buyer-shipping unknown
# Outbound resale shipping varies a lot by weight — amps/synths are heavy, and a
# flat $15 would badly overstate their margins.
SHIPPING_BY_TYPE = {
    "effects-and-pedals": 12.0,
    "keyboards-and-synths": 45.0,
    "amps": 60.0,
    "pro-audio": 30.0,
    "dj-and-lighting": 50.0,   # turntables are heavy/awkward
}
# Heavy gear gets hit by shipping BOTH ways (inbound to acquire + outbound to
# resell). When shipping exceeds this fraction of resale, flag it as a drag.
SHIPPING_DRAG_RATIO = 0.30
# Fixed transaction charges matter disproportionately on low-profit items.
# Flag when the flat charge exceeds this share of expected net profit, then
# apply at most the configured number of points as a ranking penalty.
MAX_FLAT_FEE_PROFIT_PCT = float(
    os.getenv("MAX_FLAT_FEE_PROFIT_PCT", "0.02")
)
FEE_DRAG_MAX_RANK_PENALTY = float(
    os.getenv("FEE_DRAG_MAX_RANK_PENALTY", "8.0")
)

# --- Client politeness ----------------------------------------------------

MIN_REQUEST_INTERVAL_SEC = 1.0  # minimum gap between Reverb API calls
MAX_RETRIES = 3
RETRY_BACKOFF_BASE_SEC = 2.0

# --- Storage --------------------------------------------------------------

DB_PATH = os.getenv("DB_PATH", "deals.db")
