"""Repair / fault estimation — THE EDGE.

Reads a listing's title + description, identifies *what is broken*, and estimates
a realistic parts+time repair cost per fault. Encoded by hand; refine the costs
from real flip outcomes (see store.flips).

Public API:
  assess_repair(product_type, condition, listing) -> RepairEstimate   (rich)
  estimate_repair(product_type, condition, listing) -> float          (cost only)
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field, replace
from typing import Optional

# --- baselines -------------------------------------------------------------

# Used when the condition says "broken" but no specific fault is named — an
# "unknown fault" reserve. Specific detected faults override this.
UNKNOWN_FAULT_BASELINE: dict[tuple[str, str], float] = {
    ("effects-and-pedals", "non-functioning"): 30.0,
    ("effects-and-pedals", "poor"): 18.0,
    ("effects-and-pedals", "fair"): 8.0,
    ("effects-and-pedals", "good"): 0.0,
    ("keyboards-and-synths", "non-functioning"): 70.0,
    ("keyboards-and-synths", "poor"): 40.0,
    ("keyboards-and-synths", "fair"): 20.0,
    ("keyboards-and-synths", "good"): 0.0,
    ("amps", "non-functioning"): 80.0,
    ("amps", "poor"): 45.0,
    ("amps", "fair"): 20.0,
    ("amps", "good"): 0.0,
    ("pro-audio", "non-functioning"): 50.0,
    ("pro-audio", "poor"): 25.0,
    ("pro-audio", "fair"): 12.0,
    ("pro-audio", "good"): 0.0,
    ("dj-and-lighting", "non-functioning"): 45.0,
    ("dj-and-lighting", "poor"): 25.0,
    ("dj-and-lighting", "fair"): 12.0,
    ("dj-and-lighting", "good"): 0.0,
}
DEFAULT_REPAIR = 40.0          # category/condition not in the table
PEDAL_REPAIR_CAP = 90.0        # a full pedal refurb rarely exceeds this
OTHER_REPAIR_CAP = 250.0       # synths/tape units can run higher

# Floors so a clearly-broken unit is never costed at ~$0 when no fault is named.
BROKEN_FLOORS = {"non-functioning": 20.0, "poor": 10.0}

# These are symptoms rather than root causes. Keep the category's unknown-cause
# reserve unless the listing also names a concrete fault such as a fuse or jack.
_SYMPTOM_ONLY_FAULTS = {
    "no_power", "no_audio", "intermittent", "blown", "digital_dsp", "other"
}

# Seller language is evidence about symptoms, not a board diagnosis. These
# distributions keep that uncertainty explicit until bench measurements exist.
_SYMPTOM_FAULT_DISTRIBUTIONS: dict[str, tuple[tuple[str, float], ...]] = {
    "no_power": (
        ("external supply / cable", 0.20),
        ("DC jack / cracked solder", 0.25),
        ("fuse / protection component", 0.10),
        ("power rail / regulator", 0.30),
        ("digital mainboard", 0.10),
        ("other", 0.05),
    ),
    "no_audio": (
        ("jack / contact / relay", 0.30),
        ("analog signal path", 0.30),
        ("power rail", 0.15),
        ("codec / converter IC", 0.15),
        ("digital mainboard", 0.10),
    ),
    "intermittent": (
        ("connector / cracked solder", 0.35),
        ("dirty control / contact", 0.25),
        ("thermal power fault", 0.20),
        ("analog component", 0.15),
        ("digital mainboard", 0.05),
    ),
    "blown": (
        ("power component / capacitor", 0.35),
        ("fuse / protection component", 0.15),
        ("output device / driver", 0.25),
        ("damaged PCB", 0.15),
        ("other", 0.10),
    ),
    "digital_dsp": (
        ("storage / firmware", 0.20),
        ("power rail / reset circuit", 0.25),
        ("board connector", 0.10),
        ("memory / clock", 0.15),
        ("BGA / custom main IC", 0.25),
        ("other", 0.05),
    ),
    "other": (("unknown board fault", 1.0),),
}

_STANDARD_PART_FAULTS = {
    "power_supply", "fuse", "scratchy_pot", "footswitch", "jack", "button",
    "pad_contacts", "backup_battery", "solder_joint", "board_connector",
    "capacitor_psu", "power_rail", "regulator", "relay", "tube", "usb_port",
    "encoder", "fader", "hard_drive", "key_contacts", "fan", "motor",
    "cartridge_stylus", "missing_parts",
}
_PROPRIETARY_PART_FAULTS = {
    "display", "speaker", "touchscreen", "voice_chip", "digital_dsp",
    "codec_ic", "bga_main_ic", "obsolete_ic", "keybed",
}

# A repairability score is the estimated chance that the described fault has a
# bounded, serviceable path for a capable board-level hobbyist. It is not a
# diagnosis probability and intentionally penalizes symptom-only descriptions.
_REPAIRABILITY_BY_FAULT = {
    "power_supply": (0.95, "external power"),
    "fuse": (0.90, "protection component"),
    "scratchy_pot": (0.92, "controls/contacts"),
    "footswitch": (0.92, "controls/contacts"),
    "jack": (0.90, "connector"),
    "button": (0.88, "controls/contacts"),
    "pad_contacts": (0.88, "controls/contacts"),
    "backup_battery": (0.92, "battery/service item"),
    "solder_joint": (0.88, "interconnect/solder"),
    "board_connector": (0.85, "interconnect/solder"),
    "capacitor_psu": (0.80, "power rail/discrete"),
    "power_rail": (0.72, "power rail/discrete"),
    "regulator": (0.75, "power rail/discrete"),
    "relay": (0.78, "discrete signal path"),
    "tube": (0.88, "service item"),
    "usb_port": (0.78, "connector/SMD"),
    "encoder": (0.78, "controls/contacts"),
    "fader": (0.78, "controls/contacts"),
    "hard_drive": (0.82, "replaceable storage"),
    "key_contacts": (0.82, "controls/contacts"),
    "keybed": (0.72, "mechanical"),
    "foam_surround": (0.82, "mechanical"),
    "fan": (0.88, "service item"),
    "channel_fault": (0.55, "analog signal path"),
    "no_audio": (0.40, "symptom only"),
    "no_power": (0.35, "symptom only"),
    "intermittent": (0.45, "symptom only"),
    "blown": (0.45, "symptom only"),
    "display": (0.45, "display assembly"),
    "speaker": (0.55, "driver replacement"),
    "touchscreen": (0.35, "display assembly"),
    "battery_corrosion": (0.25, "corrosion/board"),
    "voice_chip": (0.25, "custom IC"),
    "digital_dsp": (0.15, "digital mainboard symptom"),
    "codec_ic": (0.18, "fine-pitch IC"),
    "bga_main_ic": (0.04, "BGA/custom main IC"),
    "obsolete_ic": (0.03, "obsolete/custom IC"),
    "pcb_damage": (0.08, "physical PCB damage"),
    "water_damage": (0.05, "liquid damage"),
}

# Difficulty ordering (worst wins when several faults are present).
_DIFFICULTY_RANK = {"easy": 1, "moderate": 2, "hard": 3, "uneconomic": 4}
_LABOR_HOURS_BY_DIFFICULTY = {
    "easy": 0.75,
    "moderate": 2.0,
    "hard": 4.5,
    "uneconomic": 8.0,
}
_LOW_SALVAGE_FAULTS = {
    "water_damage", "pcb_damage", "bga_main_ic", "obsolete_ic", "voice_chip",
}
_MEDIUM_SALVAGE_FAULTS = {
    "digital_dsp", "codec_ic", "touchscreen", "display", "speaker",
    "battery_corrosion",
}


@dataclass(frozen=True)
class Fault:
    name: str
    label: str
    cost: float
    difficulty: str
    patterns: tuple[str, ...]


# Ordered, hand-tuned for guitar pedals / audio effects (current targets).
# Costs are parts + modest bench time for a DIY/hobbyist repairer.
FAULTS: tuple[Fault, ...] = (
    Fault("no_power", "No power / dead", 18.0, "easy",
          ("no power", "won't power", "wont power", "does not power on",
           "doesn't power on", "not powering", "no led",
           "won't turn on", "wont turn on", "doesn't turn on", "does not turn on",
           "is dead", "completely dead", "totally dead", "dead unit", "unit is dead",
           "won't light", "wont light", "not lighting", "no light",
           "doesn't light", "not lighting up")),
    Fault("no_audio", "No sound / no output", 30.0, "moderate",
          ("no sound", "no output", "no signal", "no audio", "not passing signal",
           "signal doesn't pass", "doesn't pass signal", "does not pass signal",
           "not pass signal", "no volume")),
    Fault("intermittent", "Intermittent / cuts out", 25.0, "moderate",
          ("intermittent", "cuts out", "cutting out", "cuts in and out",
           "comes and goes", "flickers", "drops out", "volume drop")),
    Fault("scratchy_pot", "Scratchy / noisy pot or slider", 12.0, "easy",
          ("scratchy", "crackle", "crackly", "noisy pot", "scratchy pot",
           "dirty pot", "pot is dirty", "pots are dirty", "pot crackles",
           "scratchy slider", "noisy slider", "scratchy fader", "noisy fader",
           "sliders are scratchy")),
    Fault("footswitch", "Footswitch fault", 12.0, "easy",
          ("footswitch", "foot switch", "stomp switch", "bypass switch",
           "switch is broken", "switch broken", "switch doesn't")),
    Fault("jack", "Jack fault", 12.0, "easy",
          ("broken jack", "input jack", "output jack", "loose jack", "jack is",
           "broken input", "broken output", "jack broken")),
    Fault("usb_port", "USB port / connection fault", 25.0, "moderate",
          ("broken usb port", "damaged usb port", "loose usb port", "bad usb port",
           "usb port broken", "usb port damaged", "usb connector broken",
           "usb connector damaged", "usb port is broken", "usb port is damaged",
           "usb port is physically broken",
           "usb disconnects", "intermittent usb")),
    Fault("pad_contacts", "Unresponsive / double-triggering pads", 15.0, "easy",
          ("unresponsive pad", "unresponsive pads", "dead pad", "dead pads",
           "pad not working", "pads not working", "pad doesn't work",
           "pads don't work", "double triggering pad", "double triggering pads",
           "pad double triggers", "pad sensitivity issue")),
    Fault("encoder", "Encoder fault", 18.0, "moderate",
          ("broken encoder", "bad encoder", "encoder skips", "encoder jumps",
           "jumping encoder", "stuck encoder", "encoder is stuck",
           "encoder not working", "encoder doesn't work")),
    Fault("button", "Button / tact-switch fault", 15.0, "easy",
          ("broken button", "button not working", "buttons not working",
           "button doesn't work", "buttons don't work", "unresponsive button",
           "unresponsive buttons", "sticky button", "stuck button")),
    Fault("fader", "Broken / dead fader", 20.0, "moderate",
          ("broken fader", "dead fader", "fader not working", "faders not working",
           "fader doesn't work", "fader is broken", "missing fader")),
    Fault("power_supply", "Missing / failed external power supply", 25.0, "easy",
          ("missing power supply", "no power supply", "needs power supply",
           "needs a power supply", "power supply failed", "bad power supply",
           "missing ac adapter", "no ac adapter", "needs ac adapter",
           "missing power cord", "no power cord", "needs power cord")),
    Fault("power_rail", "Power rail / rail short", 45.0, "moderate",
          ("power rail", "voltage rail", "rail is shorted", "shorted rail",
           "short on the rail", "power-rail", "dc-dc converter", "dc dc converter")),
    Fault("regulator", "Voltage regulator / rectifier", 30.0, "moderate",
          ("bad regulator", "failed regulator", "voltage regulator", "linear regulator",
           "switching regulator", "bad rectifier", "failed rectifier", "bridge rectifier")),
    Fault("solder_joint", "Cracked / cold solder joint", 15.0, "easy",
          ("cold solder joint", "cracked solder joint", "bad solder joint",
           "broken solder joint", "needs resolder", "needs re-solder")),
    Fault("board_connector", "Ribbon cable / board connector", 20.0, "easy",
          ("ribbon cable", "loose connector", "board connector", "internal connector",
           "loose internal cable", "disconnected cable")),
    Fault("capacitor_psu", "Power-supply capacitor / recap", 35.0, "moderate",
          ("bad capacitor", "bad capacitors", "failed capacitor", "failed capacitors",
           "bulging capacitor", "bulging capacitors", "blown capacitor",
           "blown capacitors", "needs recap", "needs a recap", "power supply caps",
           "power supply capacitors", "psu capacitors", "psu caps")),
    Fault("channel_fault", "Dead / faulty audio channel", 45.0, "moderate",
          ("dead channel", "channel is dead", "channel not working",
           "channel doesn't work", "one channel out", "channel is out",
           "no audio on channel", "no output on channel", "input not working",
           "preamp not working", "phantom power not working")),
    Fault("fan", "Cooling fan fault", 20.0, "easy",
          ("bad fan", "failed fan", "fan failed", "fan not working",
           "fan doesn't work", "noisy fan", "fan noise", "fan rattles")),
    Fault("relay", "Relay / muting fault", 25.0, "moderate",
          ("bad relay", "failed relay", "relay failed", "relay clicking",
           "protection relay", "speaker relay", "muting relay")),
    Fault("backup_battery", "Memory backup battery", 12.0, "easy",
          ("dead battery", "backup battery", "memory battery", "battery low",
           "battery warning", "replace battery", "needs battery replacement",
           "loses patches", "won't save patches", "wont save patches")),
    Fault("battery_corrosion", "Battery corrosion", 80.0, "hard",
          ("battery corrosion", "corrosion", "corroded", "battery acid",
           "leaked battery", "battery leak")),
    Fault("blown", "Blown / burnt component", 40.0, "moderate",
          ("blown", "burnt", "burned", "fried", "magic smoke", "shorted",
           "short circuit")),
    Fault("display", "Display / LCD fault", 65.0, "hard",
          # Fault-specific only — bare "screen"/"display" match working contexts.
          ("no display", "display dead", "dead display", "blank display", "blank screen",
           "display doesn't", "cracked screen", "screen cracked", "broken screen",
           "screen dead", "screen is out", "no backlight", "dim display", "lcd dead",
           "display fault", "display is out", "missing pixels", "won't display")),
    Fault("hard_drive", "Hard drive / storage failed", 25.0, "easy",
          ("no hard drive", "hard drive went out", "hard drive failed", "needs hard drive",
           "dead hard drive", "hard drive is dead", "needs a hard drive", "missing hard drive",
           "hdd failure", "no hdd", "bad hard drive", "drive failed", "needs a drive")),
    Fault("touchscreen", "Touchscreen / digitizer fault", 120.0, "hard",
          ("touchscreen not working", "touch screen not working",
           "unresponsive touchscreen", "unresponsive touch screen",
           "touchscreen is unresponsive", "touch screen is unresponsive",
           "touchscreen cracked", "touch screen cracked", "bad digitizer",
           "touch input not working")),
    Fault("digital_dsp", "Digital / won't boot", 120.0, "hard",
          ("won't boot", "wont boot", "boot loop", "firmware", "processor",
           "dsp", "won't initialize", "wont initialize", "stuck on")),
    Fault("codec_ic", "Converter / codec IC fault", 110.0, "hard",
          ("codec chip", "audio codec", "converter chip", "adc chip", "dac chip",
           "codec ic", "adc ic", "dac ic")),
    Fault("bga_main_ic", "BGA / FPGA / custom main IC", 180.0, "uneconomic",
          ("bga chip", "bga failure", "fpga failure", "failed fpga", "asic failure",
           "failed asic", "main processor failed", "cpu failure", "dsp chip failed",
           "main chip failed", "custom ic failed")),
    Fault("missing_parts", "Missing knob/part", 8.0, "easy",
          ("missing knob", "missing knobs", "missing footswitch", "missing switch",
           "missing screw", "missing part", "missing battery cover")),
    Fault("motor", "Motor / won't spin", 40.0, "moderate",
          ("won't spin", "wont spin", "platter won't spin", "motor seized",
           "doesn't spin", "does not spin", "no rotation", "motor not running",
           "motor doesn't", "platter doesn't")),
    Fault("cartridge_stylus", "Needs stylus / cartridge", 25.0, "easy",
          ("needs stylus", "no stylus", "missing stylus", "worn stylus",
           "needs needle", "needs cartridge", "no cartridge", "missing cartridge")),
    Fault("tonearm", "Tonearm fault", 30.0, "moderate",
          ("tonearm", "tone arm", "won't cue", "wont cue", "anti-skate",
           "arm won't")),
    Fault("key_contacts", "Dead / sticky keys", 40.0, "moderate",
          ("dead key", "dead keys", "keys not working", "key not working",
           "sticky keys", "stuck key", "stuck keys", "key contacts",
           "unresponsive keys", "keys don't", "keys are dead", "non-working keys",
           "some keys")),
    Fault("keybed", "Broken key / keybed mechanism", 45.0, "moderate",
          ("broken key", "broken keys", "cracked key", "missing key",
           "missing keys", "key snapped", "keybed damage", "damaged keybed")),
    Fault("voice_chip", "Synth voice / custom IC fault", 75.0, "hard",
          ("dead voice", "missing voice", "voice chip", "filter chip",
           "80017a", "every sixth note", "every 6th note", "one voice out",
           "one voice is out")),
    Fault("tube", "Tube fault", 25.0, "easy",
          ("bad tube", "needs tube", "needs tubes", "needs new tubes",
           "microphonic", "tube is bad", "replace tube", "faulty tube",
           "new tubes needed", "tube needs")),
    Fault("fuse", "Blown fuse", 6.0, "easy",
          ("blown fuse", "needs fuse", "fuse blown", "replace fuse", "fuse is blown")),
    Fault("reverb_tank", "Reverb not working", 25.0, "moderate",
          ("reverb tank", "no reverb", "reverb not working", "reverb doesn't",
           "dead reverb", "reverb is out", "reverb out")),
    Fault("speaker", "Speaker / driver fault", 110.0, "hard",
          ("blown speaker", "torn cone", "speaker rattle", "speaker rattles",
           "needs recone", "recone", "speaker buzz", "blown driver",
           "blown woofer", "blown tweeter", "speaker is blown",
           "woofer is blown", "tweeter is blown", "driver is blown")),
    Fault("optical_drive", "CD / optical drive fault", 40.0, "moderate",
          ("cd drive", "optical drive", "won't read cd", "wont read cd",
           "disc read error", "doesn't read discs", "does not read discs",
           "eject not working", "won't eject", "wont eject")),
    Fault("foam_surround", "Rotted foam surround", 20.0, "easy",
          ("foam rot", "rotted foam", "surround rot", "needs refoam", "refoam",
           "rotted surround", "crumbling foam", "dry rot")),
    Fault("tape_mechanism", "Tape transport (echo)", 120.0, "hard",
          ("tape transport", "pinch roller", "capstan", "belt", "tape motor",
           "tape heads", "tape mech", "echo motor")),
    Fault("obsolete_ic", "Obsolete/unobtanium IC", 60.0, "uneconomic",
          ("mn3005", "mn3205", "sad1024", "obsolete chip", "unobtanium",
           "unobtainium", "no longer available")),
    Fault("water_damage", "Water / liquid damage", 50.0, "uneconomic",
          ("water damage", "liquid damage", "flood", "water damaged")),
    Fault("pcb_damage", "Physical PCB / trace damage", 120.0, "uneconomic",
          ("ripped off the pcb", "components ripped off", "cracked pcb",
           "broken pcb", "lifted pads", "torn traces", "damaged traces")),
)

# "Seller hasn't verified it" — adds diagnostic risk on top of any named fault.
_UNTESTED_PATTERNS = ("untested", "as-is", "as is", "sold as is", "for parts",
                      "parts or repair", "unable to test", "can't test", "cannot test")
_UNTESTED_BUFFER = 10.0

_WORKING_PATTERNS = (
    "fully functional", "fully working", "tested and working", "tested working",
    "works perfectly", "works great", "works well", "working properly",
    "functions properly", "does work and play", "powers on and works",
)
_WORKING_COSMETIC_RESERVE = {
    "poor": 10.0,
    "fair": 5.0,
    "good": 0.0,
    "very-good": 0.0,
    "excellent": 0.0,
    "mint": 0.0,
}


# Look up a taxonomy fault's cost by name; novel faults (from the LLM) fall back
# to a per-difficulty default so an unrecognized fault still gets a sane price.
_COST_BY_NAME: dict[str, Fault] = {f.name: f for f in FAULTS}
_DIFFICULTY_DEFAULT_COST = {"easy": 12.0, "moderate": 30.0, "hard": 60.0, "uneconomic": 80.0}


@dataclass
class FaultItem:
    """A single detected fault, from either the keyword engine or the LLM."""
    name: str          # taxonomy name (e.g. "no_power") or "other"
    label: str
    difficulty: str


@dataclass
class RepairEstimate:
    cost: float
    faults: list[FaultItem] = field(default_factory=list)
    difficulty: str = "easy"       # worst difficulty among detected faults
    repairable: bool = True        # False if an uneconomic fault dominates
    untested: bool = False
    summary: str = ""              # human-readable fault list
    source: str = "keyword"        # "keyword" | "llm" | "baseline"
    repairability_score: float = 0.5
    repair_path: str = "unknown"
    diagnosis_confidence: str = "low"
    cost_capped: bool = False
    uncapped_cost: float = 0.0
    p_repair_success: float = 0.5
    repair_cost_if_success: float = 0.0
    salvage_ratio_if_failure: float = 0.30
    diagnostic_cost_if_failure: float = 10.0
    labor_hours: float = 1.0
    seller_symptoms: list[str] = field(default_factory=list)
    fault_hypotheses: list[dict] = field(default_factory=list)
    parts_estimate: float = 0.0
    parts_source: str = "generic_baseline"
    parts_confidence: float = 0.5
    parts_available_now: Optional[bool] = None


def _repair_evidence(faults: list[FaultItem], total_cost: float) -> dict:
    symptom_names = [f.name for f in faults if f.name in _SYMPTOM_ONLY_FAULTS]
    hypotheses: list[dict] = []
    for symptom in symptom_names:
        for fault_family, probability in _SYMPTOM_FAULT_DISTRIBUTIONS.get(
            symptom, _SYMPTOM_FAULT_DISTRIBUTIONS["other"]
        ):
            hypotheses.append({
                "symptom": symptom,
                "fault_family": fault_family,
                "probability": probability,
            })

    names = {fault.name for fault in faults}
    if not faults:
        source, confidence, available = "no_parts_identified", 0.9, None
        parts_estimate = 0.0
    elif names <= _STANDARD_PART_FAULTS:
        source, confidence, available = "fault_taxonomy_standard_component", 0.82, True
        parts_estimate = total_cost * 0.55
    elif names & _PROPRIETARY_PART_FAULTS:
        source, confidence, available = "generic_proprietary_part_reserve", 0.30, None
        parts_estimate = total_cost * 0.70
    elif names & _SYMPTOM_ONLY_FAULTS:
        source, confidence, available = "symptom_weighted_generic_reserve", 0.25, None
        parts_estimate = total_cost * 0.60
    else:
        source, confidence, available = "fault_taxonomy_generic_component", 0.55, None
        parts_estimate = total_cost * 0.60
    return {
        "seller_symptoms": symptom_names,
        "fault_hypotheses": hypotheses,
        "parts_estimate": round(max(0.0, parts_estimate), 2),
        "parts_source": source,
        "parts_confidence": confidence,
        "parts_available_now": available,
    }


def build_estimate(
    product_type: Optional[str],
    condition: Optional[str],
    faults: list[FaultItem],
    untested: bool,
    source: str = "keyword",
    repairable_override: Optional[bool] = None,
    working_confirmed: bool = False,
) -> RepairEstimate:
    """Turn a list of classified faults into a costed RepairEstimate.

    Shared by the keyword engine and the LLM classifier so the money math (your
    economics) lives in exactly one place.
    """
    cap = PEDAL_REPAIR_CAP if product_type == "effects-and-pedals" else OTHER_REPAIR_CAP

    if faults:
        cost = 0.0
        for fi in faults:
            known = _COST_BY_NAME.get(fi.name)
            cost += known.cost if known else _DIFFICULTY_DEFAULT_COST.get(fi.difficulty, 30.0)
        if (
            condition in BROKEN_FLOORS
            and all(fi.name in _SYMPTOM_ONLY_FAULTS for fi in faults)
        ):
            cost = max(
                cost,
                UNKNOWN_FAULT_BASELINE.get(
                    (product_type or "", condition or ""), DEFAULT_REPAIR
                ),
            )
        difficulty = max((f.difficulty for f in faults), key=_DIFFICULTY_RANK.get)
        repairable = not any(f.difficulty == "uneconomic" for f in faults)
        summary = "; ".join(f.label for f in faults)
        root_faults = [f for f in faults if f.name not in _SYMPTOM_ONLY_FAULTS] or faults
        profiles = [
            _REPAIRABILITY_BY_FAULT.get(
                f.name,
                (0.55 if f.difficulty == "moderate" else 0.30, "unclassified"),
            )
            for f in root_faults
        ]
        repairability_score = min(score for score, _ in profiles)
        repair_path = ", ".join(dict.fromkeys(path for _, path in profiles))
        diagnosis_confidence = (
            "low"
            if all(f.name in _SYMPTOM_ONLY_FAULTS for f in faults)
            else "high"
        )
    elif condition in ("very-good", "excellent", "mint"):
        cost = 0.0
        difficulty = "easy"
        repairable = True
        summary = "working-condition listing; no repair reserve"
        repairability_score = 1.0
        repair_path = "no repair described"
        diagnosis_confidence = "high"
    elif working_confirmed and condition in _WORKING_COSMETIC_RESERVE:
        cost = _WORKING_COSMETIC_RESERVE[condition]
        difficulty = "easy"
        repairable = True
        summary = "working; cosmetic reserve"
        repairability_score = 0.95
        repair_path = "cosmetic/service"
        diagnosis_confidence = "high"
    else:
        cost = UNKNOWN_FAULT_BASELINE.get((product_type or "", condition or ""), DEFAULT_REPAIR)
        difficulty = "moderate" if (condition in BROKEN_FLOORS) else "easy"
        repairable = True
        summary = "unknown fault" if condition in BROKEN_FLOORS else "no faults named"
        repairability_score = 0.25 if condition in BROKEN_FLOORS else 0.75
        repair_path = "unknown"
        diagnosis_confidence = "none"

    if repairable_override is not None:
        repairable = repairable and repairable_override

    if untested:
        cost += _UNTESTED_BUFFER

    cost = max(cost, BROKEN_FLOORS.get(condition or "", 0.0))
    uncapped_cost = cost
    cost_capped = uncapped_cost > cap
    cost = min(uncapped_cost, cap)

    fault_names = {fault.name for fault in faults}
    if not faults and repairability_score >= 0.95:
        salvage_ratio = 1.0
        labor_hours = 0.0
        diagnostic_failure_cost = 0.0
    else:
        salvage_ratio = (
            0.18 if fault_names & _LOW_SALVAGE_FAULTS
            else 0.30 if fault_names & _MEDIUM_SALVAGE_FAULTS
            else 0.40
        )
        labor_hours = _LABOR_HOURS_BY_DIFFICULTY.get(difficulty, 2.5)
        labor_hours += max(len(faults) - 1, 0) * 0.35
        diagnostic_failure_cost = min(35.0, max(8.0, uncapped_cost * 0.15))
    p_success = repairability_score * (0.85 if untested else 1.0)
    repair_evidence = _repair_evidence(faults, cost)

    return RepairEstimate(
        cost=round(max(0.0, cost), 2),
        faults=faults,
        difficulty=difficulty,
        repairable=repairable,
        untested=untested,
        summary=summary + (" (untested)" if untested else ""),
        source=source,
        repairability_score=round(p_success, 2),
        repair_path=repair_path,
        diagnosis_confidence=diagnosis_confidence,
        cost_capped=cost_capped,
        uncapped_cost=round(max(0.0, uncapped_cost), 2),
        p_repair_success=round(max(0.0, min(p_success, 1.0)), 2),
        repair_cost_if_success=round(max(0.0, cost), 2),
        salvage_ratio_if_failure=salvage_ratio,
        diagnostic_cost_if_failure=round(diagnostic_failure_cost, 2),
        labor_hours=round(labor_hours, 2),
        **repair_evidence,
    )


_TAG_RE = re.compile(r"<[^>]+>")


def _listing_text(listing: Optional[dict]) -> str:
    if not listing:
        return ""
    title = listing.get("title") or ""
    desc = listing.get("description") or ""
    desc = html.unescape(_TAG_RE.sub(" ", desc))
    return f"{title} {desc}".lower()


def _matches(text: str, pattern: str, fault_name: str = "") -> bool:
    # Word-boundary at the start avoids matching inside other words
    # (e.g. "dead" must not fire on "instead").
    match = re.search(r"\b" + re.escape(pattern), text)
    if not match:
        return False
    if fault_name == "no_power":
        suffix = text[match.end():]
        if re.match(r"\s+(?:cord|cable|supply|adapter)\b", suffix):
            return False
    return True


def detect_faults(text: str) -> list[Fault]:
    found: list[Fault] = []
    for fault in FAULTS:
        if any(_matches(text, p, fault.name) for p in fault.patterns):
            found.append(fault)
    return found


def is_untested(text: str) -> bool:
    return any(p in text for p in _UNTESTED_PATTERNS)


def is_confirmed_working(text: str) -> bool:
    """True only for an explicit seller claim, never a condition inference."""
    return not is_untested(text) and any(p in text for p in _WORKING_PATTERNS)


def assess_repair(
    product_type: Optional[str],
    condition: Optional[str],
    listing: Optional[dict] = None,
) -> RepairEstimate:
    """Keyword-based fault detection + repair estimate (deterministic fallback)."""
    text = _listing_text(listing)
    faults = [FaultItem(f.name, f.label, f.difficulty) for f in detect_faults(text)]
    untested = is_untested(text)
    return build_estimate(
        product_type,
        condition,
        faults,
        untested,
        source="keyword",
        working_confirmed=not faults and is_confirmed_working(text),
    )


def apply_diagnostic_reserve(
    estimate: RepairEstimate,
    condition: Optional[str],
    reserve: Optional[float],
) -> RepairEstimate:
    """Floor unknown-cause repairs for complex, high-value target models.

    A symptom such as "dead" or "won't boot" does not identify a failed PSU,
    processor, or mainboard. Targets can therefore carry a larger reserve than
    their broad product category without penalizing a concrete jack, fader, or
    capacitor diagnosis.
    """
    if reserve is None or condition != "non-functioning":
        return estimate
    if estimate.faults and not all(
        fault.name in _SYMPTOM_ONLY_FAULTS for fault in estimate.faults
    ):
        return estimate
    requested_reserve = max(0.0, float(reserve))
    reserve = min(requested_reserve, OTHER_REPAIR_CAP)
    if estimate.cost >= reserve:
        if requested_reserve > OTHER_REPAIR_CAP and not estimate.cost_capped:
            return replace(
                estimate,
                cost_capped=True,
                uncapped_cost=max(estimate.uncapped_cost, requested_reserve),
            )
        return estimate
    summary = estimate.summary or "unknown fault"
    return replace(
        estimate,
        cost=round(reserve, 2),
        summary=f"{summary}; model diagnostic reserve",
        repairability_score=min(estimate.repairability_score, 0.25),
        repair_path="unknown complex-board fault",
        diagnosis_confidence="low",
        cost_capped=estimate.cost_capped or requested_reserve > OTHER_REPAIR_CAP,
        uncapped_cost=max(estimate.uncapped_cost, requested_reserve),
        p_repair_success=min(estimate.p_repair_success, 0.25),
        repair_cost_if_success=round(reserve, 2),
        salvage_ratio_if_failure=min(estimate.salvage_ratio_if_failure, 0.30),
        diagnostic_cost_if_failure=max(estimate.diagnostic_cost_if_failure, 20.0),
        labor_hours=max(estimate.labor_hours, 3.0),
    )


def estimate_repair(
    product_type: Optional[str],
    condition: Optional[str],
    listing: Optional[dict] = None,
) -> float:
    """Backwards-compatible cost-only entry point."""
    return assess_repair(product_type, condition, listing).cost
