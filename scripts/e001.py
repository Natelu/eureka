"""Offline comparison of sanitized observations with the E-001 test inventory."""
import argparse
import json
from pathlib import Path

# actor, expected observation. A and B use distinct delegated grants.
CASES = {
    "C06.bot_member": ("A", "found"),
    "C06.bot_absent": ("A", "found"),
    "C06.shared": ("B", "found"),
    "C06.nonmember": ("B", "hidden"),
    "C07.before_join": ("A", "found"),
    "C07.after_join": ("A", "found"),
    "C07.bot_absent": ("A", "found"),
    "C07.shared": ("B", "found"),
    "C07.nonmember": ("B", "hidden"),
    "C08.keyword": ("A", "found"),
    "C08.shared": ("B", "found"),
    "C08.nonmember": ("B", "hidden"),
    "C09.private": ("A", "found"),
    "C09.private_hidden": ("B", "hidden"),
    "C09.shared": ("B", "found"),
    "C04.revoked": ("A", "revoked"),
}
OUTCOMES = {"found", "empty", "acl_denied", "revoked", "partial", "rate_limited",
            "unsupported", "error", "unverified"}


def page_outcome(pages):
    """Reduce ordered, sanitized pages from a successful scoped marker query."""
    if not isinstance(pages, list) or not pages:
        raise ValueError
    found = False
    for index, page in enumerate(pages):
        if not isinstance(page, dict) or set(page) != {"marker_seen", "has_more"}:
            raise ValueError
        if not all(type(value) is bool for value in page.values()):
            raise ValueError
        if not page["has_more"] and index != len(pages) - 1:
            raise ValueError
        found |= page["marker_seen"]
    if found:
        return "found"
    return "partial" if pages[-1]["has_more"] else "empty"


def evaluate(records):
    if not isinstance(records, list):
        raise ValueError
    results = dict.fromkeys(CASES, "MISSING")
    for row in records:
        if not isinstance(row, dict) or set(row) not in (
            {"case", "actor", "outcome"}, {"case", "actor", "pages"}
        ):
            raise ValueError
        case, actor = row["case"], row["actor"]
        outcome = page_outcome(row["pages"]) if "pages" in row else row["outcome"]
        if not all(isinstance(x, str) for x in (case, actor, outcome)):
            raise ValueError
        if case not in CASES or results[case] != "MISSING" or outcome not in OUTCOMES:
            raise ValueError
        expected_actor, expected = CASES[case]
        if actor != expected_actor:
            results[case] = "IDENTITY_FAILURE"
        elif outcome in {"partial", "rate_limited", "unsupported", "error", "unverified"}:
            results[case] = "INCONCLUSIVE"
        elif outcome == expected or (expected == "hidden" and outcome in {"empty", "acl_denied"}):
            results[case] = "MATCH"
        else:
            results[case] = "MISMATCH"
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path, nargs="?")
    args = parser.parse_args()
    if args.observations is None:
        print(json.dumps([dict(case=c, actor=a, outcome="unverified")
                          for c, (a, _) in CASES.items()], indent=2))
        return 0
    try:
        results = evaluate(json.loads(args.observations.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        parser.exit(2, "Invalid observation file. Check schema and case identifiers.\n")
    print(json.dumps(results, indent=2))
    return int(any(status != "MATCH" for status in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
