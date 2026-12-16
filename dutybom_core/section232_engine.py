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
import re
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
RUSSIAN_ALUMINUM_ORIGINS = frozenset({"RU", "RUS", "RUSSIA", "RUSSIAN FEDERATION"})
# Standard ISO-3166-1 alpha-2 non-Russian country codes (excluding RU and ambiguous placeholders NA/XX/ZZ/UN/UK)
NON_RUSSIAN_ALUMINUM_ISO2_CODES = frozenset(
    {
        "AD", "AE", "AF", "AG", "AI", "AL", "AM", "AO", "AR", "AS", "AT", "AU", "AW", "AX", "AZ",
        "BA", "BB", "BD", "BE", "BF", "BG", "BH", "BI", "BJ", "BL", "BM", "BN", "BO", "BQ", "BR",
        "BS", "BT", "BW", "BY", "BZ", "CA", "CC", "CD", "CF", "CG", "CH", "CI", "CK", "CL", "CM",
        "CN", "CO", "CR", "CU", "CV", "CW", "CX", "CY", "CZ", "DE", "DJ", "DK", "DM", "DO", "DZ",
        "EC", "EE", "EG", "EH", "ER", "ES", "ET", "FI", "FJ", "FK", "FM", "FO", "FR", "GA", "GB",
        "GD", "GE", "GF", "GG", "GH", "GI", "GL", "GM", "GN", "GP", "GQ", "GR", "GT", "GU", "GW",
        "GY", "HK", "HN", "HR", "HT", "HU", "ID", "IE", "IL", "IM", "IN", "IO", "IQ", "IR", "IS",
        "IT", "JE", "JM", "JO", "JP", "KE", "KG", "KH", "KI", "KM", "KN", "KP", "KR", "KW", "KY",
        "KZ", "LA", "LB", "LC", "LI", "LK", "LR", "LS", "LT", "LU", "LV", "LY", "MA", "MC", "MD",
        "ME", "MF", "MG", "MH", "MK", "ML", "MM", "MN", "MO", "MP", "MQ", "MR", "MS", "MT", "MU",
        "MV", "MW", "MX", "MY", "MZ", "NC", "NE", "NF", "NG", "NI", "NL", "NO", "NP", "NR", "NU",
        "NZ", "OM", "PA", "PE", "PF", "PG", "PH", "PK", "PL", "PM", "PN", "PR", "PS", "PT", "PW",
        "PY", "QA", "RE", "RO", "RS", "RW", "SA", "SB", "SC", "SD", "SE", "SG", "SH", "SI", "SJ",
        "SK", "SL", "SM", "SN", "SO", "SR", "SS", "ST", "SV", "SX", "SY", "SZ", "TC", "TD", "TG",
        "TH", "TJ", "TK", "TL", "TM", "TN", "TO", "TR", "TT", "TV", "TW", "TZ", "UA", "UG", "US",
        "UY", "UZ", "VA", "VC", "VE", "VG", "VI", "VN", "VU", "WF", "WS", "YE", "YT", "ZA", "ZM",
        "ZW",
    }
)
NON_RUSSIAN_ALUMINUM_COUNTRY_NAMES = frozenset(
    {
        "ARGENTINA", "AUSTRALIA", "AUSTRIA", "AZERBAIJAN", "BAHRAIN", "BELGIUM",
        "BOSNIA AND HERZEGOVINA", "BRAZIL", "BULGARIA", "CANADA", "CHILE", "CHINA",
        "COLOMBIA", "CROATIA", "CZECH REPUBLIC", "CZECHIA", "DENMARK", "EGYPT", "ESTONIA",
        "FINLAND", "FRANCE", "GERMANY", "GREAT BRITAIN", "GREECE", "HONG KONG", "HUNGARY",
        "ICELAND", "INDIA", "INDONESIA", "IRELAND", "ISRAEL", "ITALY", "JAPAN", "KAZAKHSTAN",
        "KOREA", "LATVIA", "LITHUANIA", "LUXEMBOURG", "MALAYSIA", "MEXICO", "MOROCCO",
        "MOZAMBIQUE", "NAMIBIA", "NETHERLANDS", "NEW ZEALAND", "NORWAY", "OMAN",
        "PEOPLE'S REPUBLIC OF CHINA", "PERU", "PHILIPPINES", "POLAND", "PORTUGAL", "QATAR",
        "REPUBLIC OF KOREA", "ROMANIA", "SAUDI ARABIA", "SINGAPORE", "SLOVAKIA", "SLOVENIA",
        "SOUTH AFRICA", "SOUTH KOREA", "SPAIN", "SWEDEN", "SWITZERLAND", "TAIWAN",
        "TAJIKISTAN", "THAILAND", "TURKEY", "TURKIYE", "UAE", "UKRAINE",
        "UNITED ARAB EMIRATES", "UNITED KINGDOM", "UNITED STATES",
        "UNITED STATES OF AMERICA", "USA", "VIET NAM", "VIETNAM",
    }
)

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
STRICT_HS_CODE_FORMAT_RE = re.compile(r"^[0-9]+(?:[.\-\s]+[0-9]+)*$")


def _validate_s232_hs_format(raw_hs: str) -> str:
    cleaned = str(raw_hs or "").strip()
    if cleaned and not STRICT_HS_CODE_FORMAT_RE.match(cleaned):
        raise ValueError(
            "Invalid 'wco_hs6' format (fail-closed): expected digits with optional '.', '-', or spaces only; "
            "letters, slashes, parentheses, and annotations are not allowed."
        )
    return cleaned

S232_SUMMARY_WEIGHT_COLS = frozenset(
    {
        "steel_g",
        "aluminum_g",
        "copper_g",
        "other_metal_g",
        "non_metal_g",
        "packaging_g",
        "accessory_g",
    }
)
S232_COMPONENT_ONLY_COLS = frozenset(
    {
        "material_type",
        "weight_g",
        "part_name",
        "component_role",
        "quantity",
    }
)

# Canonical header alias map used to reject duplicate or alias-colliding CSV columns (fail-closed)
S232_CSV_HEADER_ALIASES: Dict[str, str] = {
    "wco_hs6": "wco_hs6",
    "hs6": "wco_hs6",
    "steel_g": "steel_g",
    "steel_weight_g": "steel_g",
    "aluminum_g": "aluminum_g",
    "aluminium_g": "aluminum_g",
    "aluminum_weight_g": "aluminum_g",
    "aluminium_weight_g": "aluminum_g",
    "copper_g": "copper_g",
    "copper_weight_g": "copper_g",
    "other_metal_g": "other_metal_g",
    "other_metal_weight_g": "other_metal_g",
    "non_metal_g": "non_metal_g",
    "non_metal_weight_g": "non_metal_g",
    "packaging_g": "packaging_g",
    "packaging_weight_g": "packaging_g",
    "accessory_g": "accessory_g",
    "accessory_weight_g": "accessory_g",
    "part_name": "part_name",
    "component_name": "part_name",
    "material_type": "material_type",
    "material": "material_type",
    "component_role": "component_role",
    "role": "component_role",
    "aluminum_smelt_cast_country": "aluminum_smelt_cast_country",
    "al_smelt_cast_country": "aluminum_smelt_cast_country",
    "smelt_cast_country": "aluminum_smelt_cast_country",
    "non_russian_aluminum_attested": "non_russian_aluminum_attested",
}


def _validate_s232_csv_headers(fieldnames: Sequence[Optional[str]]) -> None:
    seen_norm: Dict[str, str] = {}
    seen_canonical: Dict[str, str] = {}
    for raw_h in fieldnames:
        if raw_h is None:
            continue
        cleaned = raw_h.strip()
        norm = cleaned.lower()
        if not norm:
            continue
        if norm in seen_norm:
            raise ValueError(
                f"Duplicate CSV header '{cleaned}' (normalized '{norm}') is not allowed; "
                f"remove duplicate columns so weights/parameters cannot silently overwrite each other."
            )
        seen_norm[norm] = cleaned
        canonical = S232_CSV_HEADER_ALIASES.get(norm, norm)
        if canonical in seen_canonical:
            raise ValueError(
                f"Conflicting CSV header aliases '{seen_canonical[canonical]}' and '{cleaned}' "
                f"both map to canonical field '{canonical}'; keep only one column."
            )
        seen_canonical[canonical] = cleaned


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


def _normalize_smelt_cast_country(raw: Optional[str]) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bool):
        raise ValueError(f"Invalid boolean value for aluminum_smelt_cast_country: {raw!r}")
    return re.sub(r"\s+", " ", str(raw).strip()).upper()


def _classify_aluminum_origin(raw: Optional[str]) -> Tuple[str, str]:
    """Return (normalized_origin, classification) in {'missing', 'russian', 'valid_non_russian', 'unrecognized'}."""
    al_origin = _normalize_smelt_cast_country(raw)
    if not al_origin:
        return ("", "missing")
    if al_origin in RUSSIAN_ALUMINUM_ORIGINS:
        return (al_origin, "russian")
    if al_origin in NON_RUSSIAN_ALUMINUM_ISO2_CODES or al_origin in NON_RUSSIAN_ALUMINUM_COUNTRY_NAMES:
        return (al_origin, "valid_non_russian")
    return (al_origin, "unrecognized")


def _parse_optional_bool(raw: Any, *, field_name: str) -> Optional[bool]:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        norm = raw.strip().lower()
        if not norm:
            return None
        if norm in ("true", "1", "yes", "y"):
            return True
        if norm in ("false", "0", "no", "n"):
            return False
    raise ValueError(f"Invalid boolean value for {field_name}: {raw!r} (expected true/false).")


def _q2(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _q4(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def _q6(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP))


_STEEL_SUBSTRINGS = (
    "steel",
    "stainless",
    "ss304",
    "ss316",
    "ss201",
    "ss430",
    "carbon_steel",
    "galvanized",
    "galvanised",
    "cast_iron",
    "wrought_iron",
    "ductile_iron",
    "pig_iron",
    "iron_steel",
    "tinplate",
)
_ALUMINUM_SUBSTRINGS = (
    "aluminum",
    "aluminium",
    "al6061",
    "al6063",
    "al7075",
    "al5052",
    "al3003",
    "adc12",
    "alloy_al",
)
_COPPER_SUBSTRINGS = (
    "copper",
    "brass",
    "bronze",
    "c11000",
    "c26000",
)
_OTHER_METAL_TOKENS = frozenset(
    {
        "other_metal",
        "zinc",
        "zamak",
        "titanium",
        "ti6al4v",
        "magnesium",
        "nickel",
        "tin",
        "gold",
        "silver",
        "tungsten",
        "lead",
        "cobalt",
        "chromium",
        "chrome",
    }
)
_NON_METAL_EXACT = frozenset(
    {
        "non_metal",
        "nonmetal",
        "plastic",
        "polymer",
        "abs",
        "abs_pc",
        "pc_abs",
        "polycarbonate",
        "pc",
        "pp",
        "polypropylene",
        "pe",
        "polyethylene",
        "hdpe",
        "ldpe",
        "pvc",
        "nylon",
        "pa6",
        "pa66",
        "pa12",
        "pa6_gf30",
        "pa66_gf30",
        "pom",
        "acetal",
        "delrin",
        "tpu",
        "tpe",
        "silicone",
        "rubber",
        "epdm",
        "neoprene",
        "wood",
        "bamboo",
        "glass",
        "ceramic",
        "porcelain",
        "fabric",
        "textile",
        "cotton",
        "polyester",
        "leather",
        "paper",
        "cardboard",
        "foam",
        "epe",
        "eva",
        "pcb",
        "pcba",
        "fr4",
        "battery",
        "lithium",
        "li_ion",
        "composite",
        "carbon_fiber",
        "carbon_fibre",
        "fiberglass",
        "fibreglass",
        "resin",
        "epoxy",
        "acrylic",
        "pmma",
        "ptfe",
        "teflon",
        "pet",
        "petg",
        "pbt",
        "peek",
        "other_non_metal",
    }
)
_NON_METAL_TOKENS = frozenset(
    {
        "non",
        "metal",
        "nonmetal",
        "plastic",
        "polymer",
        "abs",
        "pc",
        "polycarbonate",
        "pp",
        "polypropylene",
        "pe",
        "polyethylene",
        "hdpe",
        "ldpe",
        "pvc",
        "nylon",
        "pa6",
        "pa66",
        "pa12",
        "gf30",
        "gf",
        "pom",
        "acetal",
        "delrin",
        "tpu",
        "tpe",
        "silicone",
        "rubber",
        "epdm",
        "neoprene",
        "wood",
        "bamboo",
        "glass",
        "ceramic",
        "porcelain",
        "fabric",
        "textile",
        "cotton",
        "polyester",
        "leather",
        "paper",
        "cardboard",
        "foam",
        "epe",
        "eva",
        "pcb",
        "pcba",
        "fr4",
        "battery",
        "lithium",
        "li",
        "ion",
        "composite",
        "carbon",
        "fiber",
        "fibre",
        "fiberglass",
        "fibreglass",
        "resin",
        "epoxy",
        "acrylic",
        "pmma",
        "ptfe",
        "teflon",
        "pet",
        "petg",
        "pbt",
        "peek",
        "other",
    }
)


def _normalize_material(raw: str) -> str:
    m = re.sub(r"[\s\-/]+", "_", (raw or "").strip().lower()).strip("_")
    if not m:
        raise ValueError(
            "Component material_type is missing or empty (fail-closed); specify an explicit metal or non-metal material."
        )
    tokens = set(m.split("_"))
    if any(sub in m for sub in _STEEL_SUBSTRINGS) or "iron" in tokens:
        return "steel"
    if any(sub in m for sub in _ALUMINUM_SUBSTRINGS) or "al" in tokens:
        return "aluminum"
    if any(sub in m for sub in _COPPER_SUBSTRINGS) or m.startswith("cu_") or "cu" in tokens:
        return "copper"
    if m in _OTHER_METAL_TOKENS or tokens.intersection(_OTHER_METAL_TOKENS):
        return "other_metal"
    if m in _NON_METAL_EXACT or (tokens and tokens.issubset(_NON_METAL_TOKENS) and tokens != {"metal"} and tokens != {"other"}):
        return "non_metal"
    raise ValueError(
        f"Unrecognized component material {raw!r} (fail-closed): cannot safely classify as non-metal. "
        f"Specify steel/aluminum/copper, another explicit metal, or an explicit non-metal material."
    )


def _is_non_device_component(comp: Dict[str, Any]) -> bool:
    if comp.get("is_packaging") is True or comp.get("is_accessory") is True:
        return True
    raw_role = comp.get("component_role")
    if raw_role is None or str(raw_role).strip() == "":
        raw_role = comp.get("role")
    role = str(raw_role or "").strip().lower().replace("-", "_").replace(" ", "_")
    if role in NON_DEVICE_ROLES:
        return True
    if role in ("device", "product", "main", "component", "core", "housing", "part"):
        return False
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
    wco_hs6: str = "",
    components: Optional[List[Dict[str, Any]]] = None,
    steel_g: Optional[float | str | Decimal] = None,
    aluminum_g: Optional[float | str | Decimal] = None,
    copper_g: Optional[float | str | Decimal] = None,
    other_metal_g: Optional[float | str | Decimal] = None,
    non_metal_g: Optional[float | str | Decimal] = None,
    packaging_g: Optional[float | str | Decimal] = None,
    accessory_g: Optional[float | str | Decimal] = None,
    applicable_metals: Optional[Sequence[str] | str] = None,
    aluminum_smelt_cast_country: Optional[str] = None,
    non_russian_aluminum_attested: Optional[bool | str] = None,
    customs_value_usd: float | str | Decimal = 0,
    section232_rate_pct: float | str | Decimal = 25,
    target_ratio_pct: float | str | Decimal = 14.5,
    polymer_density_ratio: float | str | Decimal = 0.45,
) -> Dict[str, Any]:
    """Evaluate a single SKU against Section 232 Proclamation 11021 (9903.82.03 <15.0%)."""
    cleaned_hs = _validate_s232_hs_format(str(wco_hs6))
    hs6, chapter, truncated_hs = normalize_wco_hs6(cleaned_hs)
    app_metals, app_metals_source = _parse_applicable_metals(applicable_metals, hs6)
    al_origin, al_origin_status = _classify_aluminum_origin(aluminum_smelt_cast_country)
    al_attested = _parse_optional_bool(non_russian_aluminum_attested, field_name="non_russian_aluminum_attested")
    is_russian_aluminum = al_origin_status == "russian"
    has_recognized_non_russian_origin = al_origin_status == "valid_non_russian"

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
            f"Input HS code (>6 digits) was truncated to 6-digit WCO HS reference "
            f"'{hs6}' only. DutyBOM.dev does not output or perform official 8/10-digit US CBP HTSUS "
            f"classification (19 CFR § 111.1 / CBP HQ H350722)."
        )

    summary_weight_inputs = {
        "steel_g": steel_g,
        "aluminum_g": aluminum_g,
        "copper_g": copper_g,
        "other_metal_g": other_metal_g,
        "non_metal_g": non_metal_g,
        "packaging_g": packaging_g,
        "accessory_g": accessory_g,
    }
    if components is not None:
        if not isinstance(components, list):
            raise ValueError(f"'components' must be a list of objects for SKU '{sku}'.")
        has_nonzero_summary = any(
            _dec(v, field_name=k) != ZERO
            for k, v in summary_weight_inputs.items()
            if v is not None and v != ""
        )
        if has_nonzero_summary:
            raise ValueError(
                "Mixed 'components' list and summary weight fields are not allowed in a single-SKU payload (fail-closed)."
            )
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
                mat = _normalize_material(str(comp.get("material_type") or comp.get("material") or ""))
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
    weight_threshold_met_under_15pct = bool(exact_ratio_pct < THRESHOLD_PCT)
    is_base_metal_chapter = chapter in BASE_METAL_EXCLUDED_CHAPTERS
    verified_reference_scope = bool(
        is_base_metal_chapter or (hs6 in ANNEX_IV_HS6_REFERENCE and has_minimum_hs_digits(str(wco_hs6)))
    )
    ref_metals = ANNEX_IV_HS6_REFERENCE.get(hs6)
    is_narrower_metal_override = bool(
        not is_base_metal_chapter
        and app_metals_source == "user_specified"
        and ref_metals is not None
        and not set(ref_metals).issubset(set(app_metals))
    )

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

    # CBP Russian aluminum smelt/cast exclusion check (whenever device contains >0 g aluminum)
    has_aluminum = weights["aluminum"] > ZERO
    if has_aluminum and is_russian_aluminum:
        anti_cheat_warnings.append(
            f"RUSSIAN_ALUMINUM_EXCLUDED_FROM_9903_82_03: Device contains {_q4(weights['aluminum'])} g of "
            f"aluminum with smelt/cast origin '{al_origin}'. Russian-origin aluminum is excluded from "
            f"the Proclamation 11021 9903.82.03 safe harbor."
        )

    # Exemption decision logic
    if is_base_metal_chapter:
        scope_status = "INELIGIBLE_BASE_METAL_CHAPTER"
        status = "INELIGIBLE_BASE_METAL_CHAPTER"
        exempt_9903_82_03 = False
        suggested_ch99_ref = "INELIGIBLE_CH72_73_74_76"
        decision_reason = (
            f"WCO HS chapter {chapter} (Chapters 72/73/74/76 base metals & articles) is "
            f"statutorily excluded from the 9903.82.03 <15.0% safe harbor under Proclamation 11021."
        )
    elif not verified_reference_scope:
        scope_status = "UNVERIFIED_SCOPE_WEIGHT_MODEL_ONLY"
        exempt_9903_82_03 = False
        suggested_ch99_ref = "UNVERIFIED_SCOPE — VERIFY ANNEX IV INCLUSION BEFORE CLAIMING 9903.82.03/9903.82.01"
        anti_cheat_warnings.append(
            f"UNVERIFIED_ANNEX_IV_SCOPE: WCO HS6 '{hs6}' is not in the built-in Annex IV reference table; "
            f"weight ratio ({_q4(exact_ratio_pct)}%) is modeled for engineering reference only and does NOT "
            f"establish Chapter 99 exemption eligibility without verifying Annex IV inclusion with a licensed customs broker."
        )
        if applicable_metal_g == ZERO and total_annex_iv_metal_g > ZERO:
            anti_cheat_warnings.append(
                f"OTHER_ANNEX_IV_METAL_PRESENT: Device contains {_q2(total_annex_iv_metal_g)} g of "
                f"steel/aluminum/copper outside the selected applicable_metals subset ({', '.join(app_metals)}); "
                f"9903.82.01 (zero covered metal) is not recommended while other covered Annex IV metals are present. "
                f"Confirm Proclamation 11021/11032 Annex IV scope with a licensed customs broker."
            )
        if exact_ratio_pct >= THRESHOLD_PCT:
            status = "FAIL_EXCEEDS_15PCT_THRESHOLD"
            decision_reason = (
                f"Device-only modeled metal ratio {_q4(exact_ratio_pct)}% is >= 15.00% AND WCO HS6 '{hs6}' "
                f"is outside the built-in Annex IV reference table; cannot claim 9903.82.03 safe harbor."
            )
        else:
            status = "INDETERMINATE_UNVERIFIED_ANNEX_IV_SCOPE"
            decision_reason = (
                f"Device-only modeled metal ratio {_q4(exact_ratio_pct)}% is < 15.00%, but WCO HS6 '{hs6}' "
                f"is not in the built-in Annex IV reference scope table. Verify Proclamation 11021 Annex IV "
                f"inclusion with a licensed customs broker before claiming 9903.82.03 or 9903.82.01."
            )
    elif is_narrower_metal_override:
        scope_status = "UNVERIFIED_CUSTOM_METAL_OVERRIDE"
        exempt_9903_82_03 = False
        omitted_metals = sorted(set(ref_metals or ()).difference(set(app_metals)))
        anti_cheat_warnings.append(
            f"CUSTOM_APPLICABLE_METALS_NARROWER_THAN_REFERENCE_MODEL: Custom applicable_metals ({', '.join(app_metals)}) "
            f"omits reference Annex IV metal(s) ({', '.join(omitted_metals)}) for WCO HS6 '{hs6}'; "
            f"this scenario override does NOT qualify as a verified reference-model 9903.82.03/9903.82.01 pass. "
            f"Confirm covered metal scope with a licensed customs broker."
        )
        if applicable_metal_g == ZERO and total_annex_iv_metal_g > ZERO:
            anti_cheat_warnings.append(
                f"OTHER_ANNEX_IV_METAL_PRESENT: Device contains {_q2(total_annex_iv_metal_g)} g of "
                f"steel/aluminum/copper outside the selected applicable_metals subset ({', '.join(app_metals)}); "
                f"9903.82.01 (zero covered metal) is not recommended while other covered Annex IV metals are present. "
                f"Confirm Proclamation 11021/11032 Annex IV scope with a licensed customs broker."
            )
        if exact_ratio_pct >= THRESHOLD_PCT:
            status = "FAIL_EXCEEDS_15PCT_THRESHOLD"
            suggested_ch99_ref = "SECTION_232_FULL_VALUE_EXPOSURE"
            decision_reason = (
                f"Device-only modeled metal ratio {_q4(exact_ratio_pct)}% is >= 15.00% even under narrower "
                f"custom applicable_metals override ({', '.join(app_metals)}); ineligible for 9903.82.03 safe harbor."
            )
        else:
            status = "INDETERMINATE_UNVERIFIED_METAL_SCOPE_OVERRIDE"
            suggested_ch99_ref = (
                "UNVERIFIED_CUSTOM_METAL_OVERRIDE — VERIFY ANNEX IV METAL SCOPE BEFORE CLAIMING 9903.82.03/9903.82.01"
            )
            decision_reason = (
                f"Modeled ratio {_q4(exact_ratio_pct)}% is < 15.00% only under a custom applicable_metals override "
                f"({', '.join(app_metals)}) that omits reference metal(s) ({', '.join(omitted_metals)}) for WCO HS6 '{hs6}'. "
                f"Verify Annex IV covered metal scope with a licensed customs broker before claiming 9903.82.03 or 9903.82.01."
            )
    elif applicable_metal_g == ZERO and total_annex_iv_metal_g == ZERO:
        scope_status = "REFERENCE_ANNEX_IV_MODEL"
        status = "PASS_ZERO_APPLICABLE_METAL"
        exempt_9903_82_03 = True
        suggested_ch99_ref = "9903.82.01"
        decision_reason = (
            "0.00% steel, aluminum, and copper by device-only net weight; reference 9903.82.01 "
            "(0% covered metal) for broker verification."
        )
    elif exact_ratio_pct < THRESHOLD_PCT:
        scope_status = "REFERENCE_ANNEX_IV_MODEL"
        if has_aluminum and is_russian_aluminum:
            status = "INELIGIBLE_RUSSIAN_ALUMINUM_EXCLUSION"
            exempt_9903_82_03 = False
            suggested_ch99_ref = "INELIGIBLE_RUSSIAN_ALUMINUM_EXCLUSION"
            decision_reason = (
                f"Device-only applicable metal ratio {_q4(exact_ratio_pct)}% is < 15.00%, but device contains "
                f"{_q4(weights['aluminum'])} g of aluminum with Russian smelt/cast origin ('{al_origin}'); "
                f"ineligible for 9903.82.03 safe harbor under CBP Russian aluminum exclusion rules."
            )
        elif has_aluminum and not has_recognized_non_russian_origin and al_attested is not True:
            status = "INDETERMINATE_ALUMINUM_SMELT_CAST_REQUIRED"
            exempt_9903_82_03 = False
            suggested_ch99_ref = (
                "INDETERMINATE — ATTEST NON-RUSSIAN ALUMINUM SMELT & CAST COUNTRY BEFORE CLAIMING 9903.82.03"
            )
            if al_origin_status == "unrecognized":
                decision_reason = (
                    f"Device-only applicable metal ratio {_q4(exact_ratio_pct)}% is < 15.00%, but "
                    f"aluminum_smelt_cast_country '{al_origin}' is not a recognized non-Russian ISO country code "
                    f"or country name. Provide a valid non-Russian country code/name or explicit "
                    f"non_russian_aluminum_attested=True before claiming 9903.82.03."
                )
                anti_cheat_warnings.append(
                    f"MISSING_ALUMINUM_SMELT_CAST_ORIGIN: Unrecognized aluminum_smelt_cast_country '{al_origin}' "
                    f"is not a valid non-Russian ISO country code or country name; CBP requires verified non-Russian "
                    f"aluminum smelt & cast origin before claiming 9903.82.03."
                )
            else:
                decision_reason = (
                    f"Device-only applicable metal ratio {_q4(exact_ratio_pct)}% is < 15.00%, but device contains "
                    f"{_q4(weights['aluminum'])} g of aluminum without an attested non-Russian smelt & cast country. "
                    f"Provide aluminum_smelt_cast_country or non_russian_aluminum_attested=True before claiming 9903.82.03."
                )
                anti_cheat_warnings.append(
                    "MISSING_ALUMINUM_SMELT_CAST_ORIGIN: Device contains >0 g aluminum without "
                    "aluminum_smelt_cast_country or non_russian_aluminum_attested=True; CBP requires non-Russian "
                    "aluminum smelt & cast origin verification before claiming 9903.82.03."
                )
        else:
            status = "PASS_9903_82_03_SAFE_HARBOR"
            exempt_9903_82_03 = True
            suggested_ch99_ref = "9903.82.03"
            decision_reason = (
                f"Device-only applicable metal ratio {_q4(exact_ratio_pct)}% is strictly < 15.00% "
                f"outside Chapters 72/73/74/76; qualifies for 9903.82.03 engineering safe harbor."
            )
        if applicable_metal_g == ZERO and total_annex_iv_metal_g > ZERO:
            anti_cheat_warnings.append(
                f"OTHER_ANNEX_IV_METAL_PRESENT: Device contains {_q2(total_annex_iv_metal_g)} g of "
                f"steel/aluminum/copper outside the selected applicable_metals subset ({', '.join(app_metals)}); "
                f"9903.82.01 (zero covered metal) is not recommended while other covered Annex IV metals are present. "
                f"Confirm Proclamation 11021/11032 Annex IV scope with a licensed customs broker."
            )
    else:
        scope_status = "REFERENCE_ANNEX_IV_MODEL"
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
    elif has_aluminum and is_russian_aluminum:
        simulator = {
            "applicable": False,
            "pure_removal_feasible": False,
            "polymer_sub_feasible": False,
            "reason": (
                f"Russian-origin aluminum (smelt/cast '{al_origin}') is excluded from 9903.82.03; "
                f"weight reduction alone cannot qualify while Russian aluminum remains in the BOM."
            ),
            "target_ratio_pct": _q2(target_pct),
            "pure_metal_removal_g": 0.0,
            "polymer_sub_metal_to_replace_g": 0.0,
            "polymer_sub_added_polymer_g": 0.0,
            "polymer_sub_net_weight_delta_g": 0.0,
            "savings_per_unit_usd": 0.0,
            "savings_per_1000_units_usd": 0.0,
        }
    elif (
        exempt_9903_82_03
        or status in ("INDETERMINATE_ALUMINUM_SMELT_CAST_REQUIRED", "INDETERMINATE_UNVERIFIED_METAL_SCOPE_OVERRIDE")
        or (not verified_reference_scope and weight_threshold_met_under_15pct)
    ):
        headroom_pct = THRESHOLD_PCT - exact_ratio_pct
        # Max extra metal grams before hitting 15%: (M + x)/(W + x) = 0.15 => x = (0.15W - M)/0.85
        r_lim = THRESHOLD_PCT / HUNDRED
        headroom_metal_g = ((r_lim * device_net_weight_g) - applicable_metal_g) / (Decimal("1") - r_lim)
        if status == "INDETERMINATE_ALUMINUM_SMELT_CAST_REQUIRED":
            sim_reason = (
                "Weight ratio is below 15.00%, but non-Russian aluminum smelt & cast country must be attested "
                "before claiming 9903.82.03."
            )
        elif status == "INDETERMINATE_UNVERIFIED_METAL_SCOPE_OVERRIDE":
            sim_reason = (
                "Modeled ratio is below 15.00% only under a narrower custom applicable_metals override; "
                "verify Annex IV metal scope with a licensed customs broker before claiming 9903.82.03."
            )
        elif verified_reference_scope:
            sim_reason = "Already strictly below 15.00% threshold; no weight reduction needed."
        else:
            sim_reason = (
                "Weight ratio is below 15.00%, but HS6 Annex IV scope is unverified — confirm tariff-note "
                "inclusion with a licensed customs broker."
            )
        simulator = {
            "applicable": False,
            "pure_removal_feasible": False,
            "polymer_sub_feasible": False,
            "reason": sim_reason,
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
        "aluminum_smelt_cast_country": al_origin or None,
        "non_russian_aluminum_attested": bool(al_attested) if al_attested is not None else None,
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
        "weight_threshold_met_under_15pct": weight_threshold_met_under_15pct,
        "verified_reference_scope": verified_reference_scope,
        "scope_status": scope_status,
        "exempt_9903_82_03": exempt_9903_82_03,
        "status": status,
        "suggested_ch99_reference": suggested_ch99_ref,
        "recommended_ch99_reference": suggested_ch99_ref,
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
        wco_hs6=str(payload.get("wco_hs6") or payload.get("hs6") or ""),
        components=payload.get("components"),
        steel_g=payload.get("steel_g"),
        aluminum_g=payload.get("aluminum_g"),
        copper_g=payload.get("copper_g"),
        other_metal_g=payload.get("other_metal_g"),
        non_metal_g=payload.get("non_metal_g"),
        packaging_g=payload.get("packaging_g"),
        accessory_g=payload.get("accessory_g"),
        applicable_metals=payload.get("applicable_metals"),
        aluminum_smelt_cast_country=(
            payload.get("aluminum_smelt_cast_country")
            or payload.get("al_smelt_cast_country")
            or payload.get("smelt_cast_country")
        ),
        non_russian_aluminum_attested=payload.get("non_russian_aluminum_attested"),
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


def _parse_strict_s232_csv(normalized_csv: str) -> Tuple[List[str], List[Tuple[int, List[str]]]]:
    """Parse RFC-4180 CSV with strict quoting validation and exact row-width enforcement."""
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
        raise ValueError("CSV header row is missing.")

    header = raw_rows[0]
    expected_width = len(header)
    data_rows: List[Tuple[int, List[str]]] = []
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
    normalized_csv = csv_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized_csv:
        raise ValueError("CSV input is empty.")

    input_sha256 = compute_sha256(normalized_csv)
    raw_header, data_rows = _parse_strict_s232_csv(normalized_csv)
    _validate_s232_csv_headers(raw_header)
    canonical_header = [
        S232_CSV_HEADER_ALIASES.get(h.strip().lower(), h.strip().lower()) if h and h.strip() else ""
        for h in raw_header
    ]

    headers = {h for h in canonical_header if h}
    has_summary_weight_cols = bool(headers.intersection(S232_SUMMARY_WEIGHT_COLS))
    has_component_cols = bool(headers.intersection(S232_COMPONENT_ONLY_COLS))
    if has_summary_weight_cols and has_component_cols:
        raise ValueError(
            "Mixed summary and component BOM columns are not allowed (fail-closed): "
            "provide either summary weight columns (steel_g/aluminum_g/copper_g/non_metal_g) "
            "OR component-level columns (material_type + weight_g), never both."
        )
    if has_component_cols and not ("material_type" in headers and "weight_g" in headers):
        raise ValueError(
            "Incomplete component-level BOM CSV (fail-closed): component-level BOMs must include "
            "both 'material_type' and 'weight_g' columns."
        )
    is_component_level = "material_type" in headers and "weight_g" in headers

    results: List[Dict[str, Any]] = []

    if is_component_level:
        grouped: Dict[str, Dict[str, Any]] = {}
        order_keys: List[str] = []
        for row_num, raw_cells in data_rows:
            row = {
                canonical_header[i]: raw_cells[i].strip()
                for i in range(len(canonical_header))
                if canonical_header[i]
            }
            sku = row.get("sku")
            if not sku:
                raise ValueError(f"Row {row_num} has populated data but missing 'sku' (fail-closed).")
            if sku not in grouped:
                order_keys.append(sku)
                grouped[sku] = {
                    "sku": sku,
                    "product_name": row.get("product_name", ""),
                    "wco_hs6": row.get("wco_hs6") or row.get("hs6") or "",
                    "customs_value_usd": row.get("customs_value_usd") or "",
                    "section232_rate_pct": row.get("section232_rate_pct") or "",
                    "applicable_metals": row.get("applicable_metals") or None,
                    "aluminum_smelt_cast_country": row.get("aluminum_smelt_cast_country") or "",
                    "non_russian_aluminum_attested": row.get("non_russian_aluminum_attested") or "",
                    "components": [],
                }
            else:
                g = grouped[sku]
                if not g["product_name"] and row.get("product_name"):
                    g["product_name"] = row["product_name"]
                row_al_origin = _normalize_smelt_cast_country(row.get("aluminum_smelt_cast_country") or "")
                if row_al_origin:
                    existing_al_origin = _normalize_smelt_cast_country(g["aluminum_smelt_cast_country"])
                    if not existing_al_origin:
                        g["aluminum_smelt_cast_country"] = row_al_origin
                    elif row_al_origin != existing_al_origin:
                        raise ValueError(
                            f"Conflicting aluminum_smelt_cast_country across component rows for SKU '{sku}': "
                            f"{existing_al_origin!r} vs {row_al_origin!r} (fail-closed)."
                        )
                row_al_att = _parse_optional_bool(
                    row.get("non_russian_aluminum_attested"),
                    field_name="non_russian_aluminum_attested",
                )
                if row_al_att is not None:
                    existing_al_att = _parse_optional_bool(
                        g["non_russian_aluminum_attested"],
                        field_name="non_russian_aluminum_attested",
                    )
                    if existing_al_att is None:
                        g["non_russian_aluminum_attested"] = row_al_att
                    elif row_al_att != existing_al_att:
                        raise ValueError(
                            f"Conflicting non_russian_aluminum_attested across component rows for SKU '{sku}': "
                            f"{existing_al_att!r} vs {row_al_att!r} (fail-closed)."
                        )
                row_hs6_raw = _validate_s232_hs_format(row.get("wco_hs6") or row.get("hs6") or "")
                if row_hs6_raw:
                    if not g["wco_hs6"]:
                        g["wco_hs6"] = row_hs6_raw
                    else:
                        existing_hs6, _, _ = normalize_wco_hs6(_validate_s232_hs_format(str(g["wco_hs6"])))
                        incoming_hs6, _, _ = normalize_wco_hs6(row_hs6_raw)
                        if incoming_hs6 != existing_hs6:
                            raise ValueError(
                                f"Conflicting wco_hs6 values across component rows for SKU '{sku}': "
                                f"'{g['wco_hs6']}' (normalized '{existing_hs6}') vs "
                                f"'{row_hs6_raw}' (normalized '{incoming_hs6}') (fail-closed)."
                            )
                row_cv = row.get("customs_value_usd") or ""
                if row_cv:
                    if not g["customs_value_usd"]:
                        g["customs_value_usd"] = row_cv
                    elif _dec(row_cv, field_name="customs_value_usd") != _dec(
                        g["customs_value_usd"], field_name="customs_value_usd"
                    ):
                        raise ValueError(
                            f"Conflicting customs_value_usd across component rows for SKU '{sku}': "
                            f"{g['customs_value_usd']!r} vs {row_cv!r} (fail-closed)."
                        )
                row_rate = row.get("section232_rate_pct") or ""
                if row_rate:
                    if not g["section232_rate_pct"]:
                        g["section232_rate_pct"] = row_rate
                    elif _dec(row_rate, field_name="section232_rate_pct") != _dec(
                        g["section232_rate_pct"], field_name="section232_rate_pct"
                    ):
                        raise ValueError(
                            f"Conflicting section232_rate_pct across component rows for SKU '{sku}': "
                            f"{g['section232_rate_pct']!r} vs {row_rate!r} (fail-closed)."
                        )
                row_app = row.get("applicable_metals") or ""
                if row_app:
                    if not g["applicable_metals"]:
                        g["applicable_metals"] = row_app
                    else:
                        ref_hs = normalize_wco_hs6(str(g["wco_hs6"] or ""))[0]
                        existing_m, _ = _parse_applicable_metals(g["applicable_metals"], ref_hs)
                        incoming_m, _ = _parse_applicable_metals(row_app, ref_hs)
                        if set(incoming_m) != set(existing_m):
                            raise ValueError(
                                f"Conflicting applicable_metals across component rows for SKU '{sku}': "
                                f"{g['applicable_metals']!r} vs {row_app!r} (fail-closed)."
                            )
            grouped[sku]["components"].append(
                {
                    "name": row.get("part_name") or row.get("component_name") or "part",
                    "material_type": row.get("material_type") or "",
                    "weight_g": row.get("weight_g") or 0,
                    "quantity": row.get("quantity") or 1,
                    "component_role": row.get("component_role") or row.get("role") or "",
                }
            )
        for sku in order_keys:
            g = grouped[sku]
            results.append(
                calculate_section232_sku(
                    sku=g["sku"],
                    product_name=g["product_name"],
                    wco_hs6=g["wco_hs6"] or "",
                    components=g["components"],
                    applicable_metals=g["applicable_metals"],
                    aluminum_smelt_cast_country=g["aluminum_smelt_cast_country"] or None,
                    non_russian_aluminum_attested=(
                        g["non_russian_aluminum_attested"]
                        if g["non_russian_aluminum_attested"] != ""
                        else None
                    ),
                    customs_value_usd=g["customs_value_usd"] or 0,
                    section232_rate_pct=g["section232_rate_pct"] or default_section232_rate_pct,
                    target_ratio_pct=target_ratio_pct,
                    polymer_density_ratio=polymer_density_ratio,
                )
            )
    else:
        for row_num, raw_cells in data_rows:
            row = {
                canonical_header[i]: raw_cells[i].strip()
                for i in range(len(canonical_header))
                if canonical_header[i]
            }
            sku = row.get("sku")
            if not sku:
                raise ValueError(f"Row {row_num} has populated data but missing 'sku' (fail-closed).")
            results.append(
                calculate_section232_sku(
                    sku=sku,
                    product_name=row.get("product_name", ""),
                    wco_hs6=row.get("wco_hs6") or row.get("hs6") or "",
                    steel_g=row.get("steel_g", 0),
                    aluminum_g=row.get("aluminum_g", 0),
                    copper_g=row.get("copper_g", 0),
                    other_metal_g=row.get("other_metal_g", 0),
                    non_metal_g=row.get("non_metal_g", 0),
                    packaging_g=row.get("packaging_g", 0),
                    accessory_g=row.get("accessory_g", 0),
                    applicable_metals=row.get("applicable_metals") or None,
                    aluminum_smelt_cast_country=row.get("aluminum_smelt_cast_country") or None,
                    non_russian_aluminum_attested=row.get("non_russian_aluminum_attested") or None,
                    customs_value_usd=row.get("customs_value_usd") or 0,
                    section232_rate_pct=row.get("section232_rate_pct") or default_section232_rate_pct,
                    target_ratio_pct=target_ratio_pct,
                    polymer_density_ratio=polymer_density_ratio,
                )
            )

    if not results:
        raise ValueError("Batch CSV contains zero SKU rows (fail-closed).")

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
        "russian_aluminum_excluded_count": status_counts["INELIGIBLE_RUSSIAN_ALUMINUM_EXCLUSION"],
        "indeterminate_aluminum_origin_count": status_counts["INDETERMINATE_ALUMINUM_SMELT_CAST_REQUIRED"],
        "custom_metal_override_count": status_counts["INDETERMINATE_UNVERIFIED_METAL_SCOPE_OVERRIDE"],
        "unverified_scope_count": (
            status_counts["INDETERMINATE_UNVERIFIED_ANNEX_IV_SCOPE"]
            + status_counts["INDETERMINATE_UNVERIFIED_METAL_SCOPE_OVERRIDE"]
        ),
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
