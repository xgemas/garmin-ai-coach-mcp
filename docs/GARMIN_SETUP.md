# Optional Garmin synchronization

The project works with local FIT, TCX, GPX, and documented CSV files without a Garmin
API key. Live synchronization is optional and disabled by default.

## Use access permitted for your own account

Garmin documents a [Personal API](https://developer.garmin.com/gc-developer-program/personal/personal-api/)
for access to an individual's own data. Its [FAQ](https://developer.garmin.com/gc-developer-program/personal/personal-faq/)
distinguishes that route from business integrations serving multiple end users.
Do not treat this repository as permission to operate a multi-user Garmin service.
Account eligibility, region, terms, and available endpoints must be checked with Garmin.

Garmin's documented flow uses a self-generated Personal API key to obtain an OAuth
access token. Tokens last at most 24 hours; refresh tokens are not supported.
Create and protect your own key through Garmin's official interface. No Garmin
password or account credentials are included in this repository. Never paste a key
into an issue, pull request, tool argument, or committed configuration.

## Local setup

1. Copy `.env.example` to the ignored `.env`.
2. Obtain any required API permission directly from Garmin for your own use.
3. Set `COACH_GARMIN_ENABLED=true` and `COACH_GARMIN_PERSONAL_API_KEY` privately.
4. Select `COACH_GARMIN_REGION=com` or `cn` as appropriate for your permitted endpoint.
5. Initialize your own database and try a small explicit date range:

```bash
garmin-coach sync --start 2026-11-01 --end 2026-11-03
garmin-coach status
```

Dates are examples. Review missingness, units, and source warnings before using
results for coaching. The community validation uses synthetic HTTP responses;
your account's live access and real-device variants must be checked separately.

## Adapter behaviour

`providers.py` calls fixed Personal API hosts and supported read endpoints.
Authentication is its only POST. Tokens stay in memory. Requests are bounded,
paced conservatively, and do not follow redirects or inherit proxy settings.
Unexpected response structures fail rather than being silently reinterpreted.
See Garmin's [current API documentation](https://developer.garmin.com/gc-developer-program/personal/swagger-docs/)
before relying on a particular contract. The adapter may need updates if that
contract changes; successful installation does not establish API entitlement.

Activity summaries are imported without original FIT files by default. Add
`--with-fit` to retrieve originals and detailed samples where permitted. Long date
ranges use bounded, resumable windows:

```bash
garmin-coach sync --start 2026-01-01 --end 2026-02-28 --with-fit
garmin-coach sync --resume --with-fit
```

Keep the original FIT setting when resuming. Previously committed files remain
available after later failures. Source hashes and semantic identity deduplicate
repeated imports. Existing corrected non-null measurements are preserved with
conflict warnings; automatic correction reconciliation is not implemented.

## Interpretation and limits

The normalization expects documented metric units. It does not guess conversions
when a value is implausible. Invalid optional measurements remain absent from
normalized tables with warnings while original data is retained privately.
Garmin overnight HRV and manual RMSSD remain separate series. Multisport parents
are omitted when child activities are requested to avoid double counting.
Daily monitoring FIT variants and some localized exports are not yet supported.

No scraping provider, Garmin account-write operation, webhook listener, commercial
consent flow, or shared multi-user hosting service is supplied by this repository.
