"""Apify PPE + MCP Actor: DutyBOM.dev EU 2026 (€3 Duty + €2 UHF) Consolidation Auditor.

Supports both Apify Cloud Runtime (`Actor.charge()` PPE with `event_charge_limit_reached`
handling) and zero-dependency Local CLI Test Mode:
`python3 main.py --input sample_input.json [--output out.json]`

Privacy note: Unlike the hosted web UI (which strips extra columns and pseudonymizes IOSS
identifiers locally in the browser), this Apify cloud Actor receives whatever `ioss_number`
or `csv_text` is submitted to Apify. For confidential or raw-IOSS audits, submit synthetic
format-valid IOSS placeholders (e.g., `IM0000000001`) or use the offline MIT CLI
(`python3 cli/dutybom_cli.py eu-uhf`).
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

from dutybom_core.eu2026_uhf_engine import (  # noqa: E402
    _resolve_uhf_regime,
    audit_eu2026_csv,
    audit_eu2026_orders,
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
    if not isinstance(actor_input, dict):
        raise ValueError("Actor input must be a JSON object.")

    raw_mode = actor_input.get("mode")
    if raw_mode is None or raw_mode == "":
        mode = "orders_json"
    elif isinstance(raw_mode, str):
        mode = raw_mode.strip().lower()
    else:
        raise ValueError(f"Unsupported mode: {raw_mode!r}. Expected 'orders_json' or 'batch_csv'.")
    if mode not in ("orders_json", "batch_csv"):
        raise ValueError(f"Unsupported mode: {raw_mode!r}. Expected 'orders_json' or 'batch_csv'.")

    raw_period = actor_input.get("period_days", 30)
    if isinstance(raw_period, bool) or not isinstance(raw_period, int):
        raise ValueError(f"period_days must be a positive integer (got {raw_period!r}).")
    period_days = raw_period

    raw_uhf_regime = actor_input.get("uhf_regime", "standard_direct_2eur")
    uhf_regime, _ = _resolve_uhf_regime(raw_uhf_regime)

    if mode == "batch_csv":
        csv_text = str(actor_input.get("csv_text") or "")
        if not csv_text.strip():
            raise ValueError("mode='batch_csv' requires non-empty 'csv_text'.")
        output = audit_eu2026_csv(csv_text, period_days=period_days, uhf_regime=uhf_regime)
        await charger.charge("batch-eu-csv-audit", count=1)
    else:
        items = actor_input.get("items") or []
        output = audit_eu2026_orders(items, period_days=period_days, uhf_regime=uhf_regime)
        order_count = max(1, output["summary"]["total_orders"])
        await charger.charge("order-audit", count=order_count)

    output["actor_meta"] = {
        "actor_name": "eu2026-uhf-auditor-mcp",
        "mcp_read_only_hint": False,
        "cloud_side_effects": ["apify_ppe_charge", "apify_dataset_write"],
        "ioss_privacy_notice": (
            "Unlike the hosted web UI (which pseudonymizes IOSS locally in the browser), "
            "this Apify cloud Actor receives whatever ioss_number or csv_text is submitted to Apify. "
            "Use synthetic format-valid placeholders (e.g., IM0000000001) or the offline MIT CLI "
            "(python3 cli/dutybom_cli.py eu-uhf) for confidential or raw-IOSS audits."
        ),
        "ppe_charges": charger.ledger,
        "ppe_charge_limit_reached": charger.charge_limit_reached,
    }
    return output


async def run_apify_cloud() -> None:
    from apify import Actor  # type: ignore

    async with Actor:
        actor_input = await Actor.get_input() or {}
        charger = PPEChargeAdapter(apify_actor=Actor)
        result = await execute_actor_payload(actor_input, charger)
        await Actor.push_data(result)
        if charger.charge_limit_reached:
            Actor.log.warning("Apify PPE event_charge_limit_reached=True; completed current calculation gracefully.")


def run_local_cli(input_path: str, output_path: str | None) -> Dict[str, Any]:
    raw_text = Path(input_path).read_text(encoding="utf-8")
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
        description="DutyBOM.dev EU 2026 (€3 + €2 UHF) Apify/MCP Actor (Local CLI Test Mode)"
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
