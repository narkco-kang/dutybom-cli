# DutyBOM.dev — US Section 232 (`9903.82.03`) `<15%` BOM & Tax-Savings MCP Calculator

A deterministic, zero-hallucination **engineering & pre-brokerage worksheet calculator** built for hardware importers, Amazon FBA / Shopify / Kickstarter supply-chain teams, and AI procurement agents (via **MCP** at `https://mcp.apify.com/?actors=dutybom/section232-bom-mcp`).

> **Mandatory Informational & Compliance Boundary**:  
> Outputs **6-digit WCO HS reference codes only**. This Actor is a deterministic engineering and pre-brokerage math calculator—it does **NOT** generate official 8-digit or 10-digit US CBP entry-filing HTSUS classifications, does **NOT** conduct licensed customs business under `19 U.S.C. § 1641` / `19 CFR §§ 111.1, 111.4` (see `CBP HQ H350722`), and does **NOT** provide legal advice or patent Freedom-to-Operate (FTO) opinions under `37 CFR § 11.14`. All figures must be verified by your Importer of Record (`19 U.S.C. § 1484`) or a licensed customs broker before filing.

---

## Why Use This Instead of Generic LLMs?

Generic LLMs routinely fail three Proclamation 11021 / CBP rules—plus a built-in Apify Dataset size guard:
1. **Packaging Dilution Trap**: Including retail boxes, foam inserts, manuals, or external accessories in the denominator creates a false `<15.0%` pass. This Actor strictly enforces **device-only** denominator math.
2. **Base-Metal & Russian Aluminum Exclusion Checks**: Chapters `72`, `73`, `74`, and `76` base-metal articles are statutorily excluded from the `9903.82.03` `<15.0%` safe harbor regardless of weight ratio. Whenever `aluminum_g > 0`, `aluminum_smelt_cast_country` (or `non_russian_aluminum_attested`) is required to evaluate CBP Russian aluminum exclusions—Russian smelt/cast origin (`RU` / `Russia`) is ineligible for `9903.82.03`.
3. **Decimal Cliff & CSMS Kg Split**: `14.99%` passes while `15.00%` fails (`< 15.0%` strict inequality). Built with Python `Decimal` arithmetic to eliminate binary float drift and output **CBP CSMS #68253075 / #68855869** steel/aluminum/copper `kg` worksheet rows.
4. **Pre-Billing `<= 8 MiB` Dataset Ceiling Guard**: Large `batch_csv` inputs (recommended up to `~1,000` SKUs per run) are size-checked before PPE charging—any batch whose serialized single-object Dataset report exceeds **`8 MiB`** fails closed with **zero PPE charges incurred** so you can split it cleanly.

---

## Pay-Per-Event (PPE) Pricing

| Event Name | Trigger | Price (USD) | Best For |
| :--- | :--- | :---: | :--- |
| `sku-audit` | `mode: "single"` (1 SKU BOM + weight-reduction simulator) | **$0.05 / run** | AI agents (Claude, Cursor, n8n), single-SKU engineering checks |
| `batch-csv-audit` | `mode: "batch_csv"` (multi-SKU BOM CSV + SHA-256 + CSMS export) | **$0.25 / run** | Catalog triage, supplier quote verification, pre-tooling BOM audits |

---

## MCP & AI Agent Integration (`readOnlyHint: false`, `idempotentHint: false`)

Connect directly from **Claude Desktop, Cursor, n8n, Make, or custom MCP clients** via Apify's official MCP endpoint:

- **MCP Streamable HTTP URL**: `https://mcp.apify.com/?actors=dutybom/section232-bom-mcp`
- **MCP Tool Annotations**: `readOnlyHint: false`, `idempotentHint: false`, `destructiveHint: false`, `openWorldHint: false`
- **Why `readOnlyHint: false` / `idempotentHint: false`?**: Although the underlying BOM math is deterministic, each cloud Apify run incurs a new **Pay-Per-Event charge** and writes output to a **new Apify run Dataset** (non-idempotent billing/storage), with **zero mutation of external user systems**.

---

## Cloud Data-Handling, `<= 8 MiB` Limit & Offline MIT CLI Option

- **Cloud Run Input vs. Apify Dataset Output**: Apify Cloud receives your full **Run Input** (including raw `csv_text`, `product_name`, and `components` names) on Apify cloud infrastructure, and `product_name` plus excluded non-device component names (`excluded_non_device_items`) appear in your **Apify Run Dataset** output and exported `audit_csv`.
- **Single-Object Dataset Ceiling (`<= 8 MiB`)**: Each run stores its report as a single Dataset object bounded to **`<= 8 MiB`** (up to `~1,000` SKUs per `batch_csv` run). Oversized batches are rejected **before** PPE billing so you can split them into smaller chunks.
- **Zero-Network Offline Alternative for Confidential BOMs**: For proprietary or confidential BOMs, omit or use synthetic codes in Apify, or run the **zero-network offline MIT CLI** (`python3 cli/dutybom_cli.py section232` / `python3 cli/dutybom_cli.py batch-csv`) or local loopback web mode (`python3 web/app.py`) from [github.com/narkco-kang/dutybom-cli](https://github.com/narkco-kang/dutybom-cli).

---

## Input Example (`mode: "single"`)

```json
{
  "mode": "single",
  "sku": "SPKR-MINI-2026",
  "product_name": "Compact Wireless Reference Monitor",
  "wco_hs6": "851822",
  "aluminum_smelt_cast_country": "CN",
  "customs_value_usd": 48.0,
  "section232_rate_pct": 25.0,
  "target_ratio_pct": 14.5,
  "polymer_density_ratio": 0.45,
  "components": [
    { "name": "CNC Aluminum Front Baffle", "material_type": "aluminum", "weight_g": 110.0, "quantity": 1, "component_role": "device" },
    { "name": "Steel Magnet Yoke & Screws", "material_type": "steel", "weight_g": 45.0, "quantity": 1, "component_role": "device" },
    { "name": "Copper Voice Coil & PCB Traces", "material_type": "copper", "weight_g": 25.0, "quantity": 1, "component_role": "device" },
    { "name": "ABS-PC Acoustic Enclosure, Battery & PCBA", "material_type": "non_metal", "weight_g": 720.0, "quantity": 1, "component_role": "device" },
    { "name": "Retail Gift Box & EPE Foam Insert", "material_type": "non_metal", "weight_g": 400.0, "quantity": 1, "component_role": "packaging" }
  ],
  "include_fedreg_fixture": true
}
```

### Batch CSV Input (`mode: "batch_csv"`)
Pass raw CSV text in `csv_text` (keep serialized report `<= 8 MiB`) with columns:
`sku,product_name,wco_hs6,customs_value_usd,section232_rate_pct,steel_g,aluminum_g,copper_g,non_metal_g,packaging_g,accessory_g,applicable_metals,aluminum_smelt_cast_country`

---

## Output Example (Excerpt of Actual JSON Output)

```json
{
  "compliance": {
    "brand": "DutyBOM.dev",
    "scope": "6-digit WCO HS reference & engineering calculation only (non-entry-filing)",
    "clickwrap_required": true,
    "disclaimer_short": "DutyBOM.dev Informational Engineering & Research Tool Only — 6-digit WCO HS reference, Section 232 weight worksheets, EU 2026 UHF modeling, and public patent citation queries only. NOT licensed customs business (19 CFR § 111.1 / 19 U.S.C. § 1641), NOT entry-ready 8/10-digit US HTSUS classification, and NOT a legal FTO opinion (37 CFR § 11.14)."
  },
  "result": {
    "sku": "SPKR-MINI-2026",
    "product_name": "Compact Wireless Reference Monitor",
    "wco_hs6_reference": "851822",
    "wco_chapter": "85",
    "base_metal_chapter_excluded": false,
    "applicable_metals": ["steel", "aluminum", "copper"],
    "aluminum_smelt_cast_country": "CN",
    "weights_g": {
      "steel_g": 45.0,
      "aluminum_g": 110.0,
      "copper_g": 25.0,
      "total_annex_iv_metal_g": 180.0,
      "applicable_metal_g": 180.0,
      "other_metal_g": 0.0,
      "non_metal_g": 720.0,
      "device_net_weight_g": 900.0,
      "excluded_non_device_g": 400.0
    },
    "metal_weight_ratio_pct": 20.0,
    "threshold_pct": 15.0,
    "weight_threshold_met_under_15pct": false,
    "exempt_9903_82_03": false,
    "status": "FAIL_EXCEEDS_15PCT_THRESHOLD",
    "suggested_ch99_reference": "SECTION_232_FULL_VALUE_EXPOSURE",
    "duty_exposure": {
      "customs_value_usd": 48.0,
      "section232_rate_pct": 25.0,
      "estimated_232_duty_per_unit_usd": 12.0,
      "estimated_232_duty_per_1000_units_usd": 12000.0
    },
    "weight_reduction_simulator": {
      "applicable": true,
      "pure_removal_feasible": true,
      "polymer_sub_feasible": true,
      "target_ratio_pct": 14.5,
      "pure_metal_removal_g": 57.8947,
      "polymer_sub_metal_to_replace_g": 53.7897,
      "polymer_sub_added_polymer_g": 24.2054,
      "polymer_sub_net_weight_delta_g": -29.5844,
      "polymer_sub_projected_device_g": 870.4156,
      "savings_per_unit_usd": 12.0,
      "savings_per_1000_units_usd": 12000.0
    },
    "csms_worksheet_row": {
      "sku": "SPKR-MINI-2026",
      "wco_hs6_reference": "851822",
      "steel_kg": 0.045,
      "aluminum_kg": 0.11,
      "copper_kg": 0.025,
      "applicable_metal_kg": 0.18,
      "device_net_weight_kg": 0.9,
      "metal_weight_ratio_pct": 20.0,
      "excluded_non_device_kg": 0.4,
      "suggested_ch99_reference": "SECTION_232_FULL_VALUE_EXPOSURE"
    }
  },
  "actor_meta": {
    "actor_name": "section232-bom-mcp",
    "mcp_read_only_hint": false,
    "cloud_side_effects": ["apify_ppe_charge", "apify_dataset_write"],
    "ppe_charges": [{ "event_name": "sku-audit", "requested_count": 1, "charged_count": 1, "count": 1, "mode": "apify_cloud_ppe", "event_charge_limit_reached": false }],
    "ppe_charge_limit_reached": false
  }
}
```

---

## Need Hosted Batch CSV Workflows & Interactive BOM Simulators?

Running pre-tooling audits across a factory catalog or preparing CSMS metal-kg spreadsheets for your customs broker?  
Visit **[DutyBOM.dev Live Workbench](https://dutybom.yuemishuma.com)** (fallback: [https://dutybom-web.onrender.com](https://dutybom-web.onrender.com)) or install the MIT CLI at **[github.com/narkco-kang/dutybom-cli](https://github.com/narkco-kang/dutybom-cli)** for:
- Instant **50–1,000+ SKU CSV Batch Workbench** with deterministic **SHA-256** audit fingerprints
- Exportable **CSMS #68253075 / #68855869** kg worksheets & engineering polymer reduction scenarios
- **CC BY 4.0** Google BigQuery public patent citation & `USRE` reissue SQL builders (zero scraping)
