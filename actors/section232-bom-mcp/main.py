"""Apify PPE + MCP Actor: DutyBOM.dev Section 232 (9903.82.03) BOM Calculator.

Runs in two seamless modes:
1. Apify Cloud Runtime (when `apify` package is installed & APIFY_IS_AT_HOME=1):
   Reads Actor input, invokes `dutybom_core.section232_engine`, records Pay-Per-Event
   charges via `Actor.charge()` (checking `event_charge_limit_reached`), and pushes
   results to the default Dataset.
2. Local Zero-Dependency CLI Mode (default for local dev & automated tests):
   `python3 main.py --input sample_input.json [--output out.json]`
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List


def _ensure_core_importable() -> Path:
    """Locate the directory containing `dutybom_core` safely in monorepo or container."""
    here = Path(__file__).resolve()
    for candidate in (here.parent, *here.parents):
        if (candidate / "dutybom_core").is_dir():
            if str(candidate) not in sys.path:
                sys.path.insert(0, str(candidate))
            return candidate
    raise ImportError("Could not locate 'dutybom_core' package in current or parent directories.")


_ensure_core_importable()

from dutybom_core.public_feeds import (  # noqa: E402
    build_federal_register_query_windows,
)
from dutybom_core.section232_engine import (  # noqa: E402
    audit_batch_bom_csv,
    audit_single_bom_response,
)

# Conservative single-object Apify Dataset payload ceiling (8 MiB < Apify's 9 MB limit)
MAX_DATASET_ITEM_BYTES = 8 * 1024 * 1024
DATASET_ENVELOPE_MARGIN_BYTES = 4096


def _assert_dataset_payload_within_limit(payload: Dict[str, Any]) -> None:
    """Validate serialized Dataset JSON size BEFORE incurring any Apify PPE charge."""
    payload_bytes = len(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    if payload_bytes + DATASET_ENVELOPE_MARGIN_BYTES > MAX_DATASET_ITEM_BYTES:
        raise ValueError(
            f"Serialized Dataset report size ({payload_bytes:,} bytes) exceeds the safe Apify single-object "
            f"Dataset limit ({MAX_DATASET_ITEM_BYTES:,} bytes / 8 MiB). Split your batch into smaller chunks "
            f"so each run's serialized report stays <= 8 MiB (0 PPE charges incurred)."
        )


class PPEChargeAdapter:
    """Clean adapter abstracting Apify Pay-Per-Event `Actor.charge()` with limit tracking."""

    def __init__(self, apify_actor: Any = None) -> None:
        self._actor = apify_actor
        self.ledger: List[Dict[str, Any]] = []
        self.charge_limit_reached: bool = False

    async def charge(self, event_name: str, count: int = 1) -> Dict[str, Any]:
        requested_count = int(count)
        actual_charged = requested_count
        limit_reached = False
        if self._actor is not None and hasattr(self._actor, "charge"):
            charge_res = await self._actor.charge(event_name=event_name, count=requested_count)
            limit_reached = bool(getattr(charge_res, "event_charge_limit_reached", False))
            raw_charged = getattr(charge_res, "charged_count", None)
            if raw_charged is not None and not isinstance(raw_charged, bool):
                actual_charged = int(raw_charged)
            if limit_reached:
                self.charge_limit_reached = True
        entry = {
            "event_name": event_name,
            "requested_count": requested_count,
            "charged_count": actual_charged,
            "count": actual_charged,
            "mode": "apify_cloud_ppe" if self._actor is not None else "local_dry_run",
            "event_charge_limit_reached": limit_reached,
        }
        self.ledger.append(entry)
        return entry


async def execute_actor_payload(
    actor_input: Dict[str, Any],
    charger: PPEChargeAdapter,
) -> Dict[str, Any]:
    """Core deterministic execution handler shared between Apify Cloud and local CLI."""
    if not isinstance(actor_input, dict):
        raise ValueError("Actor input must be a JSON object.")

    raw_mode = actor_input.get("mode")
    if raw_mode is None or raw_mode == "":
        mode = "single"
    elif isinstance(raw_mode, str):
        mode = raw_mode.strip().lower()
    else:
        raise ValueError(f"Unsupported mode: {raw_mode!r}. Expected 'single' or 'batch_csv'.")
    if mode not in ("single", "batch_csv"):
        raise ValueError(f"Unsupported mode: {raw_mode!r}. Expected 'single' or 'batch_csv'.")

    if mode == "batch_csv":
        csv_text = str(actor_input.get("csv_text") or "")
        if not csv_text.strip():
            raise ValueError("mode='batch_csv' requires non-empty 'csv_text'.")
        output = audit_batch_bom_csv(
            csv_text,
            default_section232_rate_pct=float(actor_input.get("section232_rate_pct", 25.0)),
            target_ratio_pct=float(actor_input.get("target_ratio_pct", 14.5)),
            polymer_density_ratio=float(actor_input.get("polymer_density_ratio", 0.45)),
        )
        charge_event = "batch-csv-audit"
    else:
        output = audit_single_bom_response(actor_input)
        charge_event = "sku-audit"

    if actor_input.get("include_fedreg_fixture", True):
        output["federal_register_reference_urls"] = build_federal_register_query_windows(
            "2026-04-01",
            "2026-05-31",
            chunk_days=31,
        )

    # Enforce <= 8 MiB Dataset payload ceiling BEFORE charging PPE so undeliverable reports are never billed
    _assert_dataset_payload_within_limit(output)
    await charger.charge(charge_event, count=1)

    actor_meta = {
        "actor_name": "section232-bom-mcp",
        "mcp_read_only_hint": False,
        "cloud_side_effects": ["apify_ppe_charge", "apify_dataset_write"],
        "ppe_charges": charger.ledger,
        "ppe_charge_limit_reached": charger.charge_limit_reached,
    }
    total_charged = sum(int(entry.get("charged_count", 0)) for entry in charger.ledger)
    if charger.charge_limit_reached and total_charged == 0:
        return {
            "status": "CHARGE_LIMIT_REACHED_UNPAID",
            "message": (
                "Apify Pay-Per-Event charge limit was reached with 0 billable events charged; "
                "paid audit report withheld. Increase your Apify maxTotalChargeUsd limit or run the offline MIT CLI."
            ),
            "compliance": output["compliance"],
            "actor_meta": actor_meta,
        }

    output["actor_meta"] = actor_meta
    return output


async def run_apify_cloud() -> None:
    from apify import Actor  # type: ignore

    async with Actor:
        actor_input = await Actor.get_input() or {}
        charger = PPEChargeAdapter(apify_actor=Actor)
        result = await execute_actor_payload(actor_input, charger)
        await Actor.push_data(result)
        if charger.charge_limit_reached:
            Actor.log.warning("Apify PPE event_charge_limit_reached=True; see actor_meta and status in Dataset output.")


def run_local_cli(input_path: str, output_path: str | None) -> Dict[str, Any]:
    in_p = Path(input_path)
    if output_path:
        out_p = Path(output_path)
        same_path = out_p.resolve() == in_p.resolve()
        same_inode = out_p.exists() and in_p.exists() and os.path.samefile(out_p, in_p)
        if same_path or same_inode:
            raise ValueError(
                f"--output ({output_path!r}) targets the same file as --input; "
                f"refusing to overwrite source input JSON (fail-closed)."
            )
    raw_text = in_p.read_text(encoding="utf-8")
    actor_input = json.loads(raw_text)
    charger = PPEChargeAdapter(apify_actor=None)
    result = asyncio.run(execute_actor_payload(actor_input, charger))
    serialized = json.dumps(result, indent=2, ensure_ascii=False)
    if output_path:
        Path(output_path).write_text(serialized, encoding="utf-8")
    else:
        print(serialized)
    return result


def main() -> None:
    if os.environ.get("APIFY_IS_AT_HOME") == "1":
        asyncio.run(run_apify_cloud())
        return

    parser = argparse.ArgumentParser(
        description="DutyBOM.dev Section 232 (9903.82.03) Apify/MCP Actor (Local CLI Test Mode)"
    )
    parser.add_argument(
        "--input",
        default=str(Path(__file__).resolve().parent / "sample_input.json"),
        help="Path to Actor JSON input file.",
    )
    parser.add_argument("--output", default=None, help="Optional path to write JSON output.")
    args = parser.parse_args()
    run_local_cli(args.input, args.output)


if __name__ == "__main__":
    main()
