"""Generate factual pre-purchase checks from the listing and fault model."""

from __future__ import annotations

from typing import Any


_FAULT_QUESTIONS = {
    "no_power": "Has the seller tried a known-good power supply and outlet?",
    "power_supply": "Is the original supply included, and was another supply tested?",
    "digital_dsp": "Does it reach any boot screen, and at what exact step does it stop?",
    "usb_port": "Is the USB connector physically loose or torn from its pads?",
    "channel_fault": "Which exact inputs and outputs fail, and is the fault repeatable?",
    "speaker": "Do both original drivers remain installed, and which driver is silent?",
    "display": "Is audio/functionality otherwise normal despite the display fault?",
    "water_damage": "Where did liquid enter, and are corrosion photos available?",
    "pcb_damage": "Can the seller provide close photos of pads, traces, and prior rework?",
    "hard_drive": "Are restore media or disk images available for the replacement drive?",
    "key_contacts": "Which keys fail, and do velocity and aftertouch still respond?",
    "encoder": "Which encoders skip, and do they also fail when pressed?",
    "fader": "Is the fault mechanical, noisy, or completely electrically dead?",
}


def build_due_diligence(
    listing: dict,
    product_type: str,
    repair: Any,
    entity: Any,
) -> list[str]:
    questions: list[str] = []
    expected_quantity = int(getattr(entity, "expected_quantity", 1) or 1)
    if expected_quantity > 1:
        questions.append(f"Are {expected_quantity} complete units explicitly included?")
    questions.extend([
        "Does the serial-numbered complete unit in the photos match the listing?",
        "Has it been opened or repaired before?",
        "Was there any liquid exposure, burnt smell, smoke, or unusual heat?",
    ])
    for fault in getattr(repair, "faults", ()) or ():
        question = _FAULT_QUESTIONS.get(getattr(fault, "name", ""))
        if question:
            questions.append(question)
    if product_type == "pro-audio":
        questions.append("Were every input, output, control, and computer connection tested?")
    elif product_type == "keyboards-and-synths":
        questions.append("Does it boot reliably and do all voices, controls, keys, and MIDI work?")
    elif product_type == "dj-and-lighting":
        questions.append("Were all channels, faders, jog controls, media slots, and outputs tested?")
    elif product_type == "amps":
        questions.append("Was it tested under load without hum, crackling, or protection shutdown?")
    else:
        questions.append("Do bypass, every control, every jack, and the power input work?")
    return list(dict.fromkeys(questions))[:7]
