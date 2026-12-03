"""Validate and transactionally publish one county's reviewed source manifest."""
import argparse
from datetime import date
import json
import os
from pathlib import Path
import unicodedata
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from research_app.investigation_tasks import connection
from research_app.jurisdiction import county_details, state_code


def validated_rows(manifest, state, county, year):
    code = state_code(state)
    place = county_details(county, code) if code else None
    if not place or not 1800 <= year <= 9999:
        raise ValueError("Unknown county, state, or incident year")
    if (state_code(manifest["state"]) != code or manifest["year"] != year
            or county_details(manifest["county"], code) != place):
        raise ValueError("Manifest and requested scope differ")
    if not isinstance(manifest["leads"], list):
        raise ValueError("Expected a leads array")

    rows = {}
    for entry in manifest["leads"]:
        name = " ".join(entry["victim_name"].split())
        incident_date = date.fromisoformat(entry["incident_date"])
        source = urlsplit(entry["source_url"])
        if (not name or incident_date.year != year or source.scheme not in ("http", "https")
                or not source.hostname or not entry["locator"].strip() or not entry["basis"].strip()):
            raise ValueError("Each lead needs a name, in-scope date, source, locator and basis")
        normalized = unicodedata.normalize("NFKC", name).casefold()
        identity = uuid5(NAMESPACE_URL, f"iph/{place[0]}/{incident_date}/{normalized}")
        lead_id = f"{code}-{year}-{identity.hex}"
        if lead_id in rows:
            raise ValueError(f"Duplicate candidate in manifest: {name}")
        rows[lead_id] = (lead_id, name, code, place[2].removesuffix(" County"), year)
    return rows


def publish(rows):
    inserted = 0
    with connection() as conn, conn.transaction():
        for lead_id, values in sorted(rows.items()):
            saved = conn.execute("""
                INSERT INTO research_leads (lead_id, victim_name, state, county, year)
                VALUES (%s, %s, %s, %s, %s) ON CONFLICT (lead_id) DO NOTHING
                RETURNING lead_id
            """, values).fetchone()
            inserted += int(saved is not None)
            if saved is None:
                found = conn.execute("""
                    SELECT lead_id, victim_name, state, county, year
                    FROM research_leads WHERE lead_id = %s
                """, (lead_id,)).fetchone()
                if tuple(found.values()) != values:
                    raise ValueError(f"Existing lead differs: {lead_id}. Reconcile the manifest.")
        verified = conn.execute("""
            SELECT lead_id, victim_name, state, county, year, status FROM research_lead_queue
            WHERE lead_id = ANY(%s) ORDER BY lead_id
        """, (list(rows),)).fetchall()
        if len(verified) != len(rows):
            raise ValueError("Published rows did not reconcile to the queue")
    return {"inserted": inserted, "existing": len(rows) - inserted, "verified": verified}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--state", required=True)
    parser.add_argument("--county", required=True)
    parser.add_argument("--year", required=True, type=int)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    rows = validated_rows(json.loads(args.manifest.read_text(encoding="utf-8")),
                          args.state, args.county, args.year)
    if not args.publish:
        print(json.dumps({"validated": len(rows), "lead_ids": list(rows)}))
        return
    if not os.environ.get("HR_RESEARCH_CHECKPOINT_DSN") and not os.environ.get("HR_LAKEBASE_ENDPOINT"):
        from scripts.run_deployed_local import configure
        configure()
    print(json.dumps(publish(rows), indent=2))


if __name__ == "__main__":
    main()
