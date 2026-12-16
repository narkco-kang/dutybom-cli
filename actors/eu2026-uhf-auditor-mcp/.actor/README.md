# DutyBOM.dev — EU 2026 (`€3` Duty + `€2` UHF) Parcel Consolidation & PID Auditor MCP

A deterministic **cross-border e-commerce parcel optimizer & MCP server** built for EU DTC sellers, Shopify/WooCommerce ops teams, 3PL aggregators, and AI fulfillment agents (via **MCP** at `https://mcp.apify.com/?actors=dutybom/eu2026-uhf-auditor-mcp`).

> **Mandatory Informational & Compliance Boundary**:  
> Outputs **6-digit WCO HS reference codes only**. This Actor is an informational operational-math calculator—it does **NOT** generate official entry-filing customs declarations, does **NOT** conduct licensed customs business (`19 CFR §§ 111.1, 111.4` / `CBP HQ H350722`), and does **NOT** provide legal or tax advice (`37 CFR § 11.14`). Confirm all line-consolidation rules with your EU carrier or customs representative.

---

## The 2026 EU Margin Bleed & H1/H7 Discipline This Solves

Under **Council Regulation (EU) 2026/382**, the `€150` de minimis duty exemption ends on **2026-07-01** (replaced by a transitional **`€3.00`/item flat duty** on eligible `<= €150` consignments), followed on **2026-11-01** by **Commission Delegated Regulation (EU) 2026/2152 (Article 1)** establishing a uniform **`€2.00`/item Union Handling Fee (UHF)** and mandatory **Product Identifiers (PIDs)**.

- **Strict H7 vs. H1 & Pre-Normalization TARIC Separation (per European Commission Guidance)**:
  - Blank or omitted `declaration_type` defaults to **`H1`** across **all** consignments (`<= €150` and `> €150`), requiring matching **10-digit TARIC** codes to merge (6-digit-only H1 lines are never merged -> `€0` savings).
  - Distinct input TARIC/CN8 subheadings sharing a 6-digit WCO HS prefix are **never** merged into false savings (output still reports strictly 6-digit WCO HS references).
  - Supply explicit `declaration_type: "H7"` (`<= €150` consignments only; `H7` on consignments above `€150` **fails closed**) to model simplified HS6-only grouping.
- **Parcel Boundary & Fail-Closed Header Guards**:
  - Preserves explicit `consignment_id` (aliases: `parcel_id`, `shipment_id` — required on every item whenever supplied) to maintain `€150` consignment boundaries across orders.
  - Duplicate, alias-colliding, or unrecognized parcel/shipment boundary CSV headers are **rejected fail-closed** before billing.

When a customer buys 3 color/size variants of the same product (`declaration_type: "H7"`, identical `6-digit WCO HS` + `origin_country`, consignment `<= €150`) and your OMS pushes 3 separate customs lines instead of consolidating them:
- **Unconsolidated**: `3 lines × (€3 + €2) = €15.00` per parcel
- **Line-Consolidated**: `1 line × (€3 + €2) = €5.00` per parcel
- **Modeled Savings**: **`€10.00` per order** (full line consolidation) or **`€4.00` per order** (modeled UHF-only `€2.00/line` savings)

This Actor quantifies both savings scenarios, flags missing **PIDs (GTIN/EAN)**, detects missing or malformed **IOSS numbers** (`IM` + 10 digits), and alerts when consignment value exceeds **`€150`**.

---

## Pay-Per-Event (PPE) Pricing

| Event Name | Trigger | Price (USD) | Best For |
| :--- | :--- | :---: | :--- |
| `order-audit` | `mode: "orders_json"` (per audited order) | **$0.02 / order** | Real-time MCP order checks, n8n/Shopify fulfillment workflows |
| `batch-eu-csv-audit` | `mode: "batch_csv"` (full CSV batch + monthly EUR projection) | **$0.20 / run** | Weekly/monthly 3PL & DTC catalog margin audits |

*(Note: Console PPE events map directly to `order-audit` and `batch-eu-csv-audit`; visit [DutyBOM.dev Live Workbench](https://dutybom.yuemishuma.com) or run the offline MIT CLI for local high-volume CSV batches.)*

---

## MCP & AI Agent Integration (`readOnlyHint: false`, `idempotentHint: false`)

- **MCP Streamable HTTP URL**: `https://mcp.apify.com/?actors=dutybom/eu2026-uhf-auditor-mcp`
- **MCP Tool Annotations**: `readOnlyHint: false`, `idempotentHint: false`, `destructiveHint: false`, `openWorldHint: false`
- **Why `readOnlyHint: false` / `idempotentHint: false`?**: Although the underlying consolidation math is deterministic, each cloud Apify run triggers a **Pay-Per-Event charge** and writes derived audit output to a **new Apify run Dataset** (non-idempotent billing/storage), with **zero mutation of external user systems**.

---

## Cloud Data-Handling, `<= 8 MiB` Limit & Offline MIT CLI Option

- **Run Input vs. Dataset Output (Privacy Disclosure)**: Unlike the hosted web UI (which strips extra columns and pseudonymizes `ioss_number` locally in the browser), **Apify Cloud Run Input** receives verbatim whatever `ioss_number`, `pid`, `items`, or `csv_text` you submit to Apify. Your **Apify Run Dataset Output** stores only the derived audit report (retaining `order_id`, `consignment_id`, and `sku` verbatim—even if a user copies a barcode/PID into `sku`—plus `wco_hs6_reference`, fee totals, `ioss_status`, and compliance flags; dedicated `ioss_number`, dedicated `pid`, and raw submitted `csv_text` are **NOT** copied to Dataset output, and raw IOSS patterns embedded in non-IOSS fields are **rejected fail-closed before billing and Dataset write**).
- **Safe Submission Rules**: Do **NOT** place personal emails, customer names, or sensitive barcodes inside `order_id`, `consignment_id`, or `sku`. Submit synthetic format-valid IOSS placeholders (e.g., `IM0000000001`), or use the **offline MIT CLI** (`python3 cli/dutybom_cli.py eu-uhf`) from [github.com/narkco-kang/dutybom-cli](https://github.com/narkco-kang/dutybom-cli) for confidential or raw-IOSS audits.
- **Single-Object Dataset Ceiling (`<= 8 MiB`)**: Serialized single-object Dataset output is bounded to **`<= 8 MiB`**. Oversized batches are rejected **before** PPE billing (0 charges incurred) so you can split large runs cleanly.

---

## Input Example (`mode: "orders_json"`)

```json
{
  "mode": "orders_json",
  "period_days": 7,
  "items": [
    {
      "order_id": "EU-1001",
      "declaration_type": "H7",
      "sku": "TEE-BLK-M",
      "title": "Organic Cotton T-Shirt Black M",
      "wco_hs6": "610910",
      "origin_country": "CN",
      "quantity": 1,
      "unit_value_eur": 18.0,
      "pid": "0789123456001",
      "ioss_number": "IM0000000999"
    },
    {
      "order_id": "EU-1001",
      "declaration_type": "H7",
      "sku": "TEE-WHT-L",
      "title": "Organic Cotton T-Shirt White L",
      "wco_hs6": "610910",
      "origin_country": "CN",
      "quantity": 1,
      "unit_value_eur": 18.0,
      "pid": "0789123456002",
      "ioss_number": "IM0000000999"
    },
    {
      "order_id": "EU-1001",
      "declaration_type": "H7",
      "sku": "TEE-NVY-S",
      "title": "Organic Cotton T-Shirt Navy S",
      "wco_hs6": "610910",
      "origin_country": "CN",
      "quantity": 1,
      "unit_value_eur": 18.0,
      "pid": "",
      "ioss_number": "IM0000000999"
    }
  ]
}
```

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
  "summary": {
    "consignment_grouping_mode": "order_id_single_consignment_assumed",
    "uhf_rate_eur_per_item": 2.0,
    "total_orders": 1,
    "total_consignments": 1,
    "low_value_orders_le_150_eur": 1,
    "standard_customs_orders_gt_150_eur": 0,
    "raw_total_customs_lines": 3,
    "consolidated_total_customs_lines": 1,
    "eliminated_redundant_lines": 2,
    "raw_total_flat_duty_eur": 9.0,
    "optimized_total_flat_duty_eur": 3.0,
    "raw_total_fee_eur": 15.0,
    "optimized_total_fee_eur": 5.0,
    "batch_full_line_savings_eur": 10.0,
    "batch_conservative_uhf_only_savings_eur": 4.0,
    "period_days": 7,
    "projected_monthly_full_savings_eur": 42.86,
    "projected_monthly_conservative_uhf_savings_eur": 17.14,
    "missing_pid_line_items": 1,
    "orders_with_missing_or_invalid_ioss": 0,
    "uhf_fee_status": "DELEGATED_REG_EU_2026_2152_EFF_2026_11_01"
  },
  "orders": [
    {
      "order_id": "EU-1001",
      "consignment_id": null,
      "declaration_type": "H7",
      "declaration_basis": "H7_HS6_EXPLICIT",
      "regime": "EU_2026_LOW_VALUE_TRANSITIONAL_LE_150_EUR",
      "intrinsic_value_eur": 54.0,
      "raw_customs_lines": 3,
      "consolidated_customs_lines": 1,
      "eliminated_redundant_lines": 2,
      "raw_total_fee_eur": 15.0,
      "optimized_total_fee_eur": 5.0,
      "full_line_consolidation_savings_eur": 10.0,
      "conservative_uhf_only_savings_eur": 4.0,
      "ioss_status": "VALID",
      "missing_pid_count": 1,
      "missing_pid_skus": ["TEE-NVY-S"],
      "compliance_flags": ["MISSING_PID (1 SKU(s): TEE-NVY-S)"],
      "consolidation_plan": [
        {
          "wco_hs6_reference": "610910",
          "origin_country": "CN",
          "merged_sku_count": 3,
          "total_units": 3,
          "group_value_eur": 54.0,
          "skus": ["TEE-BLK-M", "TEE-WHT-L", "TEE-NVY-S"],
          "lines_saved": 2
        }
      ]
    }
  ],
  "actor_meta": {
    "actor_name": "eu2026-uhf-auditor-mcp",
    "mcp_read_only_hint": false,
    "cloud_side_effects": ["apify_ppe_charge", "apify_dataset_write"],
    "ioss_privacy_notice": "Unlike the hosted web UI (which pseudonymizes IOSS locally in the browser), this Apify cloud Actor receives whatever ioss_number or csv_text is submitted to Apify. Use synthetic format-valid placeholders (e.g., IM0000000001) or the offline MIT CLI (python3 cli/dutybom_cli.py eu-uhf) for confidential or raw-IOSS audits.",
    "ppe_charges": [{ "event_name": "order-audit", "requested_count": 1, "charged_count": 1, "count": 1, "mode": "apify_cloud_ppe", "event_charge_limit_reached": false }],
    "ppe_charge_limit_reached": false
  }
}
```

---

## Running `1,000+` EU Orders/Month?

Audit Shopify/3PL order exports with client-side IOSS pseudonymization, **SHA-256** audit trails, exportable SKU remediation CSVs, and combined **US Section 232 (`9903.82.03`)** + **CC BY 4.0 BigQuery patent citation SQL** tools at **[DutyBOM.dev Live Workbench](https://dutybom.yuemishuma.com)** (fallback: [https://dutybom-web.onrender.com](https://dutybom-web.onrender.com)) or locally via **[github.com/narkco-kang/dutybom-cli](https://github.com/narkco-kang/dutybom-cli)**.
