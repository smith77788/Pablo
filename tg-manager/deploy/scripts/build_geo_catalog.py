#!/usr/bin/env python3
"""Build the offline GeoNames catalogue from downloaded official extracts.

Usage: python deploy/scripts/build_geo_catalog.py --source /tmp/geocatalog
No network is used. GeoNames cities500: population >500 OR administrative seats
through PPLA4. Source: https://download.geonames.org/export/dump/ (CC BY 4.0).
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
import unicodedata
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "services/data/geo")
    args = parser.parse_args()
    from services import geo_data as legacy

    localized = {}
    alternate_path = args.source / "RU.zip"
    if alternate_path.exists():
        with (
            zipfile.ZipFile(alternate_path) as archive,
            archive.open("RU.txt") as stream,
        ):
            for raw in stream:
                p = raw.decode("utf-8").rstrip("\n").split("\t")
                if len(p) < 8 or p[2] != "ru" or p[7] == "1":
                    continue
                priority = (p[4] == "1", p[5] != "1", p[6] != "1")
                if p[1] not in localized or priority > localized[p[1]][0]:
                    localized[p[1]] = (priority, p[3])

    def native(geoname_id, fallback):
        return localized.get(geoname_id, (None, fallback))[1]

    country_names_path = ROOT / "services/data/geo/country_names_ru.json"
    country_names = (
        json.loads(country_names_path.read_text())
        if country_names_path.exists()
        else {}
    )
    countries = {}
    for line in (args.source / "countryInfo.txt").read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        p = line.split("\t")
        countries[p[0].lower()] = {
            "name": p[4],
            "native": legacy.COUNTRY_NATIVE_RU.get(
                p[0].lower(), country_names.get(p[0].lower(), native(p[16], p[4]))
            ),
            "continent": p[8],
            "language": p[15].split(",")[0].split("-")[0] or "en",
        }
    admins = []
    native_admins = []
    for filename in ("admin1CodesASCII.txt", "admin2Codes.txt"):
        native_admins.append(
            {
                p[0]: native(p[3], p[1])
                for line in (args.source / filename).read_text().splitlines()
                if len(p := line.split("\t")) >= 4
            }
        )
        admins.append(
            {
                p[0]: p[1]
                for line in (args.source / filename).read_text().splitlines()
                if len(p := line.split("\t")) >= 2
            }
        )
    originals = {}
    # Prefer country-specific metadata over cross-country thematic lists.
    for name in (
        "RUSSIA_CITIES",
        "UKRAINE_CITIES",
        "BELARUS_CITIES",
        "CIS_CITIES",
        "DACH_CITIES",
        "LATAM_CITIES",
        "EUROPE_CAPITALS",
        "WORLD_CAPITALS",
        "TIER1_GLOBAL",
    ):
        for city in getattr(legacy, name):
            originals.setdefault(
                (city["country_code"].lower(), city["city_slug"]), city
            )
    rows = {}
    aliases = {}
    with (
        zipfile.ZipFile(args.source / "cities500.zip") as archive,
        archive.open("cities500.txt") as stream,
    ):
        for raw in stream:
            p = raw.decode("utf-8").rstrip("\n").split("\t")
            code = p[8].lower()
            if code not in countries:
                continue
            country = countries[code]
            ascii_slug = (
                re.sub(
                    "[^a-z0-9]+",
                    "_",
                    unicodedata.normalize("NFKD", p[2])
                    .encode("ascii", "ignore")
                    .decode()
                    .lower(),
                ).strip("_")
                or "city"
            )
            a1 = ".".join((p[8], p[10]))
            a2 = ".".join((a1, p[11]))
            names = list(dict.fromkeys([p[1], p[2], *p[3].split(",")]))
            row = {
                "city": p[2] or p[1],
                "city_native": native(p[0], p[1]),
                "city_slug": f"{ascii_slug}_gn_{p[0]}",
                "city_id": f"gn:{p[0]}",
                "country": country["name"],
                "country_native": country["native"],
                "country_code": code,
                "region": admins[0].get(a1, ""),
                "region_native": native_admins[0].get(a1, ""),
                "region_code": a1,
                "district": admins[1].get(a2, ""),
                "district_native": native_admins[1].get(a2, ""),
                "district_code": a2,
                "language": country["language"],
                "timezone": p[17],
                "population": int(p[14]) or None,
                "admin_level": p[7],
                "latitude": float(p[4]),
                "longitude": float(p[5]),
                "aliases": names,
            }
            rows.setdefault(code, []).append(row)
            for name in names:
                aliases.setdefault((code, name.casefold()), []).append(row)
    matched = set()
    for (code, slug), old in originals.items():
        candidates = {
            r["city_id"]: r
            for name in (old["city"], old.get("city_native", ""))
            for r in aliases.get((code, name.casefold()), [])
        }
        ranked = sorted(
            candidates.values(),
            key=lambda r: (r["region"] == old.get("region"), r["population"] or 0),
            reverse=True,
        )
        if ranked:
            row = ranked[0]
            if row["city_id"] in matched:
                continue
            matched.add(row["city_id"])
            row.update(old)
            row["population"] = legacy.city_population(slug) or row["population"]
        else:
            row = dict(
                old,
                city_id=f"legacy:{code}:{slug}",
                population=legacy.city_population(slug),
                country_native=countries.get(code, {}).get("native", old["country"]),
                admin_level="",
                aliases=[old["city"], old.get("city_native", "")],
            )
            rows.setdefault(code, []).append(row)
    args.output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": 1,
        "source": "GeoNames cities500",
        "source_url": "https://download.geonames.org/export/dump/",
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "coverage": "Population >500 or administrative seats through PPLA4; not every settlement.",
        "localized_source": "GeoNames alternateNames/RU.zip (Russian names within Russia)"
        if localized
        else None,
        "source_sha256": hashlib.sha256(
            (args.source / "cities500.zip").read_bytes()
        ).hexdigest(),
        "countries": {},
    }
    manifest["sources_sha256"] = {
        name: hashlib.sha256((args.source / name).read_bytes()).hexdigest()
        for name in (
            "cities500.zip",
            "countryInfo.txt",
            "admin1CodesASCII.txt",
            "admin2Codes.txt",
            "RU.zip",
        )
        if (args.source / name).exists()
    }
    manifest["legacy_records"] = [
        r
        for records in rows.values()
        for r in records
        if (r["country_code"], r["city_slug"]) in originals
    ]
    for code, records in sorted(rows.items()):
        records.sort(key=lambda r: (-(r["population"] or 0), r["city_id"]))
        data = json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode()
        (args.output / f"{code}.json.gz").write_bytes(gzip.compress(data, mtime=0))
        manifest["countries"][code] = dict(
            countries.get(code, {}),
            count=len(records),
            capitals=[r["city_id"] for r in records if r["admin_level"] == "PPLC"],
            capital_records=[r for r in records if r["admin_level"] == "PPLC"],
        )
    (args.output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    )
    print(
        f"Built {sum(c['count'] for c in manifest['countries'].values())} records in {len(rows)} country shards"
    )


if __name__ == "__main__":
    main()
