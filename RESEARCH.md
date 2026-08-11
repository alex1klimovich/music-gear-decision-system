# Research Basis

Checked August 2026. These links explain the constraints encoded in the bot.

## Market evidence

- [eBay Browse API](https://developer.ebay.com/api-docs/buy/api-browse.html)
  provides active-item search and detail retrieval.
- [eBay ItemSummary](https://developer.ebay.com/api-docs/buy/browse/types/gct%3AItemSummary)
  exposes creation/origin dates for age filtering.
- [eBay marketplace support](https://developer.ebay.com/api-docs/buy/ref-marketplace-supported.html)
  states Marketplace Insights is restricted and not open to new users. Active
  supply therefore cannot honestly be presented as sold volume.
- [Reverb's 2025 bestseller analysis](https://reverb.com/featured/2025-bestselling-gear)
  identifies enduring used-pedal demand and high-volume compact modelers.
- [Reverb's complete 2025 lists](https://reverb.com/featured/2025-bestselling-gear-complete-lists)
  support demand-led watchlist seeds such as Boss, DigiTech, Line 6, popular
  pedals, synths, samplers, and controllers.
- [Sweetwater's iD22 Price Advisor](https://www.sweetwater.com/used/guide/iD22--audient-id22)
  demonstrates the server-rendered condition prices and describes its range as
  based on aggregated marketplace sales, demand, inventory, and speed of sale.
- [Sweetwater's BD-2 Price Advisor](https://www.sweetwater.com/used/guide/BD2--boss-bd-2-blues-driver-pedal)
  exposes separate sell-fast, recommended, and maximum values. The bot consumes
  the Good-condition sell-fast value only as a downward ceiling; the undisclosed
  sample count is never represented as transaction-level sold comps.

## Fees

- [Reverb seller fees](https://help.reverb.com/hc/en-us/articles/40917652290843-What-fees-will-I-pay-for-selling-on-Reverb)
  list a 5% selling fee plus payment processing.
- [Reverb payout details](https://help.reverb.com/hc/en-us/articles/41988523307291-Why-are-my-total-earnings-lower-than-what-I-sold-my-gear-for)
  list 3.19% plus $0.49 US processing for non-preferred sellers.
- [eBay selling fees](https://www.ebay.com/help/selling/fees/selling-fees?id=4822)
  list 13.6% plus $0.40 for most categories and explain that buyer tax is in the
  fee base; Guitars & Basses have a lower category-specific rate.
- [Sweetwater Gear Exchange fees](https://www.sweetwater.com/used/help/selling/what-are-the-gear-exchange-fees-for-a-seller)
  are 5% plus 2.5% for cash payouts.

## Public crawling

- [RFC 9309](https://www.rfc-editor.org/rfc/rfc9309.html) defines the Robots
  Exclusion Protocol honored by `web_sources.py`.
- [Schema.org Offer availability](https://schema.org/availability) demonstrates
  the Product/Offer JSON-LD contract used by the generic parser.

## Interpretation

The repairability scores are engineering priors, not manufacturer failure-rate
claims. A seller-confirmed regulator, capacitor, connector, control, or external
power fault has a bounded parts path. A generic no-power symptom does not prove
that path. BGA, FPGA, ASIC, custom DSP/CPU, corrosion, and physical PCB damage
carry much lower repairability because diagnosis, part sourcing, programming,
and rework can dominate the resale margin.
