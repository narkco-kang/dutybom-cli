"""Deterministic EU 2026 (EUR 3/item + EUR 2/line UHF) Parcel Consolidation & PID/IOSS Auditor.

Models:
- 2026-07-01: Council Reg (EU) 2026/382 abolishes EUR 150 de minimis exemption and applies
  transitional EUR 3.00 flat duty per customs item/category line on consignments <= EUR 150.
- 2026-11-01: Adds EUR 2.00 per declared customs line Union Handling Fee (UHF) + mandatory
  Product Identifiers (PIDs: GTIN/EAN/internal PID) & IOSS validation.

Calculates:
1. Raw unconsolidated customs fee bleed when multi-variant SKUs sharing the same 6-digit WCO
   HS reference & origin are declared as separate customs lines.
2. Line-consolidated optimized customs fee after grouping identical (order_id, wco_hs6, origin).
3. Both Full Line-Consolidation Savings (EUR 3 + EUR 2 = EUR 5 per eliminated redundant line)
   and Conservative UHF-Only Savings (EUR 2 per eliminated redundant line, if carrier/customs
   still assesses EUR 3 per distinct SKU/variant).
4. Missing PID, missing/malformed IOSS, and > EUR 150 consignment threshold flags.
5. Monthly EUR savings projection + deterministic SHA-256 fingerprint & exportable CSV.
"""

from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Sequence

from .compliance import (
    MANDATORY_DISCLAIMER_SHORT,
    build_compliance_envelope,
    compute_sha256,
    normalize_wco_hs6,
    sanitize_csv_cell,
)

EU_FLAT_DUTY_EUR = Decimal("3.00")
EU_UHF_PER_LINE_EUR = Decimal("2.00")
EU_LOW_VALUE_CAP_EUR = Decimal("150.00")
IOSS_PATTERN = re.compile(r"^IM[0-9]{10}$", re.IGNORECASE)


def _dec(val: Any, default: str = "0", *, field_name: str = "numeric field") -> Decimal:
    if val is None or val == "":
        return Decimal(default)
    if isinstance(val, bool):
        raise ValueError(f"Invalid boolean value for {field_name}.")
    try:
        dec = val if isinstance(val, Decimal) else Decimal(str(val).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid numeric value for {field_name}: {val!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite numeric value (NaN/Infinity) is not allowed for {field_name}.")
    return dec


def _q2(val: Decimal) -> float:
    return float(val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _validate_ioss(ioss_number: str) -> str:
    cleaned = (ioss_number or "").strip()
    if not cleaned:
        return "MISSING_IOSS"
    if not IOSS_PATTERN.match(cleaned):
        return "INVALID_IOSS_FORMAT"
    return "VALID"


def audit_eu2026_orders(
    items: Sequence[Dict[str, Any]],
    *,
    flat_duty_eur: float | Decimal = EU_FLAT_DUTY_EUR,
    uhf_per_line_eur: float | Decimal = EU_UHF_PER_LINE_EUR,
    period_days: int = 30,
) -> Dict[str, Any]:
    """Audit a batch of EU e-commerce order line items for 2026 EUR 3 + EUR 2 consolidation."""
    if not isinstance(items, (list, tuple)) or not items:
        raise ValueError("At least one EU order line item is required.")

    duty_rate = _dec(flat_duty_eur, field_name="flat_duty_eur")
    uhf_rate = _dec(uhf_per_line_eur, field_name="uhf_per_line_eur")
    if duty_rate < Decimal("0") or uhf_rate < Decimal("0"):
        raise ValueError("flat_duty_eur and uhf_per_line_eur must be >= 0.")
    if isinstance(period_days, bool) or not isinstance(period_days, int) or period_days <= 0:
        raise ValueError(f"period_days must be a positive integer (got {period_days!r}).")

    orders_map: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    order_sequence: List[str] = []

    for idx, raw in enumerate(items):
        if not isinstance(raw, dict):
            raise ValueError(f"EU order item at index {idx} must be a JSON object.")
        oid = str(raw.get("order_id") or "ORDER-001").strip()
        if oid not in orders_map:
            order_sequence.append(oid)
        hs6, _, truncated = normalize_wco_hs6(str(raw.get("wco_hs6") or raw.get("hs6") or "610910"))
        qty_dec = _dec(raw.get("quantity", 1), field_name=f"items[{idx}].quantity")
        if qty_dec <= Decimal("0") or qty_dec != qty_dec.to_integral_value():
            raise ValueError(
                f"Order '{oid}' has invalid quantity {raw.get('quantity')!r}; quantity must be a positive integer."
            )
        qty = int(qty_dec)
        unit_val = _dec(raw.get("unit_value_eur", 0), field_name=f"items[{idx}].unit_value_eur")
        if unit_val < Decimal("0"):
            raise ValueError(f"Order '{oid}' has negative unit_value_eur.")

        pid = str(raw.get("pid") or raw.get("gtin") or raw.get("ean") or "").strip()
        ioss = str(raw.get("ioss_number") or raw.get("ioss") or "").strip()
        origin = str(raw.get("origin_country") or "CN").strip().upper()

        orders_map[oid].append(
            {
                "order_id": oid,
                "sku": str(raw.get("sku") or "UNKNOWN-SKU").strip(),
                "title": str(raw.get("title") or raw.get("product_name") or "").strip(),
                "wco_hs6_reference": hs6,
                "hs_truncated": truncated,
                "origin_country": origin,
                "quantity": qty,
                "unit_value_eur": unit_val,
                "line_value_eur": unit_val * Decimal(qty),
                "pid": pid,
                "pid_missing": not bool(pid),
                "ioss_number": ioss,
                "ioss_status": _validate_ioss(ioss),
            }
        )

    order_reports: List[Dict[str, Any]] = []
    tot_raw_lines = 0
    tot_consolidated_lines = 0
    tot_raw_fee = Decimal("0")
    tot_opt_fee = Decimal("0")
    tot_full_savings = Decimal("0")
    tot_uhf_only_savings = Decimal("0")
    tot_missing_pid_items = 0
    tot_missing_or_invalid_ioss_orders = 0
    tot_over_150_orders = 0

    for oid in order_sequence:
        lines = orders_map[oid]
        intrinsic_value = sum((x["line_value_eur"] for x in lines), Decimal("0"))
        is_low_value = intrinsic_value <= EU_LOW_VALUE_CAP_EUR

        raw_line_count = len(lines)
        # Consolidate identical (wco_hs6_reference, origin_country) lines within the order
        consolidated_groups: Dict[tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        for line in lines:
            consolidated_groups[(line["wco_hs6_reference"], line["origin_country"])].append(line)

        consolidated_line_count = len(consolidated_groups)
        eliminated_lines = raw_line_count - consolidated_line_count

        missing_pid_skus = [x["sku"] for x in lines if x["pid_missing"]]
        tot_missing_pid_items += len(missing_pid_skus)

        ioss_statuses = {x["ioss_status"] for x in lines}
        distinct_valid_ioss = sorted({x["ioss_number"].upper() for x in lines if x["ioss_status"] == "VALID"})
        if len(distinct_valid_ioss) > 1:
            order_ioss_status = "CONFLICTING_IOSS"
        elif ioss_statuses == {"VALID"}:
            order_ioss_status = "VALID"
        elif "INVALID_IOSS_FORMAT" in ioss_statuses:
            order_ioss_status = "INVALID_IOSS_FORMAT"
        else:
            order_ioss_status = "MISSING_IOSS"
        if order_ioss_status != "VALID":
            tot_missing_or_invalid_ioss_orders += 1

        flags: List[str] = []
        if missing_pid_skus:
            flags.append(f"MISSING_PID ({len(missing_pid_skus)} SKU(s): {', '.join(missing_pid_skus[:5])})")
        if order_ioss_status != "VALID":
            flags.append(f"IOSS_ISSUE ({order_ioss_status})")
        if any(x["hs_truncated"] for x in lines):
            flags.append("HS_NORMALIZED_TO_WCO_6DIGIT")

        if is_low_value:
            raw_duty_eur = Decimal(raw_line_count) * duty_rate
            raw_uhf_eur = Decimal(raw_line_count) * uhf_rate
            raw_total_eur = raw_duty_eur + raw_uhf_eur

            opt_duty_eur = Decimal(consolidated_line_count) * duty_rate
            opt_uhf_eur = Decimal(consolidated_line_count) * uhf_rate
            opt_total_eur = opt_duty_eur + opt_uhf_eur

            full_savings_eur = raw_total_eur - opt_total_eur
            uhf_only_savings_eur = Decimal(eliminated_lines) * uhf_rate
            regime = "EU_2026_LOW_VALUE_TRANSITIONAL_LE_150_EUR"
        else:
            tot_over_150_orders += 1
            flags.append("EXCEEDS_150_EUR_STANDARD_CUSTOMS_REQUIRED")
            # Orders > EUR 150 fall outside the EUR 3 low-value transitional rule;
            # EUR 2/line UHF consolidation still tracked separately as operational reference.
            raw_duty_eur = Decimal("0")
            raw_uhf_eur = Decimal(raw_line_count) * uhf_rate
            raw_total_eur = raw_uhf_eur
            opt_duty_eur = Decimal("0")
            opt_uhf_eur = Decimal(consolidated_line_count) * uhf_rate
            opt_total_eur = opt_uhf_eur
            full_savings_eur = raw_uhf_eur - opt_uhf_eur
            uhf_only_savings_eur = full_savings_eur
            regime = "STANDARD_EU_CUSTOMS_GT_150_EUR"

        tot_raw_lines += raw_line_count
        tot_consolidated_lines += consolidated_line_count
        tot_raw_fee += raw_total_eur
        tot_opt_fee += opt_total_eur
        tot_full_savings += full_savings_eur
        tot_uhf_only_savings += uhf_only_savings_eur

        consolidation_plan = []
        for (hs6, origin), grp in sorted(consolidated_groups.items()):
            consolidation_plan.append(
                {
                    "wco_hs6_reference": hs6,
                    "origin_country": origin,
                    "merged_sku_count": len(grp),
                    "total_units": sum(g["quantity"] for g in grp),
                    "group_value_eur": _q2(sum((g["line_value_eur"] for g in grp), Decimal("0"))),
                    "skus": [g["sku"] for g in grp],
                    "lines_saved": len(grp) - 1,
                }
            )

        order_reports.append(
            {
                "order_id": oid,
                "regime": regime,
                "intrinsic_value_eur": _q2(intrinsic_value),
                "raw_customs_lines": raw_line_count,
                "consolidated_customs_lines": consolidated_line_count,
                "eliminated_redundant_lines": eliminated_lines,
                "raw_flat_duty_eur": _q2(raw_duty_eur),
                "raw_uhf_eur": _q2(raw_uhf_eur),
                "raw_total_fee_eur": _q2(raw_total_eur),
                "optimized_flat_duty_eur": _q2(opt_duty_eur),
                "optimized_uhf_eur": _q2(opt_uhf_eur),
                "optimized_total_fee_eur": _q2(opt_total_eur),
                "full_line_consolidation_savings_eur": _q2(full_savings_eur),
                "conservative_uhf_only_savings_eur": _q2(uhf_only_savings_eur),
                "ioss_status": order_ioss_status,
                "missing_pid_count": len(missing_pid_skus),
                "missing_pid_skus": missing_pid_skus,
                "compliance_flags": flags,
                "consolidation_plan": consolidation_plan,
            }
        )

    monthly_factor = Decimal("30") / Decimal(str(period_days))
    summary = {
        "total_orders": len(order_reports),
        "low_value_orders_le_150_eur": len(order_reports) - tot_over_150_orders,
        "standard_customs_orders_gt_150_eur": tot_over_150_orders,
        "raw_total_customs_lines": tot_raw_lines,
        "consolidated_total_customs_lines": tot_consolidated_lines,
        "eliminated_redundant_lines": tot_raw_lines - tot_consolidated_lines,
        "raw_total_fee_eur": _q2(tot_raw_fee),
        "optimized_total_fee_eur": _q2(tot_opt_fee),
        "batch_full_line_savings_eur": _q2(tot_full_savings),
        "batch_conservative_uhf_only_savings_eur": _q2(tot_uhf_only_savings),
        "period_days": period_days,
        "projected_monthly_full_savings_eur": _q2(tot_full_savings * monthly_factor),
        "projected_monthly_conservative_uhf_savings_eur": _q2(tot_uhf_only_savings * monthly_factor),
        "missing_pid_line_items": tot_missing_pid_items,
        "orders_with_missing_or_invalid_ioss": tot_missing_or_invalid_ioss_orders,
        "fee_schedule_reference": {
            "flat_duty_eur_eff_2026_07_01": _q2(duty_rate),
            "uhf_eur_eff_2026_11_01": _q2(uhf_rate),
            "low_value_threshold_eur": _q2(EU_LOW_VALUE_CAP_EUR),
        },
    }

    audit_csv = _export_eu_csv(order_reports)
    core_output = {"summary": summary, "orders": order_reports}

    return {
        "compliance": build_compliance_envelope(),
        "reproducibility": {
            "input_sha256": compute_sha256(list(items)),
            "output_sha256": compute_sha256(core_output),
            "csv_sha256": compute_sha256(audit_csv),
        },
        "summary": summary,
        "orders": order_reports,
        "audit_csv": audit_csv,
    }


def _export_eu_csv(orders: Sequence[Dict[str, Any]]) -> str:
    buf = io.StringIO()
    buf.write(f"# {MANDATORY_DISCLAIMER_SHORT}\n")
    fieldnames = [
        "order_id",
        "regime",
        "intrinsic_value_eur",
        "raw_customs_lines",
        "consolidated_customs_lines",
        "eliminated_redundant_lines",
        "raw_total_fee_eur",
        "optimized_total_fee_eur",
        "full_line_consolidation_savings_eur",
        "conservative_uhf_only_savings_eur",
        "ioss_status",
        "missing_pid_count",
        "compliance_flags",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for o in orders:
        raw_row = {
            "order_id": o["order_id"],
            "regime": o["regime"],
            "intrinsic_value_eur": o["intrinsic_value_eur"],
            "raw_customs_lines": o["raw_customs_lines"],
            "consolidated_customs_lines": o["consolidated_customs_lines"],
            "eliminated_redundant_lines": o["eliminated_redundant_lines"],
            "raw_total_fee_eur": o["raw_total_fee_eur"],
            "optimized_total_fee_eur": o["optimized_total_fee_eur"],
            "full_line_consolidation_savings_eur": o["full_line_consolidation_savings_eur"],
            "conservative_uhf_only_savings_eur": o["conservative_uhf_only_savings_eur"],
            "ioss_status": o["ioss_status"],
            "missing_pid_count": o["missing_pid_count"],
            "compliance_flags": " | ".join(o["compliance_flags"]),
        }
        writer.writerow({k: sanitize_csv_cell(v) for k, v in raw_row.items()})
    return buf.getvalue()


def audit_eu2026_csv(csv_text: str, *, period_days: int = 30) -> Dict[str, Any]:
    """Parse an EU order CSV and run the EUR 3 + EUR 2 UHF consolidation optimizer."""
    normalized = csv_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise ValueError("EU order CSV input is empty.")
    reader = csv.DictReader(io.StringIO(normalized))
    if not reader.fieldnames:
        raise ValueError("EU order CSV header row is missing.")
    items: List[Dict[str, Any]] = []
    for raw in reader:
        row = {k.strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in raw.items() if k}
        if not row.get("order_id") and not row.get("sku"):
            continue
        items.append(row)
    result = audit_eu2026_orders(items, period_days=period_days)
    result["reproducibility"]["raw_csv_sha256"] = compute_sha256(normalized)
    return result
