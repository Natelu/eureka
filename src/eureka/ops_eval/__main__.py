"""Usage: PYTHONPATH=src python -m eureka.ops_eval --help"""
import argparse
import json
import os

from .runner import compare, load_suite


def persist_report(dsn, tenant_id, installation_id, report):
    """Write a sanitized report using a separately provisioned evaluation writer role."""
    import psycopg
    from psycopg.types.json import Jsonb

    with psycopg.connect(dsn, connect_timeout=4, options="-c statement_timeout=5000") as conn:
        conn.execute(
            "INSERT INTO eureka_ops.eval_runs "
            "(tenant_id, installation_id, run_id, suite, baseline, candidate, created_at, summary, cases) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id, installation_id, report["run_id"], report["suite"], report["baseline"],
             report["candidate"], report["created_at"], Jsonb(report["summary"]), Jsonb(report["cases"])),
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compare two builds using synthetic regression scenarios.")
    parser.add_argument("--suite", required=True)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--profile", default="local", help="evaluation environment/configuration label")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=30, help="seconds per attempt (maximum 180)")
    parser.add_argument("--budget", type=int, default=240, help="whole-suite wall budget, seconds (maximum 1800)")
    parser.add_argument("--persist", action="store_true", help="write to the explicitly scoped evaluation database")
    parser.add_argument("--tenant")
    parser.add_argument("--installation")
    parser.add_argument("--runner", nargs=argparse.REMAINDER, required=True,
                        help="trusted runner argv; must be the last option (never loaded from the suite)")
    args = parser.parse_args(argv)
    dsn = os.environ.get("EUREKA_EVAL_DATABASE_URL") if args.persist else None
    if args.persist and not all((dsn, args.tenant, args.installation)):
        parser.error("--persist requires EUREKA_EVAL_DATABASE_URL and explicit --tenant and --installation")
    try:
        suite = load_suite(args.suite)
        report = compare(suite, args.baseline, args.candidate, args.runner, repeats=args.repeats,
                         timeout=args.timeout, budget=args.budget, profile=args.profile)
    except (ValueError, OSError, RecursionError):
        parser.error("invalid or unreadable suite, target, runner or budget")
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    if dsn:
        try:
            persist_report(dsn, args.tenant, args.installation, report)
        except Exception:
            # Connection/adapter exceptions may expose deployment details. Stdout
            # still carries the report so the operator can store and retry manually.
            parser.exit(4, "evaluation database write failed; report remains on stdout\n")
    if report["summary"]["invalid"]:
        return 3
    return 0 if report["summary"]["release_eligible"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
