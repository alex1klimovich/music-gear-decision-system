# Marketplace Source Decisions

Last reviewed: 2026-08-08. This is an engineering access decision, not legal
advice. Recheck the linked terms before enabling a new source.

| Source | Decision | Reason |
|---|---|---|
| Reverb | Enabled | Authenticated API and canonical product inventory are the primary source. |
| eBay | Enabled | Official Browse API with renewable application OAuth tokens. |
| Craigslist | Enabled, configured region only | Public HTML through the robots-aware, rate-limited adapter; expired pages are checked twice. |
| Reddit | Deferred pending permission | The official Data API requires OAuth and its current terms say commercial use requires a separate agreement. A profit-seeking sourcing bot should not assume personal API access covers this use. |
| Discogs | Skipped for gear sourcing | Its marketplace API and sales history concern cataloged music releases. Marketplace items must correspond to a Release page, so it is not a general synth/outboard marketplace. |
| Gearspace | Deferred pending permission | Classifieds are relevant, but no stable public listings API was found. Obtain written permission and confirm current `robots.txt` coverage before adding selectors. |
| Mercari | Not automated | Current prohibited-conduct policy disallows robots, spiders, crawlers, scrapers, and other automated interfaces not provided by Mercari. |
| OfferUp | Not automated | Current Terms section 7 disallows third-party apps without consent and automated collection or extraction. |
| Facebook Marketplace | Not automated | Meta requires express written permission for automated collection. Use native saved-search alerts and manually submit listing facts to the valuation pipeline. |

The compliant manual route is implemented by `manual_source.py` and
`scan_deals.py --manual-only --manual-json ...`; see
`manual_listings.example.json` for the input contract.

## Primary References

- Reddit Data API Terms: https://redditinc.com/policies/data-api-terms
- Discogs API Terms: https://support.discogs.com/hc/en-us/articles/360009334593-API-Terms-of-Use
- Discogs listing rules: https://support.discogs.com/hc/en-us/articles/360007622753-What-Is-A-Listing-Violation
- Mercari prohibited conduct: https://www.mercari.com/us/help_center/topics/account/policies/prohibited-conduct/
- OfferUp Terms: https://offerup.com/terms
- Meta Automated Data Collection Terms: https://www.facebook.com/legal/automated_data_collection_terms

## Expansion Rule

A new adapter must have a stable public API, feed, or HTML surface permitted by
the source's terms and `robots.txt`. It must normalize into the common listing
shape, identify its source in the composite dedupe key, support final status
revalidation, and use the shared decision/economics path. Unknown status is a
manual-verification signal; confirmed expiration is a rejection.
