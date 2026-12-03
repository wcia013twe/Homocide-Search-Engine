"""Validate a local review draft without writing case data."""
import hashlib

from research_app.coding_review import apply_coding_review
from research_app.gold_fields import GOLD_FIELDS, CODEBOOK_VERSION


def check(packet):
    names = tuple(n for n in GOLD_FIELDS if n != "case_id")
    profile, sources, decision = (packet[k] for k in ("profile", "sources", "decision"))
    if set(decision["fields"]) != set(names) or decision["codebook_version"] != CODEBOOK_VERSION:
        raise ValueError("Codebook mismatch")
    for source in sources.values():
        if hashlib.sha256(source["text"].encode()).hexdigest() != source["sha256"]:
            raise ValueError("Source hash mismatch")
    for field, selected in decision["fields"].items():
        for claim in profile.get(field, {}).get("claims", []):
            sid = claim["source_id"]
            if not claim["passage"].strip() or claim["passage"] not in sources[sid]["text"]:
                raise ValueError(f"Passage mismatch for {field}")
            if claim["claim_id"] in selected["claim_ids"]:
                role = ("victim" if field.startswith("Victim") or field == "NatureOfDeath"
                        else "offender" if field.startswith(("Offender", "If Offender")) else None)
                if sid not in selected["source_ids"] or (role and claim["subject_id"] != packet["subjects"][role]):
                    raise ValueError(f"Source or subject mismatch for {field}")
    return apply_coding_review(profile, sources, decision, names, excerpt_required_fields=names)
