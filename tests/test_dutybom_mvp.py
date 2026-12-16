"""End-to-End Automated Test Suite for DutyBOM.dev Local ¥0 MVP.

Verifies:
1. Section 232 9903.82.03 exact 14.99% PASS vs 15.00% FAIL boundary & 0% 9903.82.01.
2. Packaging & accessory dilution anti-cheat rejection.
3. Chapters 72, 73, 74, 76 base-metal statutory exclusion.
4. Weight-reduction tax-savings simulator mathematical accuracy (pure removal + polymer sub).
5. 1,000-SKU batch CSV throughput (< 1.0 s) & SHA-256 determinism.
6. EU 2026 EUR 3/item + EUR 2/line UHF consolidation math, PID/IOSS flags, >EUR 150 split.
7. Keyless Federal Register v1 query/parser, USITC HS6 parser, CC BY 4.0 BigQuery SQL builder.
8. Both Apify/MCP Actors running end-to-end via subprocess on sample_input.json.
9. Open-source MIT CLI end-to-end execution.
10. Live local HTTP Web Server verification: GET /, POST /api/section232, /api/section232/batch,
    /api/eu-uhf, /api/bigquery-sql.
11. Repo-wide compliance guard: zero forbidden brand name ('ClearToShip') and zero Google
    Patents web scraping endpoints.
"""

from __future__ import annotations

import asyncio
import csv
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dutybom_core.compliance import sanitize_csv_cell  # noqa: E402
from dutybom_core.eu2026_uhf_engine import audit_eu2026_csv, audit_eu2026_orders  # noqa: E402
from dutybom_core.public_feeds import (  # noqa: E402
    OFFLINE_FEDERAL_REGISTER_FIXTURE,
    OFFLINE_USITC_EXPORT_FIXTURE,
    build_bigquery_citation_tree_sql,
    build_bigquery_usre_family_sql,
    build_federal_register_query_windows,
    parse_federal_register_response,
    parse_usitc_export_list_to_wco_hs6,
)
from dutybom_core.section232_engine import (  # noqa: E402
    audit_batch_bom_csv,
    calculate_section232_sku,
)
from web.app import create_server  # noqa: E402


class TestSection232Engine(unittest.TestCase):
    def test_exact_1499_pass_vs_1500_fail_boundary(self) -> None:
        # 149.9 g metal / 1000.0 g device = 14.99% -> PASS 9903.82.03
        res_pass = calculate_section232_sku(
            sku="EDGE-1499",
            wco_hs6="851822",
            steel_g=49.9,
            aluminum_g=80.0,
            copper_g=20.0,
            non_metal_g=850.1,
            customs_value_usd=60.0,
            section232_rate_pct=25.0,
        )
        self.assertTrue(res_pass["exempt_9903_82_03"])
        self.assertEqual(res_pass["status"], "PASS_9903_82_03_SAFE_HARBOR")
        self.assertEqual(res_pass["suggested_ch99_reference"], "9903.82.03")
        self.assertAlmostEqual(res_pass["metal_weight_ratio_pct"], 14.99, places=4)
        self.assertEqual(res_pass["duty_exposure"]["estimated_232_duty_per_unit_usd"], 0.0)

        # 150.0 g metal / 1000.0 g device = 15.00% -> FAIL (threshold is strictly < 15.0%)
        res_fail = calculate_section232_sku(
            sku="EDGE-1500",
            wco_hs6="851822",
            steel_g=50.0,
            aluminum_g=80.0,
            copper_g=20.0,
            non_metal_g=850.0,
            customs_value_usd=60.0,
            section232_rate_pct=25.0,
        )
        self.assertFalse(res_fail["exempt_9903_82_03"])
        self.assertEqual(res_fail["status"], "FAIL_EXCEEDS_15PCT_THRESHOLD")
        self.assertAlmostEqual(res_fail["metal_weight_ratio_pct"], 15.0, places=4)
        self.assertAlmostEqual(res_fail["duty_exposure"]["estimated_232_duty_per_unit_usd"], 15.0, places=2)

    def test_zero_metal_9903_82_01(self) -> None:
        res = calculate_section232_sku(
            sku="POLY-00",
            wco_hs6="847130",
            steel_g=0,
            aluminum_g=0,
            copper_g=0,
            non_metal_g=250,
            customs_value_usd=40,
        )
        self.assertTrue(res["exempt_9903_82_03"])
        self.assertEqual(res["status"], "PASS_ZERO_APPLICABLE_METAL")
        self.assertEqual(res["suggested_ch99_reference"], "9903.82.01")

    def test_packaging_dilution_anti_cheat_rejection(self) -> None:
        # Device-only: 180g metal / 900g total = 20.00% (FAIL)
        # With 500g retail box + 100g accessory: 180 / 1500 = 12.0% (INVALID DILUTION)
        res = calculate_section232_sku(
            sku="ANTI-CHEAT-01",
            wco_hs6="851822",
            components=[
                {"name": "Aluminum Frame", "material_type": "aluminum", "weight_g": 120, "component_role": "device"},
                {"name": "Steel Screws", "material_type": "steel", "weight_g": 60, "component_role": "device"},
                {"name": "ABS Housing", "material_type": "non_metal", "weight_g": 720, "component_role": "device"},
                {"name": "Heavy Retail Gift Box", "material_type": "non_metal", "weight_g": 500, "component_role": "packaging"},
                {"name": "Carrying Pouch", "material_type": "non_metal", "weight_g": 100, "component_role": "accessory"},
            ],
            customs_value_usd=48.0,
            section232_rate_pct=25.0,
        )
        self.assertFalse(res["exempt_9903_82_03"])
        self.assertAlmostEqual(res["metal_weight_ratio_pct"], 20.0, places=4)
        self.assertAlmostEqual(res["weights_g"]["device_net_weight_g"], 900.0, places=4)
        self.assertAlmostEqual(res["weights_g"]["excluded_non_device_g"], 600.0, places=4)
        self.assertTrue(any("PACKAGING/ACCESSORY ANTI-CHEAT" in w for w in res["anti_cheat_warnings"]))
        self.assertTrue(any("CRITICAL" in w for w in res["anti_cheat_warnings"]))

    def test_chapters_72_73_74_76_excluded_even_under_15pct(self) -> None:
        for ch, hs6 in [("72", "721049"), ("73", "732690"), ("74", "741980"), ("76", "761699")]:
            res = calculate_section232_sku(
                sku=f"BASE-{ch}",
                wco_hs6=hs6,
                steel_g=10.0,
                non_metal_g=990.0,  # Only 1.0% metal — still statutorily excluded!
                customs_value_usd=20.0,
                section232_rate_pct=50.0,
            )
            self.assertFalse(res["exempt_9903_82_03"], f"Chapter {ch} must be excluded")
            self.assertTrue(res["base_metal_chapter_excluded"])
            self.assertEqual(res["status"], "INELIGIBLE_BASE_METAL_CHAPTER")
            self.assertFalse(res["weight_reduction_simulator"]["applicable"])

    def test_10digit_hts_truncated_to_wco_hs6(self) -> None:
        res = calculate_section232_sku(
            sku="TRUNC-10",
            wco_hs6="8518.22.00.20",
            aluminum_g=50,
            non_metal_g=950,
        )
        self.assertEqual(res["wco_hs6_reference"], "851822")
        self.assertTrue(any("HQ H350722" in w for w in res["anti_cheat_warnings"]))

    def test_weight_reduction_simulator_exact_math(self) -> None:
        # 180g metal / 900g device = 20%, target 14.5%, k_poly = 0.45, CV=$48, rate=25% => $12/unit, $12,000/1k
        res = calculate_section232_sku(
            sku="SIM-01",
            wco_hs6="851822",
            aluminum_g=180.0,
            non_metal_g=720.0,
            customs_value_usd=48.0,
            section232_rate_pct=25.0,
            target_ratio_pct=14.5,
            polymer_density_ratio=0.45,
        )
        sim = res["weight_reduction_simulator"]
        self.assertTrue(sim["applicable"])
        self.assertAlmostEqual(sim["savings_per_unit_usd"], 12.0, places=2)
        self.assertAlmostEqual(sim["savings_per_1000_units_usd"], 12000.0, places=2)

        # Verify pure removal hits exact 14.5%
        dm_pure = sim["pure_metal_removal_g"]
        new_ratio_pure = ((180.0 - dm_pure) / (900.0 - dm_pure)) * 100.0
        self.assertAlmostEqual(new_ratio_pure, 14.5, places=3)

        # Verify polymer substitution hits exact 14.5%
        dm_poly = sim["polymer_sub_metal_to_replace_g"]
        add_poly = sim["polymer_sub_added_polymer_g"]
        new_ratio_poly = ((180.0 - dm_poly) / (900.0 - dm_poly + add_poly)) * 100.0
        self.assertAlmostEqual(new_ratio_poly, 14.5, places=3)

    def test_1000_sku_batch_csv_speed_and_sha256_determinism(self) -> None:
        header = "sku,product_name,wco_hs6,customs_value_usd,section232_rate_pct,steel_g,aluminum_g,copper_g,non_metal_g,packaging_g,accessory_g"
        rows = [header]
        for i in range(1000):
            hs6 = "732690" if i % 20 == 0 else "851822"
            metal = 180 if i % 3 == 0 else 100
            rows.append(f"SKU-{i:04d},Device {i},{hs6},40.00,25,20,{metal - 20},0,800,250,10")
        csv_text = "\n".join(rows)

        t0 = time.perf_counter()
        out1 = audit_batch_bom_csv(csv_text)
        elapsed = time.perf_counter() - t0
        out2 = audit_batch_bom_csv(csv_text)

        self.assertEqual(out1["summary"]["total_skus"], 1000)
        self.assertLess(elapsed, 1.0, f"1,000-SKU batch took {elapsed:.3f}s (expected < 1.0s)")
        self.assertEqual(out1["reproducibility"]["input_sha256"], out2["reproducibility"]["input_sha256"])
        self.assertEqual(out1["reproducibility"]["output_sha256"], out2["reproducibility"]["output_sha256"])
        self.assertEqual(out1["reproducibility"]["csv_sha256"], out2["reproducibility"]["csv_sha256"])
        self.assertIn("DutyBOM.dev", out1["audit_csv"])
        self.assertIn("19 CFR", out1["audit_csv"])


class TestEU2026UHFEngine(unittest.TestCase):
    def test_eu2026_consolidation_exact_math_and_compliance_flags(self) -> None:
        sample_csv = (REPO_ROOT / "samples" / "sample_eu_orders.csv").read_text(encoding="utf-8")
        res = audit_eu2026_csv(sample_csv, period_days=7)

        # Verify order-level exact math:
        # EU-2026-001: 3 lines same HS6 (610910, CN), val EUR 57 (<=150)
        #   raw = 3 * (3+2) = EUR 15.00; opt = 1 * (3+2) = EUR 5.00; full savings = EUR 10.00; uhf-only = EUR 4.00
        # EU-2026-002: 3 lines (2x 392690 + 1x 854442, CN), val EUR 43 (<=150), missing IOSS + 1 missing PID
        #   raw = 3 * 5 = EUR 15.00; opt = 2 * 5 = EUR 10.00; full savings = EUR 5.00; uhf-only = EUR 2.00
        # EU-2026-003: 1 line, val EUR 185 (>150 -> standard customs, no EUR 3 flat duty; UHF EUR 2)
        orders_by_id = {o["order_id"]: o for o in res["orders"]}

        o1 = orders_by_id["EU-2026-001"]
        self.assertEqual(o1["raw_customs_lines"], 3)
        self.assertEqual(o1["consolidated_customs_lines"], 1)
        self.assertEqual(o1["raw_total_fee_eur"], 15.0)
        self.assertEqual(o1["optimized_total_fee_eur"], 5.0)
        self.assertEqual(o1["full_line_consolidation_savings_eur"], 10.0)
        self.assertEqual(o1["conservative_uhf_only_savings_eur"], 4.0)
        self.assertEqual(o1["missing_pid_count"], 1)
        self.assertEqual(o1["ioss_status"], "VALID")

        o2 = orders_by_id["EU-2026-002"]
        self.assertEqual(o2["raw_customs_lines"], 3)
        self.assertEqual(o2["consolidated_customs_lines"], 2)
        self.assertEqual(o2["full_line_consolidation_savings_eur"], 5.0)
        self.assertEqual(o2["ioss_status"], "MISSING_IOSS")

        o3 = orders_by_id["EU-2026-003"]
        self.assertEqual(o3["regime"], "STANDARD_EU_CUSTOMS_GT_150_EUR")
        self.assertIn("EXCEEDS_150_EUR_STANDARD_CUSTOMS_REQUIRED", o3["compliance_flags"])

        s = res["summary"]
        self.assertEqual(s["batch_full_line_savings_eur"], 15.0)
        self.assertEqual(s["batch_conservative_uhf_only_savings_eur"], 6.0)
        self.assertEqual(s["missing_pid_line_items"], 2)
        self.assertEqual(s["orders_with_missing_or_invalid_ioss"], 1)
        self.assertAlmostEqual(s["projected_monthly_full_savings_eur"], round(15.0 * 30 / 7, 2), places=2)


class TestPublicFeeds(unittest.TestCase):
    def test_federal_register_windows_and_fixture(self) -> None:
        windows = build_federal_register_query_windows("2026-04-01", "2026-05-31", chunk_days=30)
        self.assertGreaterEqual(len(windows), 2)
        self.assertTrue(all("federalregister.gov/api/v1/documents.json" in w["url"] for w in windows))

        parsed = parse_federal_register_response(OFFLINE_FEDERAL_REGISTER_FIXTURE)
        self.assertEqual(parsed["count"], 2)
        self.assertIn("9903.82.03", parsed["documents"][0]["matched_topics"])
        self.assertIn("Proclamation 11021", parsed["documents"][0]["matched_topics"])

    def test_usitc_export_parser_enforces_hs6_only(self) -> None:
        parsed = parse_usitc_export_list_to_wco_hs6(OFFLINE_USITC_EXPORT_FIXTURE)
        self.assertEqual(parsed["wco_hs6_count"], 3)  # Two 8518.22.* rows collapsed to one HS6
        by_hs = {e["wco_hs6_reference"]: e for e in parsed["entries"]}
        self.assertEqual(by_hs["851822"]["source_row_count"], 2)
        self.assertFalse(by_hs["851822"]["base_metal_excluded_from_9903_82_03"])
        self.assertTrue(by_hs["732690"]["base_metal_excluded_from_9903_82_03"])
        self.assertTrue(by_hs["761699"]["base_metal_excluded_from_9903_82_03"])

    def test_bigquery_cc_by_4_sql_builder(self) -> None:
        q1 = build_bigquery_usre_family_sql("US-10456789-B2")
        self.assertEqual(q1["parameters"]["publication_number"], "US-10456789-B2")
        self.assertTrue(q1["data_license"]["zero_web_scraping"])
        self.assertIn("CC BY 4.0", q1["data_license"]["license"])
        self.assertIn("patents-public-data.patents.publications", q1["standard_sql"])
        self.assertIn("@publication_number", q1["standard_sql"])
        self.assertIn("^US-RE", q1["standard_sql"])

        q2 = build_bigquery_citation_tree_sql("US-RE48123-E1")
        self.assertIn("BACKWARD", q2["standard_sql"])
        self.assertIn("FORWARD", q2["standard_sql"])


class TestApifyActorsAndCLI(unittest.TestCase):
    def test_section232_actor_runs_locally_end_to_end(self) -> None:
        actor_script = REPO_ROOT / "actors" / "section232-bom-mcp" / "main.py"
        sample_in = REPO_ROOT / "actors" / "section232-bom-mcp" / "sample_input.json"
        proc = subprocess.run(
            [sys.executable, str(actor_script), "--input", str(sample_in)],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["compliance"]["brand"], "DutyBOM.dev")
        self.assertEqual(data["actor_meta"]["actor_name"], "dutybom-section232-bom-mcp")
        self.assertTrue(data["actor_meta"]["mcp_read_only_hint"])
        self.assertEqual(data["actor_meta"]["ppe_charges"][0]["event_name"], "sku-audit")
        self.assertFalse(data["result"]["exempt_9903_82_03"])  # 180g / 900g = 20% FAIL
        self.assertAlmostEqual(data["result"]["metal_weight_ratio_pct"], 20.0, places=4)
        self.assertAlmostEqual(
            data["result"]["weight_reduction_simulator"]["savings_per_1000_units_usd"], 12000.0, places=2
        )

    def test_eu2026_actor_runs_locally_end_to_end(self) -> None:
        actor_script = REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp" / "main.py"
        sample_in = REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp" / "sample_input.json"
        proc = subprocess.run(
            [sys.executable, str(actor_script), "--input", str(sample_in)],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["compliance"]["brand"], "DutyBOM.dev")
        self.assertEqual(data["actor_meta"]["actor_name"], "dutybom-eu2026-uhf-auditor-mcp")
        self.assertTrue(data["actor_meta"]["mcp_read_only_hint"])
        self.assertEqual(data["actor_meta"]["ppe_charges"][0]["event_name"], "order-audit")
        self.assertEqual(data["summary"]["eliminated_redundant_lines"], 3)
        self.assertEqual(data["summary"]["batch_full_line_savings_eur"], 15.0)

    def test_open_source_cli_commands(self) -> None:
        cli = REPO_ROOT / "cli" / "dutybom_cli.py"
        p1 = subprocess.run(
            [
                sys.executable,
                str(cli),
                "section232",
                "--wco-hs6",
                "851822",
                "--aluminum-g",
                "100",
                "--non-metal-g",
                "900",
                "--customs-value-usd",
                "50",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        d1 = json.loads(p1.stdout)
        self.assertTrue(d1["result"]["exempt_9903_82_03"])
        self.assertAlmostEqual(d1["result"]["metal_weight_ratio_pct"], 10.0, places=4)

        with tempfile.TemporaryDirectory() as td:
            out_csv = Path(td) / "audit.csv"
            p2 = subprocess.run(
                [
                    sys.executable,
                    str(cli),
                    "batch-csv",
                    "--csv",
                    str(REPO_ROOT / "samples" / "sample_bom_batch.csv"),
                    "--out-csv",
                    str(out_csv),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            d2 = json.loads(p2.stdout)
            self.assertEqual(d2["summary"]["total_skus"], 7)
            self.assertTrue(out_csv.exists())
            self.assertIn("DutyBOM.dev", out_csv.read_text(encoding="utf-8"))

        p3 = subprocess.run(
            [sys.executable, str(cli), "bigquery-sql", "--publication", "US-10456789-B2"],
            capture_output=True,
            text=True,
            check=True,
        )
        d3 = json.loads(p3.stdout)
        self.assertIn("patents-public-data.patents.publications", d3["standard_sql"])


class TestLocalWebServerAndComplianceGuard(unittest.TestCase):
    def test_local_web_server_live_endpoints(self) -> None:
        server = create_server(host="127.0.0.1", port=0, verbose=False)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        # Use direct loopback opener so local tests are unaffected by shell HTTP_PROXY env vars
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            # 1. GET /
            with opener.open(f"{base}/", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                html = resp.read().decode("utf-8")
                self.assertIn("DutyBOM.dev", html)
                self.assertIn("LOCAL PREVIEW — NOT CONNECTED TO LIVE BILLING", html)
                self.assertIn("19 CFR", html)

            # 1b. GET /api/health
            with opener.open(f"{base}/api/health", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")
                self.assertEqual(health["compliance"]["brand"], "DutyBOM.dev")

            # 2. POST /api/section232
            req_s232 = urllib.request.Request(
                f"{base}/api/section232",
                data=json.dumps(
                    {
                        "sku": "HTTP-TEST-01",
                        "wco_hs6": "851822",
                        "aluminum_g": 180,
                        "non_metal_g": 720,
                        "packaging_g": 400,
                        "customs_value_usd": 48,
                        "section232_rate_pct": 25,
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req_s232, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body["compliance"]["brand"], "DutyBOM.dev")
                self.assertFalse(body["result"]["exempt_9903_82_03"])
                self.assertAlmostEqual(body["result"]["metal_weight_ratio_pct"], 20.0, places=4)

            # 2b. POST /api/section232/batch
            sample_bom = (REPO_ROOT / "samples" / "sample_bom_batch.csv").read_text(encoding="utf-8")
            req_batch = urllib.request.Request(
                f"{base}/api/section232/batch",
                data=json.dumps({"csv_text": sample_bom}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req_batch, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body["summary"]["total_skus"], 7)

            # 3. POST /api/eu-uhf
            sample_eu = (REPO_ROOT / "samples" / "sample_eu_orders.csv").read_text(encoding="utf-8")
            req_eu = urllib.request.Request(
                f"{base}/api/eu-uhf",
                data=json.dumps({"csv_text": sample_eu, "period_days": 7}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req_eu, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body["summary"]["batch_full_line_savings_eur"], 15.0)
                self.assertEqual(body["summary"]["eliminated_redundant_lines"], 3)

            # 4. POST /api/bigquery-sql
            req_bq = urllib.request.Request(
                f"{base}/api/bigquery-sql",
                data=json.dumps({"publication_number": "US-RE48123-E1", "mode": "usre-family"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req_bq, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertIn("patents-public-data.patents.publications", body["standard_sql"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_repo_wide_compliance_guard_no_forbidden_brand_or_scraping(self) -> None:
        # Exclude this test file itself (which contains the guard strings as assertions)
        forbidden_brand = "Clear" + "ToShip"
        forbidden_scrape_host = "patents.google" + ".com"
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file():
                continue
            if path.resolve() == Path(__file__).resolve():
                continue
            if "__pycache__" in path.parts or ".git" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            self.assertNotIn(
                forbidden_brand.lower(),
                text.lower(),
                f"Forbidden brand found in {path}",
            )
            self.assertNotIn(
                forbidden_scrape_host,
                text.lower(),
                f"Forbidden scraping host found in {path}",
            )


class TestSecurityAndBoundaryRegressions(unittest.TestCase):
    """Regression tests verifying all P0, P1, and P2 fixes from opc-reviewer audit."""

    def test_p0_1_actor_docker_context_and_isolated_container_layout(self) -> None:
        self.assertTrue((REPO_ROOT / ".dockerignore").is_file())
        actor_dirs = [
            REPO_ROOT / "actors" / "section232-bom-mcp",
            REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp",
        ]
        for actor_dir in actor_dirs:
            actor_json = json.loads((actor_dir / ".actor" / "actor.json").read_text(encoding="utf-8"))
            self.assertEqual(actor_json.get("dockerContextDir"), "../../..")
            context_dir = (actor_dir / ".actor" / actor_json["dockerContextDir"]).resolve()
            self.assertEqual(context_dir, REPO_ROOT.resolve())

            # Verify every COPY source in Dockerfile exists relative to dockerContextDir
            dockerfile_lines = (actor_dir / "Dockerfile").read_text(encoding="utf-8").splitlines()
            copy_sources = []
            for line in dockerfile_lines:
                stripped = line.strip()
                if stripped.startswith("COPY "):
                    parts = stripped.split()
                    copy_sources.append(parts[1])
            self.assertGreaterEqual(len(copy_sources), 3)
            for src in copy_sources:
                self.assertTrue((context_dir / src).exists(), f"Missing Docker COPY source {src} in {context_dir}")

            # Simulate isolated container layout (/tmp/.../app/main.py + /tmp/.../app/dutybom_core)
            # executed from a completely different working directory (/tmp)
            with tempfile.TemporaryDirectory() as td:
                app_dir = Path(td) / "app"
                app_dir.mkdir()
                shutil.copytree(REPO_ROOT / "dutybom_core", app_dir / "dutybom_core")
                shutil.copy2(actor_dir / "main.py", app_dir / "main.py")
                shutil.copy2(actor_dir / "sample_input.json", app_dir / "sample_input.json")
                proc = subprocess.run(
                    [sys.executable, str(app_dir / "main.py"), "--input", str(app_dir / "sample_input.json")],
                    cwd=td,  # Non-app working directory!
                    capture_output=True,
                    text=True,
                    check=True,
                )
                data = json.loads(proc.stdout)
                self.assertEqual(data["compliance"]["brand"], "DutyBOM.dev")

    def test_p0_2_web_ui_xss_escaping_and_clickwrap_enforcement(self) -> None:
        html = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("function escHtml(", html)
        self.assertIn("function requireClickwrap(", html)
        # Ensure page load does NOT auto-bypass clickwrap
        self.assertNotIn("Auto-run initial calculation on page load", html)
        # Ensure dangerous dynamic templates are always escaped with escHtml(...)
        for raw_interp in (
            "${data.error}",
            "${r.sku}",
            "${o.order_id}",
            "${w}",
            "${data.standard_sql}",
            "${o.compliance_flags",
        ):
            self.assertNotIn(raw_interp, html, f"Unescaped DOM interpolation found: {raw_interp}")

    def test_p0_3_csv_formula_injection_neutralized(self) -> None:
        payloads = [
            "=CMD|' /C calc'!A0",
            "+SUM(1+1)",
            "-2+3",
            "@SUM(A1:A2)",
            "  =HYPERLINK(\"http://evil.example\")",
            "\t=1+1",
            "\r=1+1",
        ]
        for p in payloads:
            sanitized = sanitize_csv_cell(p)
            self.assertTrue(sanitized.startswith("'"), f"Failed to sanitize CSV formula payload: {p!r}")

        # End-to-end Section 232 batch CSV export
        bom_csv = (
            "sku,product_name,wco_hs6,customs_value_usd,section232_rate_pct,steel_g,aluminum_g,copper_g,non_metal_g\n"
            "\"=CMD|' /C calc'!A0\",\"+BadProduct\",851822,50,25,10,20,0,500\n"
        )
        s232_out = audit_batch_bom_csv(bom_csv)
        csv_lines = [ln for ln in s232_out["audit_csv"].splitlines() if not ln.startswith("#")]
        rows = list(csv.DictReader(io.StringIO("\n".join(csv_lines))))
        self.assertTrue(rows[0]["sku"].startswith("'="))
        self.assertTrue(rows[0]["product_name"].startswith("'+"))

        # End-to-end EU 2026 CSV export
        eu_out = audit_eu2026_orders(
            [
                {
                    "order_id": "@SUM(1+1)",
                    "sku": "=HYPERLINK(\"http://evil\")",
                    "wco_hs6": "610910",
                    "origin_country": "CN",
                    "quantity": 1,
                    "unit_value_eur": 20.0,
                    "pid": "",
                    "ioss_number": "IM2760000123",
                }
            ]
        )
        eu_lines = [ln for ln in eu_out["audit_csv"].splitlines() if not ln.startswith("#")]
        eu_rows = list(csv.DictReader(io.StringIO("\n".join(eu_lines))))
        self.assertTrue(eu_rows[0]["order_id"].startswith("'@"))

    def test_p1_1_web_api_rejects_malformed_json_and_sets_security_headers(self) -> None:
        server = create_server(host="127.0.0.1", port=0, verbose=False)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            # Verify security headers on GET /
            with opener.open(f"{base}/", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
                self.assertIn("default-src 'self'", resp.headers.get("Content-Security-Policy") or "")

            bad_requests = [
                ("/api/section232", b"[1, 2, 3]"),
                ("/api/section232", b"null"),
                ("/api/section232", json.dumps({"wco_hs6": "851822", "steel_g": "NaN", "non_metal_g": 100}).encode()),
                ("/api/section232", json.dumps({"wco_hs6": "851822", "steel_g": 10, "non_metal_g": 90, "customs_value_usd": -50}).encode()),
                ("/api/section232/batch", json.dumps({"csv_text": "sku,non_metal_g\nA,100", "section232_rate_pct": None}).encode()),
                ("/api/eu-uhf", json.dumps({"items": [], "period_days": None}).encode()),
            ]
            for endpoint, payload in bad_requests:
                req = urllib.request.Request(
                    f"{base}{endpoint}",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError, msg=f"Expected 400 for {endpoint} {payload!r}") as ctx:
                    opener.open(req, timeout=5)
                self.assertEqual(ctx.exception.code, 400, f"Got {ctx.exception.code} instead of 400 for {endpoint}")
                self.assertEqual(ctx.exception.headers.get("X-Content-Type-Options"), "nosniff")
                ctx.exception.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_p1_2_section232_boundary_guards(self) -> None:
        # 1. NaN / Infinity rejected
        for bad_val in ("NaN", "Infinity", "-Infinity", "abc"):
            with self.assertRaises(ValueError):
                calculate_section232_sku(sku="BAD-NUM", wco_hs6="851822", steel_g=bad_val, non_metal_g=100)

        # 2. Negative customs_value_usd or rate_pct rejected
        with self.assertRaises(ValueError):
            calculate_section232_sku(sku="NEG-CV", wco_hs6="851822", steel_g=20, non_metal_g=80, customs_value_usd=-10)
        with self.assertRaises(ValueError):
            calculate_section232_sku(sku="NEG-RATE", wco_hs6="851822", steel_g=20, non_metal_g=80, section232_rate_pct=-5)

        # 3. 100% metal device (non_metal == 0): pure removal infeasible (no 0g device), polymer sub works
        res_100 = calculate_section232_sku(
            sku="ALL-METAL-100",
            wco_hs6="851822",
            steel_g=200.0,
            non_metal_g=0.0,
            customs_value_usd=40.0,
            section232_rate_pct=25.0,
            target_ratio_pct=14.5,
            polymer_density_ratio=0.45,
        )
        sim = res_100["weight_reduction_simulator"]
        self.assertFalse(sim["pure_removal_feasible"])
        self.assertIsNone(sim["pure_metal_removal_g"])
        self.assertIsNone(sim["pure_removal_projected_device_g"])
        self.assertTrue(sim["polymer_sub_feasible"])
        # Verify polymer replacement leaves positive mass at exact 14.5% metal
        rem = sim["polymer_sub_metal_to_replace_g"]
        add_p = sim["polymer_sub_added_polymer_g"]
        new_ratio = ((200.0 - rem) / (200.0 - rem + add_p)) * 100.0
        self.assertAlmostEqual(new_ratio, 14.5, places=3)

        # 4. Invalid applicable_metals rejected explicitly (no silent fallback)
        with self.assertRaises(ValueError):
            calculate_section232_sku(
                sku="BAD-METAL",
                wco_hs6="851822",
                steel_g=50,
                non_metal_g=50,
                applicable_metals=["zinc"],
            )

        # 5. Invalid target_ratio_pct rejected explicitly
        with self.assertRaises(ValueError):
            calculate_section232_sku(sku="BAD-TARGET", wco_hs6="851822", steel_g=20, non_metal_g=80, target_ratio_pct=15.0)

        # 6. P2-1 & P2-2 warnings: malformed wco_hs6 + 9903.82.01 with other Annex IV metal
        res_warn = calculate_section232_sku(
            sku="WARN-CHECK",
            wco_hs6="invalid",
            steel_g=0,
            aluminum_g=50,
            non_metal_g=950,
            applicable_metals=["steel"],
        )
        self.assertTrue(any("INVALID_WCO_HS6_INPUT" in w for w in res_warn["anti_cheat_warnings"]))
        self.assertTrue(any("OTHER_ANNEX_IV_METAL_PRESENT" in w for w in res_warn["anti_cheat_warnings"]))

    def test_p1_3_eu2026_fractional_qty_conflicting_ioss_and_nan(self) -> None:
        # 1. Fractional quantity rejected (no silent int truncation)
        with self.assertRaises(ValueError):
            audit_eu2026_orders(
                [
                    {
                        "order_id": "FRAC-1",
                        "sku": "A",
                        "wco_hs6": "610910",
                        "origin_country": "CN",
                        "quantity": "1.9",
                        "unit_value_eur": 100.0,
                        "pid": "123",
                        "ioss_number": "IM2760000123",
                    }
                ]
            )

        # 2. Conflicting valid IOSS numbers within same order flagged as CONFLICTING_IOSS
        res = audit_eu2026_orders(
            [
                {
                    "order_id": "CONF-1",
                    "sku": "A",
                    "wco_hs6": "610910",
                    "origin_country": "CN",
                    "quantity": 1,
                    "unit_value_eur": 20.0,
                    "pid": "123",
                    "ioss_number": "IM2760000123",
                },
                {
                    "order_id": "CONF-1",
                    "sku": "B",
                    "wco_hs6": "610910",
                    "origin_country": "CN",
                    "quantity": 1,
                    "unit_value_eur": 20.0,
                    "pid": "124",
                    "ioss_number": "IM2760000999",
                },
            ]
        )
        self.assertEqual(res["orders"][0]["ioss_status"], "CONFLICTING_IOSS")
        self.assertEqual(res["summary"]["orders_with_missing_or_invalid_ioss"], 1)

        # 3. NaN unit value rejected
        with self.assertRaises(ValueError):
            audit_eu2026_orders(
                [
                    {
                        "order_id": "NAN-1",
                        "sku": "A",
                        "wco_hs6": "610910",
                        "quantity": 1,
                        "unit_value_eur": "NaN",
                    }
                ]
            )

    def test_p1_4_apify_ppe_limit_and_disclaimers(self) -> None:
        # Verify disclaimers in both Actors' metadata and BigQuery Citation SQL
        for actor_dir in (
            REPO_ROOT / "actors" / "section232-bom-mcp",
            REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp",
        ):
            for fname in (".actor/actor.json", ".actor/input_schema.json", "server.json"):
                txt = (actor_dir / fname).read_text(encoding="utf-8")
                self.assertIn("19 CFR § 111.1", txt, f"Missing 19 CFR § 111.1 in {actor_dir / fname}")
                self.assertIn("HQ H350722", txt, f"Missing HQ H350722 in {actor_dir / fname}")
                self.assertIn("37 CFR § 11.14", txt, f"Missing 37 CFR § 11.14 in {actor_dir / fname}")

        cit_sql = build_bigquery_citation_tree_sql("US-RE48123-E1")["standard_sql"]
        self.assertIn("37 CFR § 11.14", cit_sql)
        self.assertIn("19 CFR § 111.1", cit_sql)

        # Verify PPEChargeAdapter checks event_charge_limit_reached gracefully
        spec = importlib.util.spec_from_file_location(
            "s232_actor_main",
            REPO_ROOT / "actors" / "section232-bom-mcp" / "main.py",
        )
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)

        class _MockChargeResult:
            event_charge_limit_reached = True

        class _MockActor:
            async def charge(self, event_name: str, count: int = 1):
                return _MockChargeResult()

        charger = mod.PPEChargeAdapter(apify_actor=_MockActor())
        out = asyncio.run(
            mod.execute_actor_payload(
                {"mode": "single", "sku": "PPE-TEST", "wco_hs6": "851822", "steel_g": 10, "non_metal_g": 90},
                charger,
            )
        )
        self.assertTrue(charger.charge_limit_reached)
        self.assertTrue(out["actor_meta"]["ppe_charge_limit_reached"])
        self.assertTrue(out["actor_meta"]["ppe_charges"][0]["event_charge_limit_reached"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
