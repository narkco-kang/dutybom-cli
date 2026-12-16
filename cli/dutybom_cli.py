#!/usr/bin/env python3
"""DutyBOM.dev Open-Source MIT CLI.

Subcommands:
  section232    Evaluate a single SKU against Section 232 9903.82.03 (<15.0% safe harbor)
  batch-csv     Audit a multi-SKU BOM CSV (50-1,000+ SKUs) + export CSMS CSV & SHA-256
  eu-uhf        Optimize EU 2026 EUR 3/item + EUR 2/line UHF parcel consolidation from CSV
  bigquery-sql  Generate CC BY 4.0 BigQuery patents-public-data USRE/citation SQL (zero scraping)
  fedreg-query  Build keyless federalregister.gov/api/v1 query windows (or parse offline fixture)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dutybom_core.eu2026_uhf_engine import audit_eu2026_csv  # noqa: E402
from dutybom_core.public_feeds import (  # noqa: E402
    OFFLINE_FEDERAL_REGISTER_FIXTURE,
    build_bigquery_citation_tree_sql,
    build_bigquery_usre_family_sql,
    build_federal_register_query_windows,
    parse_federal_register_response,
)
from dutybom_core.section232_engine import (  # noqa: E402
    audit_batch_bom_csv,
    audit_single_bom_response,
)


def _cmd_section232(args: argparse.Namespace) -> int:
    payload = {
        "sku": args.sku,
        "product_name": args.product_name,
        "wco_hs6": args.wco_hs6,
        "steel_g": args.steel_g,
        "aluminum_g": args.aluminum_g,
        "copper_g": args.copper_g,
        "other_metal_g": args.other_metal_g,
        "non_metal_g": args.non_metal_g,
        "packaging_g": args.packaging_g,
        "accessory_g": args.accessory_g,
        "applicable_metals": args.applicable_metals,
        "aluminum_smelt_cast_country": args.aluminum_smelt_cast_country,
        "non_russian_aluminum_attested": (True if args.non_russian_aluminum_attested else None),
        "customs_value_usd": args.customs_value_usd,
        "section232_rate_pct": args.rate_pct,
        "target_ratio_pct": args.target_ratio_pct,
        "polymer_density_ratio": args.polymer_density_ratio,
    }
    res = audit_single_bom_response(payload)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def _reject_path_collision(
    path_a: Path | str | None,
    path_b: Path | str | None,
    label_a: str,
    label_b: str,
) -> None:
    if not path_a or not path_b:
        return
    p_a = Path(path_a)
    p_b = Path(path_b)
    same_path = p_a.resolve() == p_b.resolve()
    same_inode = p_a.exists() and p_b.exists() and os.path.samefile(p_a, p_b)
    if same_path or same_inode:
        raise ValueError(
            f"{label_b} ({str(path_b)!r}) targets the same file as {label_a}; "
            f"refusing to overwrite target file (fail-closed)."
        )


def _cmd_batch_csv(args: argparse.Namespace) -> int:
    csv_path = Path(args.csv)
    _reject_path_collision(csv_path, args.out_csv, "--csv input", "--out-csv")
    _reject_path_collision(csv_path, args.out_json, "--csv input", "--out-json")
    _reject_path_collision(args.out_csv, args.out_json, "--out-csv", "--out-json")
    csv_text = csv_path.read_text(encoding="utf-8")
    res = audit_batch_bom_csv(
        csv_text,
        default_section232_rate_pct=args.rate_pct,
        target_ratio_pct=args.target_ratio_pct,
        polymer_density_ratio=args.polymer_density_ratio,
    )
    if args.out_csv:
        Path(args.out_csv).write_text(res["audit_csv"], encoding="utf-8")
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    # Print compact summary to stdout unless --full-json is requested
    if args.full_json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(
            json.dumps(
                {
                    "compliance": res["compliance"],
                    "reproducibility": res["reproducibility"],
                    "summary": res["summary"],
                    "out_csv": args.out_csv,
                    "out_json": args.out_json,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    return 0


def _cmd_eu_uhf(args: argparse.Namespace) -> int:
    csv_path = Path(args.csv)
    _reject_path_collision(csv_path, args.out_csv, "--csv input", "--out-csv")
    _reject_path_collision(csv_path, args.out_json, "--csv input", "--out-json")
    _reject_path_collision(args.out_csv, args.out_json, "--out-csv", "--out-json")
    csv_text = csv_path.read_text(encoding="utf-8")
    res = audit_eu2026_csv(
        csv_text,
        period_days=args.period_days,
    )
    if args.out_csv:
        Path(args.out_csv).write_text(res["audit_csv"], encoding="utf-8")
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.full_json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(
            json.dumps(
                {
                    "compliance": res["compliance"],
                    "reproducibility": res["reproducibility"],
                    "summary": res["summary"],
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    return 0


def _cmd_bigquery_sql(args: argparse.Namespace) -> int:
    if args.mode == "citations":
        res = build_bigquery_citation_tree_sql(args.publication)
    else:
        res = build_bigquery_usre_family_sql(args.publication)
    if args.sql_only:
        print(res["standard_sql"])
    else:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def _cmd_fedreg_query(args: argparse.Namespace) -> int:
    windows = build_federal_register_query_windows(
        args.start_date,
        args.end_date,
        chunk_days=args.chunk_days,
    )
    out = {
        "query_windows": windows,
        "offline_fixture_preview": parse_federal_register_response(OFFLINE_FEDERAL_REGISTER_FIXTURE),
    }
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dutybom",
        description=(
            "DutyBOM.dev CLI — Section 232 9903.82.03 (<15%) BOM Calculator, "
            "EU 2026 EUR 3+2 UHF Optimizer & CC BY 4.0 BigQuery Patent SQL Generator "
            "(Informational engineering tool only — NOT licensed customs business)."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p232 = sub.add_parser("section232", help="Evaluate single SKU for Section 232 9903.82.03 <15.0% safe harbor.")
    p232.add_argument("--sku", default="SKU-001")
    p232.add_argument("--product-name", default="")
    p232.add_argument("--wco-hs6", required=True, help="6-digit WCO HS reference code.")
    p232.add_argument("--steel-g", type=float, default=0.0)
    p232.add_argument("--aluminum-g", type=float, default=0.0)
    p232.add_argument("--copper-g", type=float, default=0.0)
    p232.add_argument("--other-metal-g", type=float, default=0.0)
    p232.add_argument("--non-metal-g", type=float, required=True)
    p232.add_argument("--packaging-g", type=float, default=0.0)
    p232.add_argument("--accessory-g", type=float, default=0.0)
    p232.add_argument("--applicable-metals", default=None, help="Comma-separated subset of steel,aluminum,copper.")
    p232.add_argument(
        "--aluminum-smelt-cast-country",
        default=None,
        help="ISO country code of aluminum smelt & cast origin (required when aluminum_g > 0; RU/Russia excluded).",
    )
    p232.add_argument(
        "--non-russian-aluminum-attested",
        action="store_true",
        help="Explicitly attest aluminum content is non-Russian smelt & cast origin.",
    )
    p232.add_argument("--customs-value-usd", type=float, default=50.0)
    p232.add_argument("--rate-pct", type=float, default=25.0)
    p232.add_argument("--target-ratio-pct", type=float, default=14.5)
    p232.add_argument("--polymer-density-ratio", type=float, default=0.45)
    p232.set_defaults(func=_cmd_section232)

    pbatch = sub.add_parser("batch-csv", help="Audit 50-1,000+ SKUs from BOM CSV with SHA-256 fingerprint.")
    pbatch.add_argument("--csv", required=True, help="Input BOM CSV path.")
    pbatch.add_argument("--out-csv", default=None, help="Optional output CSMS audit CSV path.")
    pbatch.add_argument("--out-json", default=None, help="Optional output full JSON path.")
    pbatch.add_argument("--rate-pct", type=float, default=25.0)
    pbatch.add_argument("--target-ratio-pct", type=float, default=14.5)
    pbatch.add_argument("--polymer-density-ratio", type=float, default=0.45)
    pbatch.add_argument("--full-json", action="store_true")
    pbatch.set_defaults(func=_cmd_batch_csv)

    peu = sub.add_parser("eu-uhf", help="Audit EU 2026 EUR 3/item + EUR 2/line UHF parcel consolidation CSV.")
    peu.add_argument("--csv", required=True, help="Input EU orders CSV path.")
    peu.add_argument("--period-days", type=int, default=30)
    peu.add_argument("--out-csv", default=None)
    peu.add_argument("--out-json", default=None)
    peu.add_argument("--full-json", action="store_true")
    peu.set_defaults(func=_cmd_eu_uhf)

    pbq = sub.add_parser("bigquery-sql", help="Generate CC BY 4.0 BigQuery patents-public-data SQL (zero scraping).")
    pbq.add_argument("--publication", required=True, help="e.g., US-10456789-B2 or US-RE48123-E1")
    pbq.add_argument("--mode", choices=["usre-family", "citations"], default="usre-family")
    pbq.add_argument("--sql-only", action="store_true")
    pbq.set_defaults(func=_cmd_bigquery_sql)

    pfr = sub.add_parser("fedreg-query", help="Build keyless federalregister.gov/api/v1 query URLs & fixture preview.")
    pfr.add_argument("--start-date", default="2026-04-01")
    pfr.add_argument("--end-date", default="2026-05-31")
    pfr.add_argument("--chunk-days", type=int, default=30)
    pfr.set_defaults(func=_cmd_fedreg_query)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
