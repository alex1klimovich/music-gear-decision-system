"""Net-margin math after Reverb fees, shipping, and repair."""

from __future__ import annotations

import config


def net_margin(
    est_resale: float,
    asking: float,
    repair: float,
    shipping: float = config.DEFAULT_SHIPPING_COST,
    purchase_tax: float = 0.0,
    resale_channel: str = config.DEFAULT_RESALE_CHANNEL,
) -> tuple[float, float]:
    """Return (net_margin_abs, margin_pct).

    Fees are charged by Reverb on the *sale* (resale) side. Margin pct is
    expressed against the asking (capital at risk) so it reads as ROI.
    """
    fees = selling_fees(est_resale, resale_channel)
    net = est_resale - asking - repair - shipping - purchase_tax - fees
    pct = (net / asking) * 100 if asking else 0.0
    return round(net, 2), round(pct, 2)


def selling_fees(est_resale: float, resale_channel: str) -> float:
    channel = resale_channel.lower()
    if channel == "ebay":
        fee_base = est_resale * (1.0 + config.ESTIMATED_BUYER_TAX_PCT)
        return (
            fee_base * config.EBAY_FINAL_VALUE_FEE_PCT
            + config.EBAY_FINAL_VALUE_FEE_FLAT
        )
    if channel in {"sweetwater", "gear-exchange", "gear_exchange"}:
        return est_resale * config.SWEETWATER_GEAR_EXCHANGE_FEE_PCT
    if channel in {"local", "facebook", "cash"}:
        return 0.0
    return (
        est_resale * (config.SELLING_FEE_PCT + config.PAYMENT_FEE_PCT)
        + config.PAYMENT_FEE_FLAT
    )
