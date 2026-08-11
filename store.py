"""SQLite persistence: dedupe seen listings + (Phase 2) flip outcomes."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Optional

import config

_SEEN_TABLE_SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_listings (
    listing_id      INTEGER NOT NULL,
    source          TEXT NOT NULL DEFAULT 'reverb',
    first_seen_at   TEXT,
    title           TEXT,
    make            TEXT,
    model           TEXT,
    condition       TEXT,
    asking_price    REAL,
    est_resale      REAL,
    est_repair      REAL,
    margin_abs      REAL,
    margin_pct      REAL,
    comp_n          INTEGER,
    confidence      TEXT,
    reverb_median   REAL,
    ebay_median     REAL,
    ebay_n          INTEGER,
    reverb_market_n INTEGER,
    notes           TEXT,
    repair_summary  TEXT,
    repair_difficulty TEXT,
    repairability_score REAL,
    repair_path     TEXT,
    repair_cost_capped INTEGER DEFAULT 0,
    repair_uncapped_cost REAL,
    repair_source   TEXT,
    diagnosis_confidence TEXT,
    entity_type     TEXT,
    complete_probability REAL,
    entity_source   TEXT,
    strategy        TEXT,
    expected_profit REAL,
    expected_roi_pct REAL,
    economic_profit REAL,
    max_buy_price   REAL,
    decision_label  TEXT,
    transaction_risk REAL,
    analysis_details TEXT,
    availability_n  INTEGER,
    liquidity_score REAL,
    liquidity_label TEXT,
    evidence_score  REAL,
    evidence_details TEXT,
    decision_tier   TEXT,
    decision_target TEXT,
    failed_gates    TEXT,
    closest_failed_gate TEXT,
    closest_failed_detail TEXT,
    category          TEXT,
    specialist_advantage REAL,
    fault_skill_score REAL,
    category_advantage REAL,
    seller_opportunity_score REAL,
    seller_signal_matches TEXT,
    flat_fee          REAL,
    fee_drag_pct      REAL,
    fee_drag_flagged  INTEGER DEFAULT 0,
    exit_channel    TEXT,
    shipping_cost   REAL,
    purchase_tax    REAL,
    alerted         INTEGER DEFAULT 0,
    web_url         TEXT,
    PRIMARY KEY (source, listing_id)
);
"""

_SCHEMA = _SEEN_TABLE_SCHEMA + """

CREATE TABLE IF NOT EXISTS fault_cache (
    desc_hash       TEXT PRIMARY KEY,
    classification  TEXT,
    created_at      TEXT
);

CREATE TABLE IF NOT EXISTS flips (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id      INTEGER,
    target_key      TEXT,
    source          TEXT,
    item            TEXT,
    purchase_price  REAL,
    predicted_resale REAL,
    predicted_repair_cost REAL,
    predicted_labor_hours REAL,
    predicted_profit REAL,
    predicted_repair_source TEXT,
    repair_notes    TEXT,
    repair_cost     REAL,
    actual_labor_hours REAL,
    sold_price      REAL,
    selling_fees    REAL,
    outbound_shipping REAL,
    realized_margin REAL,
    status          TEXT DEFAULT 'open',
    opened_at       TEXT,
    days_held       REAL,
    closed_at       TEXT
);

CREATE TABLE IF NOT EXISTS market_observations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    product_key     TEXT NOT NULL,
    source          TEXT NOT NULL,
    observed_at     TEXT NOT NULL,
    availability_n  INTEGER NOT NULL,
    complete        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS market_inventory (
    product_key     TEXT NOT NULL,
    source          TEXT NOT NULL,
    listing_key     TEXT NOT NULL,
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL,
    gone_at         TEXT,
    active          INTEGER NOT NULL DEFAULT 1,
    asking_price    REAL,
    PRIMARY KEY (product_key, source, listing_key)
);

CREATE TABLE IF NOT EXISTS market_advisors (
    product_key     TEXT NOT NULL,
    source          TEXT NOT NULL,
    fetched_at      TEXT NOT NULL,
    url             TEXT NOT NULL,
    condition       TEXT,
    sell_fast       REAL,
    recommended     REAL,
    max_value       REAL,
    days_low        INTEGER,
    days_high       INTEGER,
    PRIMARY KEY (product_key, source)
);

CREATE TABLE IF NOT EXISTS target_observations (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    target_key            TEXT NOT NULL,
    lane                  TEXT NOT NULL,
    category              TEXT,
    observed_at           TEXT NOT NULL,
    evaluated             INTEGER NOT NULL DEFAULT 0,
    fully_priced          INTEGER NOT NULL DEFAULT 0,
    actionable            INTEGER NOT NULL DEFAULT 0,
    offer_candidates      INTEGER NOT NULL DEFAULT 0,
    buy_candidates        INTEGER NOT NULL DEFAULT 0,
    avg_required_discount REAL,
    policy_version        TEXT NOT NULL DEFAULT 'legacy'
);

CREATE TABLE IF NOT EXISTS source_observations (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    source                TEXT NOT NULL,
    observed_at           TEXT NOT NULL,
    evaluated             INTEGER NOT NULL DEFAULT 0,
    fully_priced          INTEGER NOT NULL DEFAULT 0,
    actionable            INTEGER NOT NULL DEFAULT 0,
    offer_candidates      INTEGER NOT NULL DEFAULT 0,
    buy_candidates        INTEGER NOT NULL DEFAULT 0,
    avg_required_discount REAL,
    policy_version        TEXT NOT NULL DEFAULT 'legacy'
);

CREATE TABLE IF NOT EXISTS offer_outcomes (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id     INTEGER,
    source         TEXT NOT NULL,
    target_key     TEXT,
    item           TEXT,
    asking_price   REAL,
    offer_price    REAL NOT NULL,
    status         TEXT NOT NULL DEFAULT 'open',
    created_at     TEXT NOT NULL,
    resolved_at    TEXT
);

CREATE INDEX IF NOT EXISTS idx_market_observations_product
ON market_observations (product_key, source, observed_at);

CREATE INDEX IF NOT EXISTS idx_market_inventory_product
ON market_inventory (product_key, source, active, gone_at);

CREATE INDEX IF NOT EXISTS idx_target_observations_target
ON target_observations (target_key, observed_at);

CREATE INDEX IF NOT EXISTS idx_source_observations_source
ON source_observations (source, observed_at);

CREATE INDEX IF NOT EXISTS idx_offer_outcomes_source
ON offer_outcomes (source, status, created_at);
"""

# Columns added after first release; added in-place for existing flips tables.
_FLIPS_MIGRATIONS = {
    "item": "TEXT",
    "status": "TEXT",
    "opened_at": "TEXT",
    "selling_fees": "REAL",
    "outbound_shipping": "REAL",
    "target_key": "TEXT",
    "source": "TEXT",
    "predicted_resale": "REAL",
    "predicted_repair_cost": "REAL",
    "predicted_labor_hours": "REAL",
    "predicted_profit": "REAL",
    "predicted_repair_source": "TEXT",
    "actual_labor_hours": "REAL",
    "days_held": "REAL",
}

_OBSERVATION_MIGRATIONS = {
    "policy_version": "TEXT NOT NULL DEFAULT 'legacy'",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(db_path: Optional[str] = None) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path or config.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# Columns added after the first release; added in-place for existing DBs.
_SEEN_MIGRATIONS = {
    "reverb_median": "REAL",
    "ebay_median": "REAL",
    "ebay_n": "INTEGER",
    "reverb_market_n": "INTEGER",
    "notes": "TEXT",
    "repair_summary": "TEXT",
    "repair_difficulty": "TEXT",
    "repairability_score": "REAL",
    "repair_path": "TEXT",
    "repair_cost_capped": "INTEGER",
    "repair_uncapped_cost": "REAL",
    "repair_source": "TEXT",
    "diagnosis_confidence": "TEXT",
    "entity_type": "TEXT",
    "complete_probability": "REAL",
    "entity_source": "TEXT",
    "strategy": "TEXT",
    "expected_profit": "REAL",
    "expected_roi_pct": "REAL",
    "economic_profit": "REAL",
    "max_buy_price": "REAL",
    "decision_label": "TEXT",
    "transaction_risk": "REAL",
    "analysis_details": "TEXT",
    "availability_n": "INTEGER",
    "liquidity_score": "REAL",
    "liquidity_label": "TEXT",
    "evidence_score": "REAL",
    "evidence_details": "TEXT",
    "decision_tier": "TEXT",
    "decision_target": "TEXT",
    "failed_gates": "TEXT",
    "closest_failed_gate": "TEXT",
    "closest_failed_detail": "TEXT",
    "category": "TEXT",
    "specialist_advantage": "REAL",
    "fault_skill_score": "REAL",
    "category_advantage": "REAL",
    "seller_opportunity_score": "REAL",
    "seller_signal_matches": "TEXT",
    "flat_fee": "REAL",
    "fee_drag_pct": "REAL",
    "fee_drag_flagged": "INTEGER",
    "exit_channel": "TEXT",
    "source": "TEXT",
    "shipping_cost": "REAL",
    "purchase_tax": "REAL",
}


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    _migrate(conn, "seen_listings", _SEEN_MIGRATIONS)
    _migrate_seen_primary_key(conn)
    _migrate(conn, "flips", _FLIPS_MIGRATIONS)
    _migrate(conn, "target_observations", _OBSERVATION_MIGRATIONS)
    _migrate(conn, "source_observations", _OBSERVATION_MIGRATIONS)
    conn.commit()


def _migrate(conn: sqlite3.Connection, table: str, migrations: dict) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    for col, coltype in migrations.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {coltype}")


def _migrate_seen_primary_key(conn: sqlite3.Connection) -> None:
    """Preserve old rows while changing identity to (source, listing_id)."""
    info = conn.execute("PRAGMA table_info(seen_listings)").fetchall()
    primary = [
        row["name"]
        for row in sorted((row for row in info if row["pk"]), key=lambda row: row["pk"])
    ]
    if primary == ["source", "listing_id"]:
        return
    old_columns = {row["name"] for row in info}
    conn.execute("ALTER TABLE seen_listings RENAME TO seen_listings_legacy")
    conn.executescript(_SEEN_TABLE_SCHEMA)
    new_columns = [
        row["name"] for row in conn.execute("PRAGMA table_info(seen_listings)")
    ]
    common = [column for column in new_columns if column in old_columns]
    select_columns = [
        "COALESCE(source, 'reverb') AS source" if column == "source" else column
        for column in common
    ]
    conn.execute(
        f"INSERT OR IGNORE INTO seen_listings ({', '.join(common)}) "
        f"SELECT {', '.join(select_columns)} FROM seen_listings_legacy"
    )
    conn.execute("DROP TABLE seen_listings_legacy")


def is_seen(
    conn: sqlite3.Connection,
    listing_id: int,
    source: str = "reverb",
    asking_price: Optional[float] = None,
) -> bool:
    """Return False when unseen or when the current price materially dropped."""
    row = conn.execute(
        "SELECT asking_price FROM seen_listings WHERE source = ? AND listing_id = ?",
        (source, listing_id),
    ).fetchone()
    if row is None:
        return False
    previous = row["asking_price"]
    if asking_price is not None and previous is not None:
        threshold = max(1.0, float(previous) * 0.01)
        if float(asking_price) <= float(previous) - threshold:
            return False
    return True


def mark_seen(conn: sqlite3.Connection, record: dict) -> None:
    """Insert a seen record or refresh it after a price-driven reevaluation.

    `record` keys mirror the table columns; missing keys default to None / 0.
    """
    conn.execute(
        """
        INSERT INTO seen_listings (
            listing_id, first_seen_at, title, make, model, condition,
            asking_price, est_resale, est_repair, margin_abs, margin_pct,
            comp_n, confidence, reverb_median, ebay_median, ebay_n,
            reverb_market_n, notes,
            repair_summary, repair_difficulty, source, shipping_cost, purchase_tax,
            repairability_score, repair_path, availability_n, liquidity_score,
            liquidity_label, repair_cost_capped, repair_uncapped_cost,
            repair_source, diagnosis_confidence, entity_type,
            complete_probability, entity_source, strategy, expected_profit,
            expected_roi_pct, economic_profit, max_buy_price, decision_label,
            transaction_risk, analysis_details,
            evidence_score, evidence_details, decision_tier, exit_channel,
            decision_target, failed_gates, closest_failed_gate,
            closest_failed_detail,
            category, specialist_advantage, fault_skill_score,
            category_advantage, seller_opportunity_score,
            seller_signal_matches, flat_fee, fee_drag_pct, fee_drag_flagged,
            alerted, web_url
        ) VALUES (
            :listing_id, :first_seen_at, :title, :make, :model, :condition,
            :asking_price, :est_resale, :est_repair, :margin_abs, :margin_pct,
            :comp_n, :confidence, :reverb_median, :ebay_median, :ebay_n,
            :reverb_market_n, :notes,
            :repair_summary, :repair_difficulty, :source, :shipping_cost, :purchase_tax,
            :repairability_score, :repair_path, :availability_n, :liquidity_score,
            :liquidity_label, :repair_cost_capped, :repair_uncapped_cost,
            :repair_source, :diagnosis_confidence, :entity_type,
            :complete_probability, :entity_source, :strategy, :expected_profit,
            :expected_roi_pct, :economic_profit, :max_buy_price, :decision_label,
            :transaction_risk, :analysis_details,
            :evidence_score, :evidence_details, :decision_tier, :exit_channel,
            :decision_target, :failed_gates, :closest_failed_gate,
            :closest_failed_detail,
            :category, :specialist_advantage, :fault_skill_score,
            :category_advantage, :seller_opportunity_score,
            :seller_signal_matches, :flat_fee, :fee_drag_pct, :fee_drag_flagged,
            :alerted, :web_url
        )
        ON CONFLICT(source, listing_id) DO UPDATE SET
            title = excluded.title,
            make = excluded.make,
            model = excluded.model,
            condition = excluded.condition,
            asking_price = excluded.asking_price,
            est_resale = excluded.est_resale,
            est_repair = excluded.est_repair,
            margin_abs = excluded.margin_abs,
            margin_pct = excluded.margin_pct,
            comp_n = excluded.comp_n,
            confidence = excluded.confidence,
            reverb_median = excluded.reverb_median,
            ebay_median = excluded.ebay_median,
            ebay_n = excluded.ebay_n,
            reverb_market_n = excluded.reverb_market_n,
            notes = excluded.notes,
            repair_summary = excluded.repair_summary,
            repair_difficulty = excluded.repair_difficulty,
            repairability_score = excluded.repairability_score,
            repair_path = excluded.repair_path,
            repair_cost_capped = excluded.repair_cost_capped,
            repair_uncapped_cost = excluded.repair_uncapped_cost,
            repair_source = excluded.repair_source,
            diagnosis_confidence = excluded.diagnosis_confidence,
            entity_type = excluded.entity_type,
            complete_probability = excluded.complete_probability,
            entity_source = excluded.entity_source,
            strategy = excluded.strategy,
            expected_profit = excluded.expected_profit,
            expected_roi_pct = excluded.expected_roi_pct,
            economic_profit = excluded.economic_profit,
            max_buy_price = excluded.max_buy_price,
            decision_label = excluded.decision_label,
            transaction_risk = excluded.transaction_risk,
            analysis_details = excluded.analysis_details,
            availability_n = excluded.availability_n,
            liquidity_score = excluded.liquidity_score,
            liquidity_label = excluded.liquidity_label,
            evidence_score = excluded.evidence_score,
            evidence_details = excluded.evidence_details,
            decision_tier = excluded.decision_tier,
            decision_target = excluded.decision_target,
            failed_gates = excluded.failed_gates,
            closest_failed_gate = excluded.closest_failed_gate,
            closest_failed_detail = excluded.closest_failed_detail,
            category = excluded.category,
            specialist_advantage = excluded.specialist_advantage,
            fault_skill_score = excluded.fault_skill_score,
            category_advantage = excluded.category_advantage,
            seller_opportunity_score = excluded.seller_opportunity_score,
            seller_signal_matches = excluded.seller_signal_matches,
            flat_fee = excluded.flat_fee,
            fee_drag_pct = excluded.fee_drag_pct,
            fee_drag_flagged = excluded.fee_drag_flagged,
            exit_channel = excluded.exit_channel,
            shipping_cost = excluded.shipping_cost,
            purchase_tax = excluded.purchase_tax,
            web_url = excluded.web_url
        """,
        {
            "listing_id": record["listing_id"],
            "first_seen_at": record.get("first_seen_at") or _now(),
            "title": record.get("title"),
            "make": record.get("make"),
            "model": record.get("model"),
            "condition": record.get("condition"),
            "asking_price": record.get("asking_price"),
            "est_resale": record.get("est_resale"),
            "est_repair": record.get("est_repair"),
            "margin_abs": record.get("margin_abs"),
            "margin_pct": record.get("margin_pct"),
            "comp_n": record.get("comp_n"),
            "confidence": record.get("confidence"),
            "reverb_median": record.get("reverb_median"),
            "ebay_median": record.get("ebay_median"),
            "ebay_n": record.get("ebay_n"),
            "reverb_market_n": record.get("reverb_market_n"),
            "notes": record.get("notes"),
            "repair_summary": record.get("repair_summary"),
            "repair_difficulty": record.get("repair_difficulty"),
            "repairability_score": record.get("repairability_score"),
            "repair_path": record.get("repair_path"),
            "repair_cost_capped": int(bool(record.get("repair_cost_capped"))),
            "repair_uncapped_cost": record.get("repair_uncapped_cost"),
            "repair_source": record.get("repair_source"),
            "diagnosis_confidence": record.get("diagnosis_confidence"),
            "entity_type": record.get("entity_type"),
            "complete_probability": record.get("complete_probability"),
            "entity_source": record.get("entity_source"),
            "strategy": record.get("strategy"),
            "expected_profit": record.get("expected_profit"),
            "expected_roi_pct": record.get("expected_roi_pct"),
            "economic_profit": record.get("economic_profit"),
            "max_buy_price": record.get("max_buy_price"),
            "decision_label": record.get("decision_label"),
            "transaction_risk": record.get("transaction_risk"),
            "analysis_details": json.dumps({
                key: record.get(key)
                for key in (
                    "entity_reasons", "p_repair_success", "success_profit",
                    "failure_profit", "salvage_value", "labor_hours",
                    "labor_cost", "cash_at_risk", "offer_target",
                    "exit_options", "seller_risk_matches", "due_diligence",
                    "market_value", "fast_sale_value", "downside_value",
                    "liquidation_value",
                    "required_discount_pct", "discount_band",
                    "downside_profit", "seller_symptoms",
                    "fault_hypotheses", "parts_estimate", "parts_source",
                    "parts_confidence", "parts_available_now",
                    "escalation_report",
                    "near_miss_classification", "search_strategy",
                    "search_query", "canonical_query", "retrieval_alias",
                )
                if record.get(key) is not None
            }),
            "availability_n": record.get("availability_n"),
            "liquidity_score": record.get("liquidity_score"),
            "liquidity_label": record.get("liquidity_label"),
            "evidence_score": record.get("evidence_score"),
            "evidence_details": json.dumps(record.get("evidence_details"))
            if record.get("evidence_details") is not None else None,
            "decision_tier": record.get("decision_tier"),
            "decision_target": record.get("decision_target"),
            "failed_gates": json.dumps(record.get("failed_gates"))
            if record.get("failed_gates") is not None else None,
            "closest_failed_gate": record.get("closest_failed_gate"),
            "closest_failed_detail": json.dumps(record.get("closest_failed_detail"))
            if record.get("closest_failed_detail") is not None else None,
            "category": record.get("category"),
            "specialist_advantage": record.get("specialist_advantage"),
            "fault_skill_score": record.get("fault_skill_score"),
            "category_advantage": record.get("category_advantage"),
            "seller_opportunity_score": record.get("seller_opportunity_score"),
            "seller_signal_matches": json.dumps(record.get("seller_signal_matches"))
            if record.get("seller_signal_matches") is not None else None,
            "flat_fee": record.get("flat_fee"),
            "fee_drag_pct": record.get("fee_drag_pct"),
            "fee_drag_flagged": int(bool(record.get("fee_drag_flagged"))),
            "exit_channel": record.get("exit_channel"),
            "source": record.get("source", "reverb"),
            "shipping_cost": record.get("shipping_cost"),
            "purchase_tax": record.get("purchase_tax"),
            "alerted": record.get("alerted", 0),
            "web_url": record.get("web_url"),
        },
    )
    conn.commit()


def mark_alerted(
    conn: sqlite3.Connection, listing_id: int, source: str = "reverb"
) -> None:
    conn.execute(
        "UPDATE seen_listings SET alerted = 1 WHERE source = ? AND listing_id = ?",
        (source, listing_id),
    )
    conn.commit()


def get_fault_cache(conn: sqlite3.Connection, desc_hash: str) -> Optional[dict]:
    row = conn.execute(
        "SELECT classification FROM fault_cache WHERE desc_hash = ?", (desc_hash,)
    ).fetchone()
    if row is None:
        return None
    try:
        return json.loads(row["classification"])
    except (ValueError, TypeError):
        return None


def put_fault_cache(conn: sqlite3.Connection, desc_hash: str, classification: dict) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO fault_cache (desc_hash, classification, created_at) VALUES (?, ?, ?)",
        (desc_hash, json.dumps(classification), _now()),
    )
    conn.commit()


def log_purchase(
    conn: sqlite3.Connection,
    listing_id: Optional[int],
    item: str,
    purchase_price: float,
    repair_notes: str = "",
    target_key: Optional[str] = None,
    *,
    source: Optional[str] = None,
    predicted_resale: Optional[float] = None,
    predicted_repair_cost: Optional[float] = None,
    predicted_labor_hours: Optional[float] = None,
    predicted_profit: Optional[float] = None,
    predicted_repair_source: Optional[str] = None,
) -> int:
    """Record a bought-but-not-yet-sold flip (an open position). Returns its id.

    `purchase_price` is the all-in acquisition cost (item + shipping + tax).
    Close it later with close_flip() once you sell.
    """
    cur = conn.execute(
        """
        INSERT INTO flips (
            listing_id, target_key, source, item, purchase_price,
            predicted_resale, predicted_repair_cost, predicted_labor_hours,
            predicted_profit, predicted_repair_source, repair_notes,
            status, opened_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
        """,
        (
            listing_id, target_key, source, item, purchase_price,
            predicted_resale, predicted_repair_cost, predicted_labor_hours,
            predicted_profit, predicted_repair_source, repair_notes, _now(),
        ),
    )
    conn.commit()
    return cur.lastrowid


def close_flip(
    conn: sqlite3.Connection,
    flip_id: int,
    sold_price: float,
    repair_cost: float = 0.0,
    repair_notes: str = "",
    selling_fees: float = 0.0,
    outbound_shipping: float = 0.0,
    actual_labor_hours: Optional[float] = None,
) -> float:
    """Close an open flip and store true net profit after all sale costs."""
    row = conn.execute("SELECT purchase_price, repair_notes FROM flips WHERE id = ?",
                       (flip_id,)).fetchone()
    if row is None:
        raise ValueError(f"No flip with id {flip_id}")
    realized = (
        sold_price - row["purchase_price"] - repair_cost
        - selling_fees - outbound_shipping
    )
    notes = repair_notes or row["repair_notes"]
    closed_at = _now()
    conn.execute(
        """
        UPDATE flips SET sold_price = ?, repair_cost = ?, repair_notes = ?,
               selling_fees = ?, outbound_shipping = ?,
               actual_labor_hours = COALESCE(?, actual_labor_hours),
               realized_margin = ?, status = 'closed',
               days_held = julianday(?) - julianday(opened_at), closed_at = ?
        WHERE id = ?
        """,
        (
            sold_price, repair_cost, notes, selling_fees, outbound_shipping,
            actual_labor_hours, realized, closed_at, closed_at, flip_id,
        ),
    )
    conn.commit()
    return realized


def open_flips(conn: sqlite3.Connection) -> list:
    """All un-sold positions."""
    return conn.execute(
        "SELECT * FROM flips WHERE status = 'open' ORDER BY opened_at"
    ).fetchall()


def record_target_observation(
    conn: sqlite3.Connection,
    *,
    target_key: str,
    lane: str,
    category: str,
    evaluated: int,
    fully_priced: int,
    actionable: int,
    offer_candidates: int,
    buy_candidates: int,
    required_discounts: list[float],
) -> None:
    avg_discount = (
        sum(required_discounts) / len(required_discounts)
        if required_discounts else None
    )
    conn.execute(
        """
        INSERT INTO target_observations (
            target_key, lane, category, observed_at, evaluated, fully_priced,
            actionable, offer_candidates, buy_candidates,
            avg_required_discount, policy_version
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            target_key, lane, category, _now(), evaluated, fully_priced,
            actionable, offer_candidates, buy_candidates, avg_discount,
            config.DECISION_POLICY_VERSION,
        ),
    )
    conn.commit()


def record_source_observation(
    conn: sqlite3.Connection,
    *,
    source: str,
    evaluated: int,
    fully_priced: int,
    actionable: int,
    offer_candidates: int,
    buy_candidates: int,
    required_discounts: list[float],
) -> None:
    avg_discount = (
        sum(required_discounts) / len(required_discounts)
        if required_discounts else None
    )
    conn.execute(
        """
        INSERT INTO source_observations (
            source, observed_at, evaluated, fully_priced, actionable,
            offer_candidates, buy_candidates, avg_required_discount,
            policy_version
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source, _now(), evaluated, fully_priced, actionable,
            offer_candidates, buy_candidates, avg_discount,
            config.DECISION_POLICY_VERSION,
        ),
    )
    conn.commit()


def log_offer(
    conn: sqlite3.Connection,
    *,
    source: str,
    offer_price: float,
    listing_id: Optional[int] = None,
    target_key: Optional[str] = None,
    item: Optional[str] = None,
    asking_price: Optional[float] = None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO offer_outcomes (
            listing_id, source, target_key, item, asking_price, offer_price,
            status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'open', ?)
        """,
        (
            listing_id, source, target_key, item, asking_price,
            offer_price, _now(),
        ),
    )
    conn.commit()
    return cur.lastrowid


def resolve_offer(
    conn: sqlite3.Connection,
    offer_id: int,
    status: str,
) -> None:
    allowed = {"accepted", "rejected", "expired", "withdrawn"}
    if status not in allowed:
        raise ValueError(f"Offer status must be one of {sorted(allowed)}")
    cur = conn.execute(
        """
        UPDATE offer_outcomes
        SET status = ?, resolved_at = ?
        WHERE id = ?
        """,
        (status, _now(), offer_id),
    )
    if cur.rowcount == 0:
        raise ValueError(f"No offer with id {offer_id}")
    conn.commit()


def target_performance(conn: sqlite3.Connection) -> list[dict]:
    """Measured opportunity rate plus any linked realized flip profit."""
    rows = conn.execute(
        """
        SELECT o.target_key, MAX(o.lane) AS lane, MAX(o.category) AS category,
               SUM(o.evaluated) AS evaluated,
               SUM(o.fully_priced) AS fully_priced,
               SUM(o.actionable) AS actionable,
               SUM(o.offer_candidates) AS offers,
               SUM(o.buy_candidates) AS buys,
               AVG(o.avg_required_discount) AS avg_required_discount,
               COALESCE(f.realized_profit, 0) AS realized_profit,
               COALESCE(f.closed_flips, 0) AS closed_flips
        FROM target_observations o
        LEFT JOIN (
            SELECT target_key, SUM(realized_margin) AS realized_profit,
                   COUNT(*) AS closed_flips
            FROM flips
            WHERE status = 'closed' AND target_key IS NOT NULL
            GROUP BY target_key
        ) f ON f.target_key = o.target_key
        WHERE o.policy_version = ?
        GROUP BY o.target_key
        ORDER BY buys DESC, offers DESC, realized_profit DESC, fully_priced DESC
        """,
        (config.DECISION_POLICY_VERSION,),
    ).fetchall()
    return [
        {
            **dict(row),
            "opportunity_rate_pct": round(
                100.0 * row["actionable"] / row["fully_priced"], 2
            ) if row["fully_priced"] else 0.0,
        }
        for row in rows
    ]


def source_performance(conn: sqlite3.Connection) -> list[dict]:
    """Opportunity, negotiation, and realized results by acquisition source."""
    rows = conn.execute(
        """
        SELECT s.source,
               SUM(s.evaluated) AS evaluated,
               SUM(s.fully_priced) AS fully_priced,
               SUM(s.actionable) AS actionable,
               SUM(s.offer_candidates) AS offer_candidates,
               SUM(s.buy_candidates) AS buy_candidates,
               CASE WHEN SUM(CASE WHEN s.avg_required_discount IS NOT NULL
                                  THEN s.fully_priced ELSE 0 END) > 0
                    THEN SUM(COALESCE(s.avg_required_discount, 0) * s.fully_priced)
                         / SUM(CASE WHEN s.avg_required_discount IS NOT NULL
                                    THEN s.fully_priced ELSE 0 END)
                    ELSE NULL END AS avg_required_discount,
               COALESCE(o.offers_made, 0) AS offers_made,
               COALESCE(o.offers_accepted, 0) AS offers_accepted,
               COALESCE(f.closed_flips, 0) AS closed_flips,
               COALESCE(f.realized_profit, 0) AS realized_profit,
               f.avg_days_held AS avg_days_held
        FROM source_observations s
        LEFT JOIN (
            SELECT source, COUNT(*) AS offers_made,
                   SUM(CASE WHEN status = 'accepted' THEN 1 ELSE 0 END)
                       AS offers_accepted
            FROM offer_outcomes GROUP BY source
        ) o ON o.source = s.source
        LEFT JOIN (
            SELECT source, COUNT(*) AS closed_flips,
                   SUM(realized_margin) AS realized_profit,
                   AVG(days_held) AS avg_days_held
            FROM flips
            WHERE status = 'closed' AND source IS NOT NULL
            GROUP BY source
        ) f ON f.source = s.source
        WHERE s.policy_version = ?
        GROUP BY s.source
        ORDER BY buy_candidates DESC, offer_candidates DESC,
                 realized_profit DESC, fully_priced DESC
        """,
        (config.DECISION_POLICY_VERSION,),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["opportunity_rate_pct"] = round(
            100.0 * row["actionable"] / row["fully_priced"], 2
        ) if row["fully_priced"] else 0.0
        item["offer_acceptance_rate_pct"] = round(
            100.0 * row["offers_accepted"] / row["offers_made"], 2
        ) if row["offers_made"] else None
        result.append(item)
    return result


def flip_calibration(conn: sqlite3.Connection) -> list[dict]:
    """Predicted-versus-realized repair and profit by estimate provenance."""
    rows = conn.execute(
        """
        SELECT COALESCE(predicted_repair_source, 'unknown') AS repair_source,
               COUNT(*) AS closed_flips,
               AVG(predicted_resale) AS avg_predicted_resale,
               AVG(sold_price) AS avg_sold_price,
               AVG(predicted_repair_cost) AS avg_predicted_repair_cost,
               AVG(repair_cost) AS avg_actual_repair_cost,
               AVG(repair_cost - predicted_repair_cost) AS avg_repair_cost_error,
               AVG(predicted_labor_hours) AS avg_predicted_labor_hours,
               AVG(actual_labor_hours) AS avg_actual_labor_hours,
               AVG(predicted_profit) AS avg_predicted_profit,
               AVG(realized_margin) AS avg_realized_profit,
               AVG(days_held) AS avg_days_held
        FROM flips
        WHERE status = 'closed'
        GROUP BY COALESCE(predicted_repair_source, 'unknown')
        ORDER BY closed_flips DESC, avg_realized_profit DESC
        """
    ).fetchall()
    return [dict(row) for row in rows]


def update_open_flip(
    conn: sqlite3.Connection,
    flip_id: int,
    *,
    item: Optional[str] = None,
    status: Optional[str] = None,
    repair_cost: Optional[float] = None,
    repair_notes: Optional[str] = None,
    actual_labor_hours: Optional[float] = None,
) -> None:
    """Update a received/diagnosed position without closing the flip."""
    row = conn.execute("SELECT id FROM flips WHERE id = ?", (flip_id,)).fetchone()
    if row is None:
        raise ValueError(f"No flip with id {flip_id}")
    fields = []
    values = []
    for column, value in (
        ("item", item),
        ("status", status),
        ("repair_cost", repair_cost),
        ("repair_notes", repair_notes),
        ("actual_labor_hours", actual_labor_hours),
    ):
        if value is not None:
            fields.append(f"{column} = ?")
            values.append(value)
    if not fields:
        return
    values.append(flip_id)
    conn.execute(f"UPDATE flips SET {', '.join(fields)} WHERE id = ?", values)
    conn.commit()


def record_market_snapshot(
    conn: sqlite3.Connection,
    product_key: str,
    source: str,
    listings: list[dict],
    *,
    complete: bool,
    observed_at: Optional[str] = None,
) -> None:
    """Record supply separately from observed inventory turnover.

    Missing listings are marked gone only for complete snapshots. A gone listing
    is an observed exit, not a confirmed sale; liquidity.py preserves that label.
    """
    product_key = product_key.strip().lower()
    source = source.strip().lower()
    if not product_key or not source:
        return
    now = observed_at or _now()
    current: set[str] = set()
    for listing in listings:
        listing_key = str(listing.get("id") or listing.get("listing_id") or "").strip()
        if not listing_key:
            continue
        current.add(listing_key)
        conn.execute(
            """
            INSERT INTO market_inventory (
                product_key, source, listing_key, first_seen_at, last_seen_at,
                gone_at, active, asking_price
            ) VALUES (?, ?, ?, ?, ?, NULL, 1, ?)
            ON CONFLICT(product_key, source, listing_key) DO UPDATE SET
                last_seen_at = excluded.last_seen_at,
                gone_at = NULL,
                active = 1,
                asking_price = excluded.asking_price
            """,
            (
                product_key,
                source,
                listing_key,
                now,
                now,
                listing.get("price"),
            ),
        )

    if complete:
        if current:
            placeholders = ",".join("?" for _ in current)
            conn.execute(
                f"""
                UPDATE market_inventory
                SET active = 0, gone_at = ?
                WHERE product_key = ? AND source = ? AND active = 1
                  AND listing_key NOT IN ({placeholders})
                """,
                (now, product_key, source, *sorted(current)),
            )
        else:
            conn.execute(
                """
                UPDATE market_inventory
                SET active = 0, gone_at = ?
                WHERE product_key = ? AND source = ? AND active = 1
                """,
                (now, product_key, source),
            )

    conn.execute(
        """
        INSERT INTO market_observations (
            product_key, source, observed_at, availability_n, complete
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (product_key, source, now, len(current), int(complete)),
    )
    conn.commit()


def market_history(conn: sqlite3.Connection, product_key: str) -> dict:
    """Raw longitudinal evidence used by liquidity. No sales are inferred here."""
    key = product_key.strip().lower()
    observations = conn.execute(
        """
        SELECT source, observed_at, availability_n, complete
        FROM market_observations
        WHERE product_key = ?
        ORDER BY observed_at
        """,
        (key,),
    ).fetchall()
    inventory = conn.execute(
        """
        SELECT source, listing_key, first_seen_at, last_seen_at, gone_at,
               active, asking_price
        FROM market_inventory
        WHERE product_key = ?
        """,
        (key,),
    ).fetchall()
    advisors = conn.execute(
        """
        SELECT source, fetched_at, url, condition, sell_fast, recommended,
               max_value, days_low, days_high
        FROM market_advisors
        WHERE product_key = ?
        """,
        (key,),
    ).fetchall()
    return {
        "observations": [dict(row) for row in observations],
        "inventory": [dict(row) for row in inventory],
        "advisors": [dict(row) for row in advisors],
    }


def record_market_advisor(
    conn: sqlite3.Connection,
    product_key: str,
    source: str,
    evidence: dict,
    *,
    fetched_at: Optional[str] = None,
) -> None:
    key = product_key.strip().lower()
    source = source.strip().lower()
    if not key or not source:
        return
    conn.execute(
        """
        INSERT INTO market_advisors (
            product_key, source, fetched_at, url, condition, sell_fast,
            recommended, max_value, days_low, days_high
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(product_key, source) DO UPDATE SET
            fetched_at = excluded.fetched_at,
            url = excluded.url,
            condition = excluded.condition,
            sell_fast = excluded.sell_fast,
            recommended = excluded.recommended,
            max_value = excluded.max_value,
            days_low = excluded.days_low,
            days_high = excluded.days_high
        """,
        (
            key,
            source,
            fetched_at or _now(),
            evidence.get("url") or "",
            evidence.get("condition"),
            evidence.get("sell_fast"),
            evidence.get("recommended"),
            evidence.get("max_value"),
            evidence.get("days_low"),
            evidence.get("days_high"),
        ),
    )
    conn.commit()


def market_advisor_due(
    conn: sqlite3.Connection,
    product_key: str,
    source: str,
    *,
    min_hours: float,
    now: Optional[str] = None,
) -> bool:
    row = conn.execute(
        """
        SELECT fetched_at FROM market_advisors
        WHERE product_key = ? AND source = ?
        """,
        (product_key.strip().lower(), source.strip().lower()),
    ).fetchone()
    if row is None:
        return True
    current = datetime.fromisoformat((now or _now()).replace("Z", "+00:00"))
    latest = datetime.fromisoformat(str(row["fetched_at"]).replace("Z", "+00:00"))
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if latest.tzinfo is None:
        latest = latest.replace(tzinfo=timezone.utc)
    return (current - latest).total_seconds() / 3600.0 >= min_hours


def market_snapshot_due(
    conn: sqlite3.Connection,
    product_key: str,
    *,
    source: Optional[str] = None,
    min_hours: float = 1.0,
    now: Optional[str] = None,
) -> bool:
    key = product_key.strip().lower()
    params: list = [key]
    source_clause = ""
    if source:
        source_clause = " AND source = ?"
        params.append(source.strip().lower())
    row = conn.execute(
        f"""
        SELECT MAX(observed_at) AS latest
        FROM market_observations
        WHERE product_key = ?{source_clause}
        """,
        params,
    ).fetchone()
    if row is None or not row["latest"]:
        return True
    current = datetime.fromisoformat((now or _now()).replace("Z", "+00:00"))
    latest = datetime.fromisoformat(str(row["latest"]).replace("Z", "+00:00"))
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if latest.tzinfo is None:
        latest = latest.replace(tzinfo=timezone.utc)
    elapsed_hours = (current - latest).total_seconds() / 3600.0
    return elapsed_hours >= min_hours
