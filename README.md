# DutyBOM.dev — Live Trade Engineering Workbench, MIT CLI & Apify/MCP Actors

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-narkco-kang-dutybom-cli-2deee3a5/badge.svg)](https://www.tensorblock.co/mcp/servers/github-narkco-kang-dutybom-cli-2deee3a5)

- **Live Web Workbench (Free Sandbox, Batch CSV & Creem.io Checkout via Clickwrap)**: [https://dutybom.yuemishuma.com](https://dutybom.yuemishuma.com) (fallback: [https://dutybom-web.onrender.com](https://dutybom-web.onrender.com))
- **Paid Batch Audit Packs (`$49` / `$149` via Creem.io MoR)**: Open the hosted workbench → **Pricing** tab and explicitly confirm the non-brokerage / non-legal checkout consent before redirecting to Creem.io.
- **Apify MCP Endpoints (`readOnlyHint: false` — cloud runs incur Apify Pay-Per-Event charges & write run output to your Apify Dataset; zero mutation of external user systems)**:
  - `https://mcp.apify.com/?actors=dutybom/section232-bom-mcp`
  - `https://mcp.apify.com/?actors=dutybom/eu2026-uhf-auditor-mcp`

Deterministic, zero-dependency Python workbench for:

1. **US Section 232 (`9903.82.03`, Proclamation 11021, eff. `2026-04-06`) `<15.0%` Device-Only Metal-Weight Calculator & Tax-Savings Simulator**
   - Strictly excludes packaging & accessories from denominator (packaging-dilution anti-cheat guard).
   - Statutorily excludes Chapters `72`, `73`, `74`, and `76` base-metal articles from the `<15.0%` safe harbor, and enforces CBP Russian aluminum smelt/cast origin checks (`aluminum_smelt_cast_country` / `non_russian_aluminum_attested` required whenever `aluminum_g > 0`; Russian origin is ineligible for `9903.82.03`).
   - Tracks `steel`, `aluminum`, and `copper` Annex IV weights separately and outputs **CBP CSMS #68253075 / #68855869** kg worksheet rows.
   - Simulates exact pure metal removal and engineering polymer substitution deltas to hit `14.5%` and quantifies USD tariff savings per unit & per `1,000` units.
   - Processes `50–1,000+` SKU CSV batches in `< 1 s` with deterministic **SHA-256** input/output fingerprints.
2. **EU 2026 Parcel Consolidation & PID/IOSS Scenario Auditor (Council Reg (EU) 2026/382 `€3/item` + Commission Delegated Reg (EU) 2026/2152 `€2/item` UHF)**
   - **Regulatory schedule (with scope assumptions)**: Models the `2026-07-01` **Council Regulation (EU) 2026/382** `€3/item` transitional flat duty on eligible `<= €150` consignments and the `2026-11-01` **Commission Delegated Regulation (EU) 2026/2152** (Article 1) uniform **`€2.00/item`** Union Handling Fee (UHF).
   - **H7 vs H1 & TARIC anti-false-merge discipline (per European Commission Guidance)**: Omitted/blank `declaration_type` defaults to `H1` across **all** consignments (`<= €150` and `> €150`), requiring matching 10-digit TARIC codes to merge (6-digit-only H1 lines are never merged -> `€0` savings). Distinct input TARIC/CN8 subheadings sharing a 6-digit WCO HS prefix are **never** merged into false savings (output still reports strictly 6-digit WCO HS references). Supply explicit `declaration_type="H7"` (`<= €150` consignments only; `H7` above `€150` fails closed) to enable simplified HS6-only grouping.
   - Quantifies modeled line-consolidation fee deltas across identical mergeable `(consignment, classification, origin_country)` rows: **Modeled Full Line-Consolidation Savings (`€3 + €2 = €5/line`)** and **Modeled UHF-Only Savings (`€2.00/line`)**, plus monthly `€` scenario projection.
   - Preserves explicit `consignment_id` / `parcel_id` / `shipment_id` parcel boundaries across orders, and flags missing PIDs, missing/malformed IOSS numbers, and consignments exceeding `€150`.
   - **Hosted Upload & Apify Dataset Privacy Note**: The hosted EU web workbench transmits `order_id`, `consignment_id`, `sku`, and `pid` verbatim (while stripping extra columns like `title`/`product_name` and pseudonymizing `ioss_number` locally). When using the Apify cloud Actor, Apify Cloud Run Input receives whatever `items`/`csv_text` you submit, while Apify Run Dataset Output stores only derived audit fields (`order_id`, `consignment_id`, `sku`, `wco_hs6_reference`, status flags — not raw `ioss_number` or raw `pid` values). Do **not** put customer emails or personal names inside `order_id`, `consignment_id`, `sku`, or `pid` (use offline `python3 cli/dutybom_cli.py eu-uhf` for sensitive exports).
3. **Official Public-Domain & CC BY 4.0 Data Tools (Zero Web Scraping)**
   - Keyless `federalregister.gov/api/v1` watcher query builder & response parser (date-chunked below the 2,000-row cap).
   - USITC `/reststop/exportList` parser strictly aggregated to **6-digit WCO HS reference headings**.
   - **CC BY 4.0** Google BigQuery `patents-public-data.patents.publications` parameterized SQL builder for `USRE` reissue family tracking and backward/forward citation trees.
4. **2 Production-Structured Apify Store Pay-Per-Event (PPE) + MCP Actors** (`actors/section232-bom-mcp/` & `actors/eu2026-uhf-auditor-mcp/`) with disclosed cloud side effects (`readOnlyHint: false` due to Apify PPE billing & Dataset writes; zero external user-system mutation), MCP `server.json`, `Dockerfile`, and local zero-dependency CLI test mode.

---

## Mandatory Legal & Compliance Boundary

> **DutyBOM.dev Informational Engineering & Research Tool Only**: All outputs use **6-digit WCO HS reference codes only**. DutyBOM.dev does **NOT** generate official 8-digit or 10-digit US CBP entry-filing HTSUS classifications, does **NOT** conduct customs business under `19 U.S.C. § 1641` / `19 CFR §§ 111.1, 111.4` (see CBP `HQ H350722`), and does **NOT** provide legal advice or patent Freedom-to-Operate (FTO) opinions under `37 CFR § 11.14`. Hosted API POST endpoints require explicit literal boolean `"clickwrap_accepted": true` before calculation. Paid high-volume batch packs are processed via Creem.io Merchant-of-Record; the hosted Workbench UI enforces mandatory local clickwrap and per-session checkout consent checkboxes as a navigation gate before opening Creem.io checkout (not server-side checkout enforcement at Creem.io).

---

## Exact Local Run Commands (Zero `pip install` Required)

All commands run directly with Python 3.10+ stdlib from the repository root (`dutybom-cli`):

### 1. Run the Full End-to-End Automated Test Suite
```bash
python3 -m unittest discover -s tests -v
```

### 2. Launch the Interactive Local Web App (`DutyBOM.dev`)
```bash
python3 web/app.py --host 127.0.0.1 --port 8787
# Open http://127.0.0.1:8787 in your browser
```

### 3. Run the MIT Open-Source CLI (`cli/dutybom_cli.py`)
```bash
# Single SKU Section 232 <15% check + Weight-Reduction Simulator
python3 cli/dutybom_cli.py section232 \
  --sku SPKR-01 --wco-hs6 851822 \
  --steel-g 45 --aluminum-g 110 --copper-g 25 --non-metal-g 720 --packaging-g 400 \
  --customs-value-usd 48 --rate-pct 25

# Batch BOM CSV audit with SHA-256 fingerprint + CSMS CSV export
python3 cli/dutybom_cli.py batch-csv \
  --csv samples/sample_bom_batch.csv \
  --out-csv /tmp/dutybom_s232_audit.csv

# EU 2026 €3 + €2 UHF consolidation optimizer
python3 cli/dutybom_cli.py eu-uhf \
  --csv samples/sample_eu_orders.csv --period-days 7

# CC BY 4.0 BigQuery USRE reissue family SQL generator (zero scraping)
python3 cli/dutybom_cli.py bigquery-sql --publication US-10456789-B2 --mode usre-family --sql-only
```

### 4. Execute Both Apify/MCP Actors Locally (or Build Docker Context)
```bash
python3 actors/section232-bom-mcp/main.py \
  --input actors/section232-bom-mcp/sample_input.json

python3 actors/eu2026-uhf-auditor-mcp/main.py \
  --input actors/eu2026-uhf-auditor-mcp/sample_input.json

# Both .actor/actor.json files set "dockerContextDir": "../../.." (repo root)
# so Apify Cloud / docker build can COPY dutybom_core cleanly:
# docker build -f actors/section232-bom-mcp/Dockerfile .
# docker build -f actors/eu2026-uhf-auditor-mcp/Dockerfile .
```

> **Apify Store PPE & MCP Note**: Pay-Per-Event billing events (`sku-audit`, `batch-csv-audit`, `order-audit`, `batch-eu-csv-audit`) are configured in Apify Console and charged via `PPEChargeAdapter` (with `event_charge_limit_reached` handling). Because each cloud run triggers a new PPE charge and writes output records to a new Apify run Dataset without deduplication, MCP metadata sets `readOnlyHint: false` and `idempotentHint: false` (`destructiveHint: false`, see `server.json`). For confidential BOMs or zero-cloud-transmission runs, use the offline MIT CLI (`cli/dutybom_cli.py`).
