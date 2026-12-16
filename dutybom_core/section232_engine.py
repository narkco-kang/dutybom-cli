"""Deterministic US Section 232 (Proclamation 11021, eff. 2026-04-06) 9903.82.03 Engine.

Implements:
1. Exact <15.0% device-only metal-weight ratio calculation using Decimal arithmetic
   (14.99% PASS vs 15.00% FAIL with zero binary float boundary drift).
2. Packaging & accessory dilution anti-cheat exclusion (strictly excluded from denominator).
3. Chapter 72/73/74/76 base-metal exclusion enforcement (always ineligible for 9903.82.03).
4. Separate Steel / Aluminum / Copper Annex IV tracking & CSMS-ready kg worksheet rows.
5. Weight-Reduction Tax-Savings Simulator (pure removal + polymer substitution delta)
   computing exact USD savings per unit and per 1,000 units.
6. High-speed Batch CSV Auditor (50-1,000+ SKUs) with SHA-256 input/output fingerprints.
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .compliance import (
    BASE_METAL_EXCLUDED_CHAPTERS,
    MANDATORY_DISCLAIMER_SHORT,
    build_compliance_envelope,
    compute_sha256,
    has_minimum_hs_digits,
    normalize_wco_hs6,
    sanitize_csv_cell,
)

ANNEX_IV_METALS = ("steel", "aluminum", "copper")

# Roles / keywords treated as non-device packaging or accessories (excluded from denominator)
NON_DEVICE_ROLES = frozenset(
    {
        "packaging",
        "package",
        "box",
        "carton",
        "retail_box",
        "gift_box",
        "foam",
        "insert",
        "blister",
        "polybag",
        "manual",
        "documentation",
        "accessory",
        "accessories",
        "carrying_case",
        "pouch",
        "spare_part",
        "cable_accessory",
    }
)

# Reference subset of 6-digit WCO HS headings with typical Annex IV applicable metal scope.
# Provided as engineering reference only; users/brokers may override `applicable_metals`.
ANNEX_IV_HS6_REFERENCE: Dict[str, Tuple[str, ...]] = {
    "841459": ("steel", "aluminum", "copper"),  # Fans / air movers
    "842139": ("steel", "aluminum"),  # Filtering/purifying apparatus
    "847130": ("steel", "aluminum", "copper"),  # Portable digital ADP / electronics
    "850440": ("steel", "aluminum", "copper"),  # Static converters / power supplies
    "850811": ("steel", "aluminum", "copper"),  # Vacuum cleaners
    "850940": ("steel", "aluminum", "copper"),  # Food grinders/mixers
    "851679": ("steel", "aluminum", "copper"),  # Electrothermic domestic appliances
    "851822": ("steel", "aluminum", "copper"),  # Loudspeakers / audio enclosures
    "851981": ("steel", "aluminum", "copper"),  # Sound recording/reproducing apparatus
    "852589": ("steel", "aluminum", "copper"),  # Camera / imaging housings
    "900691": ("steel", "aluminum"),  # Camera mounts / tripod parts
    "940320": ("steel", "aluminum"),  # Metal furniture derivatives
    "940542": ("steel", "aluminum", "copper"),  # LED luminaires / lighting
    "950691": ("steel", "aluminum"),  # Fitness / exercise equipment
}

THRESHOLD_PCT = Decimal("15.0")
ZERO = Decimal("0")
HUNDRED = Decimal("100")
THOUSAND = Decimal("1000")


def _dec(value: Any, default: str = "0", *, field_name: str = "numeric field") -> Decimal:
    if value is None or value == "":
        return Decimal(default)
    if isinstance(value, bool):
        raise ValueError(f"Invalid boolean value for {field_name}.")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid numeric value for {field_name}: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite numeric value (NaN/Infinity) is not allowed for {field_name}.")
    return dec


def _q2(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _q4(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def _q6(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP))


def _normalize_material(raw: str) -> str:
    m = (raw or "non_metal").strip().lower().replace("-", "_").replace(" ", "_")
    if m in ("steel", "stainless_steel", "carbon_steel", "iron", "iron_steel", "ss304", "ss316"):
        return "steel"
    if m in ("aluminum", "aluminium", "al", "al6061", "al6063", "al7075", "adc12"):
        return "aluminum"
    if m in ("copper", "cu", "brass", "bronze", "copper_alloy"):
        return "copper"
    if m in ("other_metal", "zinc", "titanium", "magnesium", "nickel", "tin", "gold", "silver"):
        return "other_metal"
    return "non_metal"


def _is_non_device_component(comp: Dict[str, Any]) -> bool:
    if comp.get("is_packaging") is True or comp.get("is_accessory") is True:
        return True
    role = str(comp.get("component_role") or comp.get("role") or "device").strip().lower()
    role = role.replace("-", "_").replace(" ", "_")
    if role in NON_DEVICE_ROLES:
        return True
    name = str(comp.get("name") or comp.get("part_name") or "").strip().lower()
    for token in ("packaging", "retail box", "gift box", "carton", "polybag", "user manual", "foam insert"):
        if token in name:
            return True
    return False


def _parse_applicable_metals(
    raw_applicable: Optional[Sequence[str] | str],
    hs6: str,
) -> Tuple[Tuple[str, ...], str]:
    if raw_applicable is not None and raw_applicable != "" and raw_applicable != []:
        if isinstance(raw_applicable, str):
            items = [x.strip().lower() for x in raw_applicable.replace(";", ",").split(",") if x.strip()]
        else:
            items = [str(x).strip().lower() for x in raw_applicable if str(x).strip()]
        if items:
            normalized = []
            invalid_items = []
            for item in items:
                mat = _normalize_material(item)
                if mat in ANNEX_IV_METALS:
                    if mat not in normalized:
                        normalized.append(mat)
                else:
                    invalid_items.append(item)
            if invalid_items or not normalized:
                raise ValueError(
                    f"Invalid applicable_metals value(s): {invalid_items or items}. "
                    f"Only Annex IV metals ({', '.join(ANNEX_IV_METALS)}) are supported."
                )
            return (tuple(normalized), "user_specified")

    if hs6 in ANNEX_IV_HS6_REFERENCE:
        return (ANNEX_IV_HS6_REFERENCE[hs6], "annex_iv_hs6_reference")

    return (ANNEX_IV_METALS, "default_all_annex_iv_metals")


def calculate_section232_sku(
    *,
    sku: str,
    product_name: str = "",
    wco_hs6: str = "851822",
    components: Optional[List[Dict[str, Any]]] = None,
    steel_g: Optional[float | str | Decimal] = None,
    aluminum_g: Optional[float | str | Decimal] = None,
    copper_g: Optional[float | str | Decimal] = None,
    other_metal_g: Optional[float | str | Decimal] = None,
    non_metal_g: Optional[float | str | Decimal] = None,
    packaging_g: Optional[float | str | Decimal] = None,
    accessory_g: Optional[float | str | Decimal] = None,
    applicable_metals: Optional[Sequence[str] | str] = None,
    customs_value_usd: float | str | Decimal = 0,
    section232_rate_pct: float | str | Decimal = 25,
    target_ratio_pct: float | str | Decimal = 14.5,
    polymer_density_ratio: float | str | Decimal = 0.45,
) -> Dict[str, Any]:
    """Evaluate a single SKU against Section 232 Proclamation 11021 (9903.82.03 <15.0%)."""
    hs6, chapter, truncated_hs = normalize_wco_hs6(str(wco_hs6))
    app_metals, app_metals_source = _parse_applicable_metals(applicable_metals, hs6)

    weights = {
        "steel": ZERO,
        "aluminum": ZERO,
        "copper": ZERO,
        "other_metal": ZERO,
        "non_metal": ZERO,
    }
    excluded_non_device_g = ZERO
    excluded_items: List[Dict[str, Any]] = []
    anti_cheat_warnings: List[str] = []

    if not has_minimum_hs_digits(str(wco_hs6)):
        anti_cheat_warnings.append(
            f"INVALID_WCO_HS6_INPUT: Provided wco_hs6 '{wco_hs6}' has fewer than 4 numeric digits "
            f"(normalized to '{hs6}'). Verify the 6-digit WCO HS reference before engineering review."
        )

    if truncated_hs:
        anti_cheat_warnings.append(
            f"Input HS code '{wco_hs6}' exceeded 6 digits; truncated to WCO 6-digit reference "
            f"'{hs6}'. DutyBOM.dev does not perform official 8/10-digit US CBP HTSUS classification "
            f"(19 CFR § 111.1 / CBP HQ H350722)."
        )

    if components is not None:
        if not isinstance(components, list):
            raise ValueError(f"'components' must be a list of objects for SKU '{sku}'.")
        for idx, comp in enumerate(components):
            if not isinstance(comp, dict):
                raise ValueError(f"Component at index {idx} must be a JSON object for SKU '{sku}'.")
            w_g = _dec(comp.get("weight_g", 0), field_name=f"components[{idx}].weight_g")
            qty = _dec(comp.get("quantity", 1), field_name=f"components[{idx}].quantity")
            if w_g < ZERO or qty < ZERO:
                raise ValueError(f"Negative weight or quantity at component index {idx} for SKU '{sku}'.")
            line_g = w_g * qty
            if _is_non_device_component(comp):
                excluded_non_device_g += line_g
                excluded_items.append(
                    {
                        "name": str(comp.get("name") or comp.get("part_name") or f"component_{idx}"),
                        "role": str(comp.get("component_role") or comp.get("role") or "packaging_or_accessory"),
                        "weight_g": _q4(line_g),
                    }
                )
            else:
                mat = _normalize_material(str(comp.get("material_type") or comp.get("material") or "non_metal"))
                weights[mat] += line_g
    else:
        weights["steel"] = _dec(steel_g, field_name="steel_g")
        weights["aluminum"] = _dec(aluminum_g, field_name="aluminum_g")
        weights["copper"] = _dec(copper_g, field_name="copper_g")
        weights["other_metal"] = _dec(other_metal_g, field_name="other_metal_g")
        weights["non_metal"] = _dec(non_metal_g, field_name="non_metal_g")
        pkg_g = _dec(packaging_g, field_name="packaging_g")
        acc_g = _dec(accessory_g, field_name="accessory_g")
        if pkg_g < ZERO or acc_g < ZERO or any(v < ZERO for v in weights.values()):
            raise ValueError(f"Negative weight provided for SKU '{sku}'.")
        if pkg_g > ZERO:
            excluded_non_device_g += pkg_g
            excluded_items.append({"name": "packaging", "role": "packaging", "weight_g": _q4(pkg_g)})
        if acc_g > ZERO:
            excluded_non_device_g += acc_g
            excluded_items.append({"name": "accessories", "role": "accessory", "weight_g": _q4(acc_g)})

    device_net_weight_g = sum(weights.values(), ZERO)
    if device_net_weight_g <= ZERO:
        raise ValueError(f"Device-only net weight must be > 0 g for SKU '{sku}'.")

    total_annex_iv_metal_g = weights["steel"] + weights["aluminum"] + weights["copper"]
    applicable_metal_g = sum((weights[m] for m in app_metals), ZERO)

    # Exact ratio in percentage using Decimal (no binary float rounding error at 15.00%)
    exact_ratio_pct = (applicable_metal_g * HUNDRED) / device_net_weight_g
    is_base_metal_chapter = chapter in BASE_METAL_EXCLUDED_CHAPTERS

    # Packaging dilution anti-cheat check
    if excluded_non_device_g > ZERO:
        diluted_ratio_pct = (applicable_metal_g * HUNDRED) / (device_net_weight_g + excluded_non_device_g)
        msg = (
            f"PACKAGING/ACCESSORY ANTI-CHEAT: Excluded {_q2(excluded_non_device_g)} g of non-device "
            f"packaging/accessories from denominator. Device-only ratio is {_q4(exact_ratio_pct)}% "
            f"(vs invalid packaged-weight ratio {_q4(diluted_ratio_pct)}%)."
        )
        if exact_ratio_pct >= THRESHOLD_PCT and diluted_ratio_pct < THRESHOLD_PCT:
            msg += (
                " CRITICAL: Packaging dilution would have falsely pushed ratio below 15.0%; "
                "rejected per Proclamation 11021 device-only net weight discipline."
            )
        anti_cheat_warnings.append(msg)

    # Exemption decision logic
    if is_base_metal_chapter:
        status = "INELIGIBLE_BASE_METAL_CHAPTER"
        exempt_9903_82_03 = False
        suggested_ch99_ref = "INELIGIBLE_CH72_73_74_76"
        decision_reason = (
            f"WCO HS chapter {chapter} (Chapters 72/73/74/76 base metals & articles) is "
            f"statutorily excluded from the 9903.82.03 <15.0% safe harbor under Proclamation 11021."
        )
    elif applicable_metal_g == ZERO:
        status = "PASS_ZERO_APPLICABLE_METAL"
        exempt_9903_82_03 = True
        suggested_ch99_ref = "9903.82.01"
        decision_reason = (
            "0.00% applicable Annex IV metal by device-only net weight; reference 9903.82.01 "
            "(0% applicable metal) for broker verification."
        )
        if total_annex_iv_metal_g > ZERO:
            anti_cheat_warnings.append(
                f"OTHER_ANNEX_IV_METAL_PRESENT: Device contains {_q2(total_annex_iv_metal_g)} g of "
                f"steel/aluminum/copper outside the selected applicable_metals subset ({', '.join(app_metals)}). "
                f"Confirm Proclamation 11021/11032 Annex IV scope with a licensed customs broker."
            )
    elif exact_ratio_pct < THRESHOLD_PCT:
        status = "PASS_9903_82_03_SAFE_HARBOR"
        exempt_9903_82_03 = True
        suggested_ch99_ref = "9903.82.03"
        decision_reason = (
            f"Device-only applicable metal ratio {_q4(exact_ratio_pct)}% is strictly < 15.00% "
            f"outside Chapters 72/73/74/76; qualifies for 9903.82.03 engineering safe harbor."
        )
    else:
        status = "FAIL_EXCEEDS_15PCT_THRESHOLD"
        exempt_9903_82_03 = False
        suggested_ch99_ref = "SECTION_232_FULL_VALUE_EXPOSURE"
        decision_reason = (
            f"Device-only applicable metal ratio {_q4(exact_ratio_pct)}% is >= 15.00%; "
            f"ineligible for 9903.82.03 safe harbor and exposed to full-customs-value Section 232 duty."
        )

    # Duty exposure & Weight-Reduction Tax-Savings Simulator
    cv_usd = _dec(customs_value_usd, field_name="customs_value_usd")
    rate_pct = _dec(section232_rate_pct, field_name="section232_rate_pct")
    target_pct = _dec(target_ratio_pct, field_name="target_ratio_pct")
    k_poly = _dec(polymer_density_ratio, field_name="polymer_density_ratio")

    if cv_usd < ZERO:
        raise ValueError(f"customs_value_usd must be >= 0 (got {cv_usd}).")
    if rate_pct < ZERO or rate_pct > Decimal("500"):
        raise ValueError(f"section232_rate_pct must be between 0 and 500 (got {rate_pct}).")
    if target_pct <= ZERO or target_pct >= THRESHOLD_PCT:
        raise ValueError(f"target_ratio_pct must be strictly between 0 and 15.0 (got {target_pct}).")
    if k_poly < ZERO:
        raise ValueError(f"polymer_density_ratio must be >= 0 (got {k_poly}).")

    current_232_duty_per_unit = ZERO if exempt_9903_82_03 else (cv_usd * rate_pct / HUNDRED)
    current_232_duty_per_1000 = current_232_duty_per_unit * THOUSAND

    simulator: Dict[str, Any]
    if is_base_metal_chapter:
        simulator = {
            "applicable": False,
            "pure_removal_feasible": False,
            "polymer_sub_feasible": False,
            "reason": f"Chapter {chapter} base-metal articles cannot qualify via <15% weight reduction.",
            "target_ratio_pct": _q2(target_pct),
            "pure_metal_removal_g": 0.0,
            "polymer_sub_metal_to_replace_g": 0.0,
            "polymer_sub_added_polymer_g": 0.0,
            "polymer_sub_net_weight_delta_g": 0.0,
            "savings_per_unit_usd": 0.0,
            "savings_per_1000_units_usd": 0.0,
        }
    elif exempt_9903_82_03:
        headroom_pct = THRESHOLD_PCT - exact_ratio_pct
        # Max extra metal grams before hitting 15%: (M + x)/(W + x) = 0.15 => x = (0.15W - M)/0.85
        r_lim = THRESHOLD_PCT / HUNDRED
        headroom_metal_g = ((r_lim * device_net_weight_g) - applicable_metal_g) / (Decimal("1") - r_lim)
        simulator = {
            "applicable": False,
            "pure_removal_feasible": False,
            "polymer_sub_feasible": False,
            "reason": "Already strictly below 15.00% threshold; no weight reduction needed.",
            "target_ratio_pct": _q2(target_pct),
            "safety_margin_pct": _q4(headroom_pct),
            "metal_weight_headroom_g": _q4(max(ZERO, headroom_metal_g)),
            "pure_metal_removal_g": 0.0,
            "polymer_sub_metal_to_replace_g": 0.0,
            "polymer_sub_added_polymer_g": 0.0,
            "polymer_sub_net_weight_delta_g": 0.0,
            "savings_per_unit_usd": 0.0,
            "savings_per_1000_units_usd": 0.0,
        }
    else:
        r = target_pct / HUNDRED
        non_applicable_weight_g = device_net_weight_g - applicable_metal_g

        # Path 1: Pure metal removal (M - dm) / (W - dm) = r  =>  dm = (M - rW) / (1 - r)
        # Physically infeasible when device is 100% applicable metal (non_applicable_weight_g == 0)
        if non_applicable_weight_g <= ZERO:
            pure_removal_feasible = False
            pure_remove_g_out: Optional[float] = None
            pure_new_device_g_out: Optional[float] = None
            pure_removal_note = (
                "Pure metal removal is physically infeasible because device is 100% applicable metal "
                "(0 g non-metal mass); removing metal alone would leave a 0 g device. Use polymer substitution."
            )
        else:
            pure_removal_feasible = True
            pure_remove_g = (applicable_metal_g - (r * device_net_weight_g)) / (Decimal("1") - r)
            pure_new_device_g = device_net_weight_g - pure_remove_g
            pure_remove_g_out = _q4(pure_remove_g)
            pure_new_device_g_out = _q4(pure_new_device_g)
            pure_removal_note = "Feasible via direct metal mass reduction."

        # Path 2: Polymer substitution (replace dm metal with k*dm polymer)
        # (M - dm) / (W - (1 - k)*dm) = r  =>  dm = (M - rW) / (1 - r*(1 - k))
        denom_poly = Decimal("1") - (r * (Decimal("1") - k_poly))
        if denom_poly <= ZERO or (non_applicable_weight_g <= ZERO and k_poly <= ZERO):
            polymer_sub_feasible = False
            poly_replace_g_out: Optional[float] = None
            added_poly_g_out: Optional[float] = None
            poly_net_delta_g_out: Optional[float] = None
            poly_new_device_g_out: Optional[float] = None
        else:
            polymer_sub_feasible = True
            poly_replace_g = (applicable_metal_g - (r * device_net_weight_g)) / denom_poly
            added_poly_g = k_poly * poly_replace_g
            poly_net_delta_g = added_poly_g - poly_replace_g
            poly_new_device_g = device_net_weight_g + poly_net_delta_g
            poly_replace_g_out = _q4(poly_replace_g)
            added_poly_g_out = _q4(added_poly_g)
            poly_net_delta_g_out = _q4(poly_net_delta_g)
            poly_new_device_g_out = _q4(poly_new_device_g)

        savings_unit = current_232_duty_per_unit if (pure_removal_feasible or polymer_sub_feasible) else ZERO
        savings_1000 = savings_unit * THOUSAND

        simulator = {
            "applicable": True,
            "pure_removal_feasible": pure_removal_feasible,
            "pure_removal_note": pure_removal_note,
            "polymer_sub_feasible": polymer_sub_feasible,
            "target_ratio_pct": _q2(target_pct),
            "polymer_density_ratio_assumed": _q4(k_poly),
            "pure_metal_removal_g": pure_remove_g_out,
            "pure_removal_projected_device_g": pure_new_device_g_out,
            "polymer_sub_metal_to_replace_g": poly_replace_g_out,
            "polymer_sub_added_polymer_g": added_poly_g_out,
            "polymer_sub_net_weight_delta_g": poly_net_delta_g_out,
            "polymer_sub_projected_device_g": poly_new_device_g_out,
            "projected_232_duty_per_unit_usd": 0.0,
            "savings_per_unit_usd": _q2(savings_unit),
            "savings_per_1000_units_usd": _q2(savings_1000),
        }

    # CSMS #68253075 / #68855869 ready kg worksheet row
    csms_row = {
        "sku": sku,
        "product_name": product_name,
        "wco_hs6_reference": hs6,
        "wco_chapter": chapter,
        "applicable_metals": ",".join(app_metals),
        "steel_kg": _q6(weights["steel"] / THOUSAND),
        "aluminum_kg": _q6(weights["aluminum"] / THOUSAND),
        "copper_kg": _q6(weights["copper"] / THOUSAND),
        "applicable_metal_kg": _q6(applicable_metal_g / THOUSAND),
        "device_net_weight_kg": _q6(device_net_weight_g / THOUSAND),
        "metal_weight_ratio_pct": _q4(exact_ratio_pct),
        "excluded_non_device_kg": _q6(excluded_non_device_g / THOUSAND),
        "suggested_ch99_reference": suggested_ch99_ref,
        "csms_worksheet_note": (
            "Pre-brokerage engineering worksheet for CBP CSMS #68253075 / #68855869 kg reporting; "
            "verify with licensed customs broker before ACE filing."
        ),
    }

    return {
        "sku": sku,
        "product_name": product_name,
        "wco_hs6_reference": hs6,
        "wco_chapter": chapter,
        "base_metal_chapter_excluded": is_base_metal_chapter,
        "applicable_metals": list(app_metals),
        "applicable_metals_source": app_metals_source,
        "weights_g": {
            "steel_g": _q4(weights["steel"]),
            "aluminum_g": _q4(weights["aluminum"]),
            "copper_g": _q4(weights["copper"]),
            "total_annex_iv_metal_g": _q4(total_annex_iv_metal_g),
            "applicable_metal_g": _q4(applicable_metal_g),
            "other_metal_g": _q4(weights["other_metal"]),
            "non_metal_g": _q4(weights["non_metal"]),
            "device_net_weight_g": _q4(device_net_weight_g),
            "excluded_non_device_g": _q4(excluded_non_device_g),
        },
        "excluded_non_device_items": excluded_items,
        "metal_weight_ratio_pct": _q4(exact_ratio_pct),
        "threshold_pct": float(THRESHOLD_PCT),
        "exempt_9903_82_03": exempt_9903_82_03,
        "status": status,
        "suggested_ch99_reference": suggested_ch99_ref,
        "decision_reason": decision_reason,
        "duty_exposure": {
            "customs_value_usd": _q2(cv_usd),
            "section232_rate_pct": _q2(rate_pct),
            "estimated_232_duty_per_unit_usd": _q2(current_232_duty_per_unit),
            "estimated_232_duty_per_1000_units_usd": _q2(current_232_duty_per_1000),
        },
        "weight_reduction_simulator": simulator,
        "csms_worksheet_row": csms_row,
        "anti_cheat_warnings": anti_cheat_warnings,
    }


def audit_single_bom_response(payload: Dict[str, Any]) -> Dict[str, Any]:
    """API/Actor-friendly single SKU wrapper with SHA-256 fingerprint & compliance envelope."""
    result = calculate_section232_sku(
        sku=str(payload.get("sku") or "SKU-001"),
        product_name=str(payload.get("product_name") or ""),
        wco_hs6=str(payload.get("wco_hs6") or payload.get("hs6") or "851822"),
        components=payload.get("components"),
        steel_g=payload.get("steel_g"),
        aluminum_g=payload.get("aluminum_g"),
        copper_g=payload.get("copper_g"),
        other_metal_g=payload.get("other_metal_g"),
        non_metal_g=payload.get("non_metal_g"),
        packaging_g=payload.get("packaging_g"),
        accessory_g=payload.get("accessory_g"),
        applicable_metals=payload.get("applicable_metals"),
        customs_value_usd=payload.get("customs_value_usd", 0),
        section232_rate_pct=payload.get("section232_rate_pct", 25),
        target_ratio_pct=payload.get("target_ratio_pct", 14.5),
        polymer_density_ratio=payload.get("polymer_density_ratio", 0.45),
    )
    return {
        "compliance": build_compliance_envelope(),
        "reproducibility": {
            "input_sha256": compute_sha256(payload),
            "output_sha256": compute_sha256(result),
        },
        "result": result,
    }


def _export_audit_csv(results: Sequence[Dict[str, Any]]) -> str:
    """Serialize batch Section 232 results to a CSMS-ready CSV with mandatory disclaimer."""
    buf = io.StringIO()
    buf.write(f"# {MANDATORY_DISCLAIMER_SHORT}\n")
    fieldnames = [
        "sku",
        "product_name",
        "wco_hs6_reference",
        "wco_chapter",
        "status",
        "exempt_9903_82_03",
        "suggested_ch99_reference",
        "applicable_metals",
        "steel_kg",
        "aluminum_kg",
        "copper_kg",
        "applicable_metal_kg",
        "device_net_weight_kg",
        "excluded_non_device_kg",
        "metal_weight_ratio_pct",
        "customs_value_usd",
        "section232_rate_pct",
        "estimated_232_duty_per_unit_usd",
        "pure_metal_removal_g",
        "polymer_sub_metal_to_replace_g",
        "savings_per_unit_usd",
        "savings_per_1000_units_usd",
        "anti_cheat_warnings",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for item in results:
        csms = item["csms_worksheet_row"]
        sim = item["weight_reduction_simulator"]
        duty = item["duty_exposure"]
        raw_row = {
            "sku": item["sku"],
            "product_name": item["product_name"],
            "wco_hs6_reference": item["wco_hs6_reference"],
            "wco_chapter": item["wco_chapter"],
            "status": item["status"],
            "exempt_9903_82_03": item["exempt_9903_82_03"],
            "suggested_ch99_reference": item["suggested_ch99_reference"],
            "applicable_metals": csms["applicable_metals"],
            "steel_kg": csms["steel_kg"],
            "aluminum_kg": csms["aluminum_kg"],
            "copper_kg": csms["copper_kg"],
            "applicable_metal_kg": csms["applicable_metal_kg"],
            "device_net_weight_kg": csms["device_net_weight_kg"],
            "excluded_non_device_kg": csms["excluded_non_device_kg"],
            "metal_weight_ratio_pct": item["metal_weight_ratio_pct"],
            "customs_value_usd": duty["customs_value_usd"],
            "section232_rate_pct": duty["section232_rate_pct"],
            "estimated_232_duty_per_unit_usd": duty["estimated_232_duty_per_unit_usd"],
            "pure_metal_removal_g": "N/A" if sim["pure_metal_removal_g"] is None else sim["pure_metal_removal_g"],
            "polymer_sub_metal_to_replace_g": (
                "N/A" if sim["polymer_sub_metal_to_replace_g"] is None else sim["polymer_sub_metal_to_replace_g"]
            ),
            "savings_per_unit_usd": sim["savings_per_unit_usd"],
            "savings_per_1000_units_usd": sim["savings_per_1000_units_usd"],
            "anti_cheat_warnings": " | ".join(item["anti_cheat_warnings"]),
        }
        writer.writerow({k: sanitize_csv_cell(v) for k, v in raw_row.items()})
    return buf.getvalue()


def audit_batch_bom_csv(
    csv_text: str,
    *,
    default_section232_rate_pct: float = 25.0,
    target_ratio_pct: float = 14.5,
    polymer_density_ratio: float = 0.45,
) -> Dict[str, Any]:
    """Audit 1 to 10,000+ SKUs from CSV (supports both 1-row-per-SKU and multi-row-per-SKU BOMs).

    Returns structured JSON summary, per-SKU results, CSMS rows, downloadable CSV text,
    and deterministic SHA-256 input/output reproducibility fingerprints.
    """
    normalized_csv = csv_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized_csv:
        raise ValueError("CSV input is empty.")

    input_sha256 = compute_sha256(normalized_csv)
    reader = csv.DictReader(io.StringIO(normalized_csv))
    if not reader.fieldnames:
        raise ValueError("CSV header row is missing.")

    headers = {h.strip().lower() for h in reader.fieldnames if h}
    is_component_level = "material_type" in headers and "weight_g" in headers

    results: List[Dict[str, Any]] = []

    if is_component_level:
        grouped: Dict[str, Dict[str, Any]] = {}
        order_keys: List[str] = []
        for raw_row in reader:
            row = {k.strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in raw_row.items() if k}
            sku = row.get("sku")
            if not sku:
                continue
            if sku not in grouped:
                order_keys.append(sku)
                grouped[sku] = {
                    "sku": sku,
                    "product_name": row.get("product_name", ""),
                    "wco_hs6": row.get("wco_hs6") or row.get("hs6") or "",
                    "customs_value_usd": row.get("customs_value_usd") or "",
                    "section232_rate_pct": row.get("section232_rate_pct") or "",
                    "applicable_metals": row.get("applicable_metals") or None,
                    "components": [],
                }
            else:
                g = grouped[sku]
                if not g["product_name"] and row.get("product_name"):
                    g["product_name"] = row["product_name"]
                if not g["wco_hs6"] and (row.get("wco_hs6") or row.get("hs6")):
                    g["wco_hs6"] = row.get("wco_hs6") or row.get("hs6")
                if not g["customs_value_usd"] and row.get("customs_value_usd"):
                    g["customs_value_usd"] = row["customs_value_usd"]
                if not g["section232_rate_pct"] and row.get("section232_rate_pct"):
                    g["section232_rate_pct"] = row["section232_rate_pct"]
                if not g["applicable_metals"] and row.get("applicable_metals"):
                    g["applicable_metals"] = row["applicable_metals"]
            grouped[sku]["components"].append(
                {
                    "name": row.get("part_name") or row.get("component_name") or "part",
                    "material_type": row.get("material_type") or "non_metal",
                    "weight_g": row.get("weight_g") or 0,
                    "quantity": row.get("quantity") or 1,
                    "component_role": row.get("component_role") or row.get("role") or "device",
                }
            )
        for sku in order_keys:
            g = grouped[sku]
            results.append(
                calculate_section232_sku(
                    sku=g["sku"],
                    product_name=g["product_name"],
                    wco_hs6=g["wco_hs6"] or "851822",
                    components=g["components"],
                    applicable_metals=g["applicable_metals"],
                    customs_value_usd=g["customs_value_usd"] or 0,
                    section232_rate_pct=g["section232_rate_pct"] or default_section232_rate_pct,
                    target_ratio_pct=target_ratio_pct,
                    polymer_density_ratio=polymer_density_ratio,
                )
            )
    else:
        for raw_row in reader:
            row = {k.strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in raw_row.items() if k}
            sku = row.get("sku")
            if not sku:
                continue
            results.append(
                calculate_section232_sku(
                    sku=sku,
                    product_name=row.get("product_name", ""),
                    wco_hs6=row.get("wco_hs6") or row.get("hs6") or "851822",
                    steel_g=row.get("steel_g", 0),
                    aluminum_g=row.get("aluminum_g", 0),
                    copper_g=row.get("copper_g", 0),
                    other_metal_g=row.get("other_metal_g", 0),
                    non_metal_g=row.get("non_metal_g", 0),
                    packaging_g=row.get("packaging_g", 0),
                    accessory_g=row.get("accessory_g", 0),
                    applicable_metals=row.get("applicable_metals") or None,
                    customs_value_usd=row.get("customs_value_usd") or 0,
                    section232_rate_pct=row.get("section232_rate_pct") or default_section232_rate_pct,
                    target_ratio_pct=target_ratio_pct,
                    polymer_density_ratio=polymer_density_ratio,
                )
            )

    # Aggregate portfolio metrics
    status_counts: Dict[str, int] = defaultdict(int)
    total_exposure_per_1000 = Decimal("0")
    total_recoverable_per_1000 = Decimal("0")
    anti_cheat_flagged = 0

    for item in results:
        status_counts[item["status"]] += 1
        total_exposure_per_1000 += _dec(item["duty_exposure"]["estimated_232_duty_per_1000_units_usd"])
        total_recoverable_per_1000 += _dec(item["weight_reduction_simulator"]["savings_per_1000_units_usd"])
        if item["anti_cheat_warnings"]:
            anti_cheat_flagged += 1

    summary = {
        "total_skus": len(results),
        "pass_9903_82_03_count": status_counts["PASS_9903_82_03_SAFE_HARBOR"],
        "pass_zero_metal_9903_82_01_count": status_counts["PASS_ZERO_APPLICABLE_METAL"],
        "fail_over_15pct_count": status_counts["FAIL_EXCEEDS_15PCT_THRESHOLD"],
        "ineligible_base_metal_chapter_count": status_counts["INELIGIBLE_BASE_METAL_CHAPTER"],
        "anti_cheat_warning_skus": anti_cheat_flagged,
        "total_estimated_232_exposure_per_1000_units_usd": _q2(total_exposure_per_1000),
        "total_weight_reduction_savings_per_1000_units_usd": _q2(total_recoverable_per_1000),
    }

    audit_csv = _export_audit_csv(results)
    core_output = {"summary": summary, "results": results}
    output_sha256 = compute_sha256(core_output)

    return {
        "compliance": build_compliance_envelope(),
        "reproducibility": {
            "input_sha256": input_sha256,
            "output_sha256": output_sha256,
            "csv_sha256": compute_sha256(audit_csv),
        },
        "summary": summary,
        "results": results,
        "audit_csv": audit_csv,
    }
