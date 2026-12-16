"""Deterministic EU 2026 Parcel Consolidation & PID/IOSS Auditor.

Models:
- 2026-07-01: Council Regulation (EU) 2026/382 abolishes the EUR 150 de minimis exemption and
  applies a transitional EUR 3.00 flat duty per chargeable customs item on eligible low-value
  consignments <= EUR 150.
- 2026-11-01: Commission Delegated Regulation (EU) 2026/2152 (Article 1) establishes a uniform
  EUR 2.00 per item Union Handling Fee (UHF) on covered consignments + PID & IOSS completeness checks.
- Anti-false-merge H7/H1 discipline (per European Commission Guidance):
  - Never merges lines with distinct input classification digits (e.g., distinct 10-digit TARIC
    subheadings sharing the same 6-digit WCO HS prefix), while emitting only 6-digit WCO HS
    references in outputs.
  - Omitted/blank `declaration_type` defaults to `"H1"` across ALL consignments (`<= EUR 150` and
    `> EUR 150`); HS6-only merging requires explicit `declaration_type="H7"` (available only for
    `<= EUR 150` consignments; `H7` above EUR 150 fails closed with ValueError).
  - Under H1 declarations, lines supplying only 6-digit HS codes (< 10 digits) are not merged and
    statutory savings are suppressed (HS6_INSUFFICIENT_FOR_H1_MERGING).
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
DEFAULT_UHF_PER_LINE_EUR = EU_UHF_PER_LINE_EUR
EU_LOW_VALUE_CAP_EUR = Decimal("150.00")
IOSS_PATTERN = re.compile(r"^IM[0-9]{10}$", re.IGNORECASE)
IOSS_EMBEDDED_PATTERN = re.compile(r"IM[0-9]{10}", re.IGNORECASE)
ISO2_COUNTRY_PATTERN = re.compile(r"^[A-Z]{2}$")

CONSIGNMENT_FIELD_ALIASES = ("consignment_id", "parcel_id", "shipment_id")
EU_UNKNOWN_CONSIGNMENT_KEY_RE = re.compile(
    r"(consign|parcel|shipment|tracking|waybill|awb|package|sub_?order|split_?ship|dispatch)",
    re.IGNORECASE,
)
STRICT_HS_CODE_FORMAT_RE = re.compile(r"^[0-9]+(?:[.\-\s]+[0-9]+)*$")

# Canonical header alias map used to reject duplicate or alias-colliding EU CSV columns (fail-closed)
EU_CSV_HEADER_ALIASES: Dict[str, str] = {
    "wco_hs6": "wco_hs6",
    "hs6": "wco_hs6",
    "pid": "pid",
    "gtin": "pid",
    "ean": "pid",
    "ioss_number": "ioss_number",
    "ioss": "ioss_number",
    "consignment_id": "consignment_id",
    "parcel_id": "consignment_id",
    "shipment_id": "consignment_id",
}


def _reject_unknown_consignment_keys(keys: Sequence[Optional[str]]) -> None:
    """Fail closed if any unrecognized parcel/consignment/shipment/tracking boundary key is supplied."""
    for raw_k in keys:
        if raw_k is None:
            continue
        norm = str(raw_k).strip().lower()
        if not norm or norm in CONSIGNMENT_FIELD_ALIASES:
            continue
        if EU_UNKNOWN_CONSIGNMENT_KEY_RE.search(norm):
            raise ValueError(
                "Unrecognized parcel/consignment/shipment boundary field detected (fail-closed): "
                "map separate parcel boundaries explicitly to 'consignment_id', 'parcel_id', or "
                "'shipment_id' so separate parcels are never silently merged."
            )


def _validate_eu_csv_headers(fieldnames: Sequence[Optional[str]]) -> bool:
    """Validate EU CSV headers for duplicates, alias collisions, & unknown parcel boundaries."""
    _reject_unknown_consignment_keys(fieldnames)
    seen_norm: Dict[str, str] = {}
    seen_canonical: Dict[str, str] = {}
    has_consignment_col = False
    for col_idx, raw_h in enumerate(fieldnames):
        if raw_h is None:
            continue
        cleaned = raw_h.strip()
        norm = cleaned.lower()
        if not norm:
            continue
        if norm in seen_norm:
            raise ValueError(
                f"Duplicate EU CSV header detected at column {col_idx}; "
                f"remove duplicate columns so order fields cannot silently overwrite each other."
            )
        seen_norm[norm] = cleaned
        canonical = EU_CSV_HEADER_ALIASES.get(norm, norm)
        if canonical in seen_canonical:
            raise ValueError(
                f"Conflicting EU CSV header aliases both map to canonical field '{canonical}'; "
                f"keep only one column."
            )
        seen_canonical[canonical] = cleaned
        if canonical == "consignment_id":
            has_consignment_col = True
    return has_consignment_col


def _extract_consignment_id(raw: Dict[str, Any], idx: int) -> tuple[bool, str]:
    """Return (has_key, normalized_value) while rejecting conflicting consignment aliases on one item."""
    present_keys = [k for k in CONSIGNMENT_FIELD_ALIASES if k in raw and raw.get(k) is not None]
    if len(present_keys) > 1:
        keys_str = ", ".join(present_keys)
        raise ValueError(
            f"EU order item at index {idx} supplies multiple conflicting consignment keys ({keys_str}); "
            f"supply only one consignment boundary key (fail-closed)."
        )
    if present_keys:
        return True, str(raw.get(present_keys[0])).strip()
    return False, ""


def _extract_single_alias(
    raw: Dict[str, Any],
    aliases: tuple[str, ...],
    canonical_name: str,
    idx: int,
) -> str:
    """Extract a single field from alias keys while rejecting multiple conflicting alias keys on one item."""
    present_keys = [k for k in aliases if k in raw and raw.get(k) is not None]
    if len(present_keys) > 1:
        keys_str = ", ".join(present_keys)
        raise ValueError(
            f"Conflicting {canonical_name} aliases ({keys_str}) on EU order item at index {idx}; "
            f"keep only one key (fail-closed)."
        )
    if present_keys:
        return str(raw.get(present_keys[0])).strip()
    return ""


def _dec(val: Any, default: str = "0", *, field_name: str = "numeric field") -> Decimal:
    if val is None or val == "":
        return Decimal(default)
    if isinstance(val, bool):
        raise ValueError(f"Invalid boolean value for {field_name}.")
    try:
        dec = val if isinstance(val, Decimal) else Decimal(str(val).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid numeric value for {field_name}.") from exc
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
    uhf_per_line_eur: float | Decimal = DEFAULT_UHF_PER_LINE_EUR,
    period_days: int = 30,
    require_consignment_id: bool = False,
) -> Dict[str, Any]:
    """Audit a batch of EU e-commerce order line items for 2026 EUR 3 + EUR 2 UHF consolidation."""
    if not isinstance(items, (list, tuple)) or not items:
        raise ValueError("At least one EU order line item is required.")

    duty_rate = _dec(flat_duty_eur, field_name="flat_duty_eur")
    uhf_rate = _dec(uhf_per_line_eur, field_name="uhf_per_line_eur")
    if duty_rate < Decimal("0") or uhf_rate < Decimal("0"):
        raise ValueError("flat_duty_eur and uhf_per_line_eur must be >= 0.")
    if isinstance(period_days, bool) or not isinstance(period_days, int) or period_days <= 0:
        raise ValueError("period_days must be a positive integer.")

    # Determine whether consignment boundary tracking is active for this batch,
    # reject conflicting alias keys on any single JSON item, and collect ALL non-empty raw IOSS
    # values across BOTH 'ioss_number' and 'ioss' keys so non-IOSS retained fields can NEVER leak raw IOSS
    extracted_consignments: List[tuple[bool, str]] = []
    extracted_ioss_values: List[str] = []
    extracted_pid_values: List[str] = []
    extracted_hs_values: List[str] = []
    raw_ioss_tokens_lower: set[str] = set()
    for idx, raw in enumerate(items):
        if not isinstance(raw, dict):
            raise ValueError(f"EU order item at index {idx} must be a JSON object.")
        _reject_unknown_consignment_keys(list(raw.keys()))
        for ioss_alias_key in ("ioss_number", "ioss"):
            val = raw.get(ioss_alias_key)
            if val is not None:
                s_val = str(val).strip()
                if len(s_val) >= 3:
                    raw_ioss_tokens_lower.add(s_val.lower())
        extracted_consignments.append(_extract_consignment_id(raw, idx))
        extracted_ioss_values.append(_extract_single_alias(raw, ("ioss_number", "ioss"), "ioss_number", idx))
        extracted_pid_values.append(_extract_single_alias(raw, ("pid", "gtin", "ean"), "pid", idx))
        extracted_hs_values.append(_extract_single_alias(raw, ("wco_hs6", "hs6"), "wco_hs6", idx))

    has_consignment_boundary = require_consignment_id or any(
        has_key or bool(val) for has_key, val in extracted_consignments
    )

    groups_map: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    group_sequence: List[str] = []

    for idx, raw in enumerate(items):
        raw_oid = raw.get("order_id")
        oid = str(raw_oid).strip() if raw_oid is not None else ""
        if not oid:
            raise ValueError(
                f"Missing or blank 'order_id' at item index {idx}: every EU order line item must supply "
                f"a non-empty order_id so unrelated orders are never silently merged (fail-closed)."
            )
        _, raw_cid = extracted_consignments[idx]
        if has_consignment_boundary:
            if not raw_cid:
                raise ValueError(
                    f"Missing consignment_id at item index {idx}: when a consignment boundary "
                    f"column/field is present, every row must specify a non-empty consignment_id (fail-closed)."
                )
            cid: Optional[str] = raw_cid
            group_key = raw_cid
        else:
            cid = None
            group_key = oid

        sku_val = str(raw.get("sku") or "UNKNOWN-SKU").strip()
        pid_preview = extracted_pid_values[idx]
        hs_preview = extracted_hs_values[idx]
        decl_preview = str(raw.get("declaration_type") or "").strip()
        raw_origin = raw.get("origin_country")
        origin_preview = str(raw_origin).strip() if raw_origin is not None else ""

        for field_name, field_val in (
            ("order_id", oid),
            ("consignment_id", cid or ""),
            ("sku", sku_val),
            ("pid", pid_preview),
            ("origin_country", origin_preview),
            ("wco_hs6", hs_preview),
            ("declaration_type", decl_preview),
        ):
            if not field_val:
                continue
            val_lower = field_val.lower()
            if IOSS_EMBEDDED_PATTERN.search(field_val) or any(tok in val_lower for tok in raw_ioss_tokens_lower):
                raise ValueError(
                    f"Raw IOSS identifier detected in non-IOSS field '{field_name}' at item index {idx}: "
                    f"remove raw IOSS identifiers from non-IOSS fields so they are never persisted to "
                    f"audit reports or Apify Datasets (fail-closed)."
                )

        if not origin_preview or not ISO2_COUNTRY_PATTERN.match(origin_preview.upper()):
            raise ValueError(
                f"Missing or invalid 'origin_country' at item index {idx}: "
                f"expected a 2-letter ISO country code such as 'CN', 'US', or 'GB' (fail-closed)."
            )
        origin = origin_preview.upper()

        if group_key not in groups_map:
            group_sequence.append(group_key)
        raw_hs_str = hs_preview
        if not raw_hs_str or not STRICT_HS_CODE_FORMAT_RE.match(raw_hs_str):
            raise ValueError(
                f"Invalid 'wco_hs6' format at item index {idx}: expected digits with optional '.', '-', "
                f"or spaces only (6 to 10 digits; letters and annotations are rejected) (fail-closed)."
            )
        hs_digits = re.sub(r"[.\-\s]+", "", raw_hs_str)
        if len(hs_digits) < 6 or len(hs_digits) > 10:
            raise ValueError(
                f"Missing or invalid 'wco_hs6' at item index {idx}: "
                f"expected a 6-to-10 digit WCO HS / CN / TARIC code (fail-closed)."
            )
        hs6, _, truncated = normalize_wco_hs6(raw_hs_str)
        raw_decl = raw.get("declaration_type")
        if raw_decl is None or (isinstance(raw_decl, str) and not raw_decl.strip()):
            decl_type = "UNSPECIFIED"
        else:
            decl_type = str(raw_decl).strip().upper()
            if decl_type not in ("H7", "H1"):
                raise ValueError(
                    f"Unsupported 'declaration_type' at item index {idx}: "
                    f"expected 'H7' or 'H1' (fail-closed)."
                )
        qty_dec = _dec(raw.get("quantity", 1), field_name=f"items[{idx}].quantity")
        if qty_dec <= Decimal("0") or qty_dec != qty_dec.to_integral_value():
            raise ValueError(
                f"Invalid 'quantity' at item index {idx}; quantity must be a positive integer."
            )
        qty = int(qty_dec)
        raw_unit_val = raw.get("unit_value_eur")
        if raw_unit_val is None or (isinstance(raw_unit_val, str) and not raw_unit_val.strip()):
            raise ValueError(
                f"Missing or blank 'unit_value_eur' at item index {idx}: "
                f"explicit unit_value_eur is required to evaluate the EUR 150 customs threshold (fail-closed)."
            )
        unit_val = _dec(raw_unit_val, field_name=f"items[{idx}].unit_value_eur")
        if unit_val < Decimal("0"):
            raise ValueError(f"Negative 'unit_value_eur' is not allowed at item index {idx}.")

        pid = pid_preview
        ioss = extracted_ioss_values[idx]

        groups_map[group_key].append(
            {
                "order_id": oid,
                "consignment_id": cid,
                "sku": str(raw.get("sku") or "UNKNOWN-SKU").strip(),
                "wco_hs6_reference": hs6,
                "raw_code_digits": hs_digits,
                "hs_truncated": truncated,
                "declaration_type": decl_type,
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
    tot_raw_duty = Decimal("0")
    tot_opt_duty = Decimal("0")
    tot_raw_fee = Decimal("0")
    tot_opt_fee = Decimal("0")
    tot_full_savings = Decimal("0")
    tot_uhf_only_savings = Decimal("0")
    tot_missing_pid_items = 0
    tot_missing_or_invalid_ioss_orders = 0
    tot_over_150_orders = 0

    for group_idx, group_key in enumerate(group_sequence):
        lines = groups_map[group_key]
        unique_order_ids = sorted({x["order_id"] for x in lines})
        oid = unique_order_ids[0] if len(unique_order_ids) == 1 else ",".join(unique_order_ids)
        cid = group_key if has_consignment_boundary else None
        intrinsic_value = sum((x["line_value_eur"] for x in lines), Decimal("0"))
        is_low_value = intrinsic_value <= EU_LOW_VALUE_CAP_EUR

        raw_line_count = len(lines)
        explicit_decl_types = sorted({x["declaration_type"] for x in lines if x["declaration_type"] != "UNSPECIFIED"})
        if len(explicit_decl_types) > 1:
            raise ValueError(
                f"Conflicting declaration_type values ({', '.join(explicit_decl_types)}) within consignment "
                f"#{group_idx}; all lines in a consignment must share one declaration_type (fail-closed)."
            )
        effective_decl = explicit_decl_types[0] if explicit_decl_types else "UNSPECIFIED"
        if not is_low_value and effective_decl == "H7":
            raise ValueError(
                f"H7 simplified declaration is unavailable for consignment #{group_idx} "
                f"above EUR 150 (intrinsic_value_eur={_q2(intrinsic_value)}): use "
                f"declaration_type='H1' with matching 10-digit TARIC codes (fail-closed)."
            )
        # Default omitted/blank declaration_type to H1 consistently across ALL consignments
        # (both <= EUR 150 and > EUR 150); explicit declaration_type="H7" is required for HS6-only merging.
        if effective_decl == "UNSPECIFIED":
            effective_decl = "H1"

        # Strict anti-false-merge grouping (European Commission H7/H1 Guidance):
        # - Distinct full input classification digits (e.g., distinct 10-digit TARIC codes sharing a 6-digit HS prefix)
        #   MUST NEVER be merged.
        # - For H1 declarations (explicit or required > EUR 150), lines with <10 classification digits CANNOT be merged.
        consolidated_groups: Dict[tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        h1_insufficient_precision = False
        for line_idx, line in enumerate(lines):
            if effective_decl == "H1" and len(line["raw_code_digits"]) != 10:
                h1_insufficient_precision = True
                merge_key = (f"UNMERGEABLE_H1_LINE_{line_idx}", line["origin_country"])
            else:
                merge_key = (line["raw_code_digits"], line["origin_country"])
            consolidated_groups[merge_key].append(line)

        if effective_decl == "H1":
            declaration_basis = (
                "H1_TARIC10_INSUFFICIENT_PRECISION_NO_MERGE"
                if h1_insufficient_precision
                else "H1_TARIC10_PRECISION_PRESERVED"
            )
        elif effective_decl == "H7":
            declaration_basis = "H7_HS6_EXPLICIT"
        elif any(len(x["raw_code_digits"]) > 6 for x in lines):
            declaration_basis = "FULL_INPUT_CODE_PRECISION_PRESERVED"
        else:
            declaration_basis = "H7_HS6_SIMPLIFIED_ASSUMED"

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
        if h1_insufficient_precision:
            flags.append("HS6_INSUFFICIENT_FOR_H1_MERGING")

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
            # Consignments > EUR 150 fall outside the EUR 3 low-value transitional rule;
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
        tot_raw_duty += raw_duty_eur
        tot_opt_duty += opt_duty_eur
        tot_raw_fee += raw_total_eur
        tot_opt_fee += opt_total_eur
        tot_full_savings += full_savings_eur
        tot_uhf_only_savings += uhf_only_savings_eur

        consolidation_plan = []
        for (_, origin), grp in sorted(consolidated_groups.items()):
            consolidation_plan.append(
                {
                    "wco_hs6_reference": grp[0]["wco_hs6_reference"],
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
                "order_ids": unique_order_ids,
                "consignment_id": cid,
                "declaration_type": effective_decl,
                "declaration_basis": declaration_basis,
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
    distinct_order_count = len({oid_val for o in order_reports for oid_val in o["order_ids"]})
    consignment_grouping_mode = (
        "explicit_consignment_id" if has_consignment_boundary else "order_id_single_consignment_assumed"
    )
    rule_assumptions = {
        "flat_duty_eur_3_rule": {
            "legal_basis": "Council Regulation (EU) 2026/382 (transitional EUR 3/item flat duty effective 2026-07-01)",
            "status": "EFFECTIVE_RULE_WITH_SCOPE_ASSUMPTIONS",
            "scope_assumptions": (
                "Modeled for consignments <= EUR 150 assuming eligible distance-sales / IOSS / postal "
                "consignment scope under Reg (EU) 2026/382. Distinct input TARIC/CN8 subheadings are never "
                "merged. Omitted declaration_type defaults to H1 across all consignments (requiring matching "
                "10-digit TARIC codes to merge; 6-digit-only H1 lines are never merged). Supply explicit "
                "declaration_type='H7' (<= EUR 150 only) to enable simplified HS6-only grouping per European "
                "Commission Guidance."
            ),
        },
        "union_handling_fee_uhf_rule": {
            "legal_basis": (
                "Commission Delegated Regulation (EU) 2026/2152 (Article 1: uniform EUR 2.00 per item "
                "Union Handling Fee effective 2026-11-01)"
            ),
            "uhf_fee_status": "DELEGATED_REG_EU_2026_2152_EFF_2026_11_01",
            "rate_eur_per_item": _q2(uhf_rate),
            "effective_date": "2026-11-01",
            "disclaimer": (
                f"Commission Delegated Regulation (EU) 2026/2152 (Article 1) sets a uniform Union Handling Fee "
                f"of EUR {_q2(uhf_rate):.2f} per customs item line from 2026-11-01. "
                f"Line-consolidation savings remain scenario estimates dependent on H7 vs H1 declaration type, "
                f"TARIC subheading identity, and carrier customs filing."
            ),
        },
    }
    model_disclaimer = (
        f"Pre-brokerage engineering estimate: applies Council Regulation (EU) 2026/382 (EUR 3/item "
        f"transitional duty from 2026-07-01 on eligible <= EUR 150 consignments) and Commission Delegated "
        f"Regulation (EU) 2026/2152 (Article 1: uniform EUR {_q2(uhf_rate):.2f}/item Union Handling Fee "
        f"from 2026-11-01). Omitted declaration_type defaults to H1 across all consignments (10-digit TARIC "
        f"matching required; explicit declaration_type='H7' enables <= EUR 150 HS6-only grouping, and H7 is "
        f"rejected above EUR 150). Distinct input TARIC codes are never merged. "
        f"Verify final customs filing with a licensed EU customs representative."
    )
    summary = {
        "consignment_grouping_mode": consignment_grouping_mode,
        "uhf_rate_eur_per_item": _q2(uhf_rate),
        "total_orders": distinct_order_count,
        "total_consignments": len(order_reports),
        "low_value_orders_le_150_eur": len(order_reports) - tot_over_150_orders,
        "standard_customs_orders_gt_150_eur": tot_over_150_orders,
        "raw_total_customs_lines": tot_raw_lines,
        "consolidated_total_customs_lines": tot_consolidated_lines,
        "eliminated_redundant_lines": tot_raw_lines - tot_consolidated_lines,
        "raw_total_flat_duty_eur": _q2(tot_raw_duty),
        "optimized_total_flat_duty_eur": _q2(tot_opt_duty),
        "raw_total_fee_eur": _q2(tot_raw_fee),
        "optimized_total_fee_eur": _q2(tot_opt_fee),
        "batch_full_line_savings_eur": _q2(tot_full_savings),
        "batch_conservative_uhf_only_savings_eur": _q2(tot_uhf_only_savings),
        "period_days": period_days,
        "projected_monthly_full_savings_eur": _q2(tot_full_savings * monthly_factor),
        "projected_monthly_conservative_uhf_savings_eur": _q2(tot_uhf_only_savings * monthly_factor),
        "missing_pid_line_items": tot_missing_pid_items,
        "orders_with_missing_or_invalid_ioss": tot_missing_or_invalid_ioss_orders,
        "uhf_fee_status": "DELEGATED_REG_EU_2026_2152_EFF_2026_11_01",
        "model_disclaimer": model_disclaimer,
        "rule_assumptions": rule_assumptions,
        "fee_schedule_reference": {
            "flat_duty_eur_eff_2026_07_01": _q2(duty_rate),
            "flat_duty_legal_basis": "Council Regulation (EU) 2026/382",
            "uhf_eur_eff_2026_11_01": _q2(uhf_rate),
            "uhf_legal_basis": "Commission Delegated Regulation (EU) 2026/2152 (Article 1)",
            "uhf_fee_status": "DELEGATED_REG_EU_2026_2152_EFF_2026_11_01",
            "low_value_threshold_eur": _q2(EU_LOW_VALUE_CAP_EUR),
        },
    }

    audit_csv = _export_eu_csv(order_reports)
    core_output = {"summary": summary, "orders": order_reports}

    return {
        "compliance": build_compliance_envelope(),
        "rule_assumptions": rule_assumptions,
        "model_disclaimer": model_disclaimer,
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
        "consignment_id",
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
            "consignment_id": o.get("consignment_id") or "",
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


def _parse_strict_eu_csv(normalized_csv: str) -> tuple[List[str], List[tuple[int, List[str]]]]:
    """Parse RFC-4180 EU CSV with strict quoting validation and exact row-width enforcement."""
    if '"' in normalized_csv:
        in_quotes = False
        at_field_start = True
        just_closed = False
        i = 0
        n = len(normalized_csv)
        while i < n:
            ch = normalized_csv[i]
            if in_quotes:
                if ch == '"':
                    if i + 1 < n and normalized_csv[i + 1] == '"':
                        i += 2
                        continue
                    in_quotes = False
                    just_closed = True
            elif just_closed:
                if ch == "," or ch == "\n":
                    just_closed = False
                    at_field_start = True
                elif ch in (" ", "\t"):
                    pass
                else:
                    raise ValueError("Malformed CSV: unexpected character after closing quote (fail-closed).")
            else:
                if ch == '"':
                    if not at_field_start:
                        raise ValueError("Malformed CSV: stray quote inside unquoted field (fail-closed).")
                    in_quotes = True
                    at_field_start = False
                elif ch == "," or ch == "\n":
                    at_field_start = True
                else:
                    at_field_start = False
            i += 1
        if in_quotes:
            raise ValueError("Malformed CSV: unclosed double quote at end of input (fail-closed).")

    try:
        raw_rows = list(csv.reader(io.StringIO(normalized_csv), strict=True))
    except csv.Error as exc:
        raise ValueError("Malformed CSV: invalid quoting or syntax (fail-closed).") from exc

    if not raw_rows or not any(cell.strip() for cell in raw_rows[0]):
        raise ValueError("EU order CSV header row is missing.")

    header = raw_rows[0]
    expected_width = len(header)
    data_rows: List[tuple[int, List[str]]] = []
    for row_num, row in enumerate(raw_rows[1:], start=2):
        if not row or not any(cell.strip() for cell in row):
            continue
        if len(row) != expected_width:
            raise ValueError(
                f"Malformed CSV: row {row_num} has {len(row)} columns, expected {expected_width} matching header "
                f"(check for unquoted commas or missing columns) (fail-closed)."
            )
        data_rows.append((row_num, row))
    return header, data_rows


def audit_eu2026_csv(
    csv_text: str,
    *,
    period_days: int = 30,
) -> Dict[str, Any]:
    """Parse an EU order CSV and run the EUR 3 + EUR 2 UHF consolidation optimizer."""
    normalized = csv_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise ValueError("EU order CSV input is empty.")
    raw_header, data_rows = _parse_strict_eu_csv(normalized)
    has_consignment_col = _validate_eu_csv_headers(raw_header)
    canonical_header = [
        EU_CSV_HEADER_ALIASES.get(h.strip().lower(), h.strip().lower()) if h and h.strip() else ""
        for h in raw_header
    ]
    items: List[Dict[str, Any]] = []
    for _, raw_cells in data_rows:
        row = {
            canonical_header[i]: raw_cells[i].strip()
            for i in range(len(canonical_header))
            if canonical_header[i]
        }
        items.append(row)
    result = audit_eu2026_orders(
        items,
        period_days=period_days,
        require_consignment_id=has_consignment_col,
    )
    result["reproducibility"]["raw_csv_sha256"] = compute_sha256(normalized)
    return result
