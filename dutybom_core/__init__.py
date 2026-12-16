"""DutyBOM.dev — Shared Deterministic Core Library.

Pre-brokerage engineering calculator & public regulatory data toolkit:
- US Section 232 (Proclamation 11021, eff. 2026-04-06) 9903.82.03 <15.0%
  device-only metal-weight ratio calculator & weight-reduction simulator.
- EU 2026 (2026-07-01 EUR 3/item + 2026-11-01 EUR 2/line UHF) parcel
  consolidation & PID/IOSS compliance auditor.
- Keyless Federal Register API v1 watcher, USITC exportList 6-digit WCO HS
  reference parser, and CC BY 4.0 BigQuery patents-public-data SQL builder.
"""

from .compliance import (
    BRAND_NAME,
    CLICKWRAP_ACK_TEXT,
    MANDATORY_DISCLAIMER_FULL,
    MANDATORY_DISCLAIMER_SHORT,
    VERSION,
    build_compliance_envelope,
    compute_sha256,
    has_minimum_hs_digits,
    normalize_wco_hs6,
    sanitize_csv_cell,
)

__all__ = [
    "BRAND_NAME",
    "VERSION",
    "CLICKWRAP_ACK_TEXT",
    "MANDATORY_DISCLAIMER_SHORT",
    "MANDATORY_DISCLAIMER_FULL",
    "normalize_wco_hs6",
    "has_minimum_hs_digits",
    "sanitize_csv_cell",
    "compute_sha256",
    "build_compliance_envelope",
]
