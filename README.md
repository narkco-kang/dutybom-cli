# DutyBOM.dev — Local ¥0 MVP & Computational Apify/MCP Actors

Deterministic, zero-dependency Python workbench for:

1. **US Section 232 (`9903.82.03`, Proclamation 11021, eff. `2026-04-06`) `<15.0%` Device-Only Metal-Weight Calculator & Tax-Savings Simulator**
   - Strictly excludes packaging & accessories from denominator (packaging-dilution anti-cheat guard).
   - Statutorily excludes Chapters `72`, `73`, `74`, and `76` base-metal articles from the `<15.0%` safe harbor.
   - Tracks `steel`, `aluminum`, and `copper` Annex IV weights separately and outputs **CBP CSMS #68253075 / #68855869** kg worksheet rows.
   - Simulates exact pure metal removal and engineering polymer substitution deltas to hit `14.5%` and quantifies USD tariff savings per unit & per `1,000` units.
   - Processes `50–1,000+` SKU CSV batches in `< 1 s` with deterministic **SHA-256** input/output fingerprints.
2. **EU 2026 (`2026-07-01` €3/item Flat Duty + `2026-11-01` €2/line UHF) Parcel Consolidation & PID/IOSS Auditor**
   - Quantifies raw unconsolidated customs fee bleed vs line-consolidated optimized fee across identical `(order_id, wco_hs6, origin_country)` variants.
   - Reports both **Full Line-Consolidation Savings (`€3 + €2 = €5/line`)** and **Conservative UHF-Only Savings (`€2/line`)**, plus monthly `€` projection.
   - Flags missing PIDs, missing/malformed IOSS numbers, and consignments exceeding `€150`.
3. **Official Public-Domain & CC BY 4.0 Data Tools (Zero Web Scraping)**
   - Keyless `federalregister.gov/api/v1` watcher query builder & response parser (date-chunked below the 2,000-row cap).
   - USITC `/reststop/exportList` parser strictly aggregated to **6-digit WCO HS reference headings**.
   - **CC BY 4.0** Google BigQuery `patents-public-data.patents.publications` parameterized SQL builder for `USRE` reissue family tracking and backward/forward citation trees.
4. **2 Production-Structured Apify Store Pay-Per-Event (PPE) + MCP Actors** (`actors/section232-bom-mcp/` & `actors/eu2026-uhf-auditor-mcp/`) with `readOnlyHint: true`, MCP `server.json`, `Dockerfile`, and local zero-dependency CLI test mode.

---

## Mandatory Legal & Compliance Boundary

> **DutyBOM.dev Informational Engineering & Research Tool Only**: All outputs use **6-digit WCO HS reference codes only**. DutyBOM.dev does **NOT** generate official 8-digit or 10-digit US CBP entry-filing HTSUS classifications, does **NOT** conduct customs business under `19 U.S.C. § 1641` / `19 CFR §§ 111.1, 111.4` (see CBP `HQ H350722`), and does **NOT** provide legal advice or patent Freedom-to-Operate (FTO) opinions under `37 CFR § 11.14`. All billing UI elements in this local MVP are marked **`LOCAL PREVIEW — NOT CONNECTED TO LIVE BILLING`**.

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

> **Apify Store PPE & MCP Note**: Pay-Per-Event billing events (`sku-audit`, `batch-csv-audit`, `order-audit`, `batch-eu-csv-audit`) are configured in Apify Console and charged via `PPEChargeAdapter` (with `event_charge_limit_reached` handling). MCP exposure in V1 routes through Apify's official `mcp.apify.com` Actor runner (`readOnlyHint: true`, see `server.json`).
