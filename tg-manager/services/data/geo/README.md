# Offline city catalogue

Data source: [GeoNames geographical database](https://download.geonames.org/export/dump/),
`cities500.zip`, `countryInfo.txt`, `admin1CodesASCII.txt`, `admin2Codes.txt`,
`alternatenames/RU.zip` (Russian-language names within Russia),
downloaded 2026-11-21. Attribution: GeoNames, licensed under
[Creative Commons Attribution 4.0](https://creativecommons.org/licenses/by/4.0/).
GeoNames provides data as is, without guarantees of accuracy or completeness.

Coverage: settlements with population **greater than 500**, **or** administrative
seats through level PPLA4. This includes small district centres; it does not claim
to contain every village, neighbourhood, or settlement. Some administrative seats
have unknown population (stored as null). Population values are not census-year
comparisons. Administrative boundaries and names follow the source database.

`manifest.json` records coverage, source SHA-256, country counts and capital IDs.
Each country has one deterministic gzip JSON shard, loaded offline on demand.
GeoNames IDs remain stable canonical IDs (`gn:123`); generated slugs include the
ID to distinguish same-name settlements. Existing Infragram city slugs and
metadata are preserved for matched legacy cities. Unmatched legacy records have
`legacy:<country>:<slug>` IDs. Existing curated Tier-1 lists remain curated.

Rebuild from official extracts downloaded into a local directory:

```
python deploy/scripts/build_geo_catalog.py --source /tmp/geocatalog
```

The build does not perform network requests. Review data differences before
shipping an updated snapshot. The application needs no GeoNames network access.

Russian country labels in `country_names_ru.json` derive from the Debian
[iso-codes project](https://salsa.debian.org/iso-codes-team/iso-codes), LGPL-2.1-or-later;
see `ISO_CODES_COPYRIGHT.txt` and `LGPL-2.1.txt`. Existing Infragram labels take
precedence. The static translation JSON is build input and removes any runtime
dependency on system locales.
