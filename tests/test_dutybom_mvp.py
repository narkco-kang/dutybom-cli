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
11. Repo-wide compliance guard: zero legacy prohibited brand names and zero web scraping endpoints.
"""

from __future__ import annotations

import asyncio
import csv
import importlib.util
import io
import json
import os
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
    audit_single_bom_response,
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
            aluminum_smelt_cast_country="CN",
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
            aluminum_smelt_cast_country="CN",
            non_metal_g=950,
        )
        self.assertEqual(res["wco_hs6_reference"], "851822")
        self.assertTrue(any("HQ H350722" in w for w in res["anti_cheat_warnings"]))
        # L3 v15 P1-2: Raw 8/10-digit input code MUST NOT survive in JSON or CSV exported warnings
        self.assertNotIn("8518.22.00.20", json.dumps(res))
        self.assertNotIn("8518220020", json.dumps(res))
        batch_res = audit_batch_bom_csv(
            "sku,wco_hs6,steel_g,non_metal_g\nTRUNC-B,8518.22.00.20,50,950\n"
        )
        self.assertNotIn("8518.22.00.20", batch_res["audit_csv"])
        self.assertNotIn("8518220020", batch_res["audit_csv"])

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
        self.assertEqual(data["actor_meta"]["actor_name"], "section232-bom-mcp")
        self.assertFalse(data["actor_meta"]["mcp_read_only_hint"])
        self.assertEqual(
            data["actor_meta"]["cloud_side_effects"],
            ["apify_ppe_charge", "apify_dataset_write"],
        )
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
        self.assertEqual(data["actor_meta"]["actor_name"], "eu2026-uhf-auditor-mcp")
        self.assertFalse(data["actor_meta"]["mcp_read_only_hint"])
        self.assertEqual(
            data["actor_meta"]["cloud_side_effects"],
            ["apify_ppe_charge", "apify_dataset_write"],
        )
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
                "--aluminum-smelt-cast-country",
                "US",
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

            # L3 v15 P2 & L3 v16 P2: CLI batch-csv and eu-uhf MUST refuse --out-csv / --out-json overwriting
            # --csv input, both by identical path AND via a differently-named hard link to the same inode
            src_bom = Path(td) / "source_bom.csv"
            orig_bom_txt = "sku,wco_hs6,steel_g,non_metal_g\nSAFE-1,851822,50,950\n"
            src_bom.write_text(orig_bom_txt, encoding="utf-8")
            hl_bom = Path(td) / "hardlink_bom_alias.csv"
            os.link(src_bom, hl_bom)
            for target_out in (src_bom, hl_bom):
                p_ow_bom = subprocess.run(
                    [sys.executable, str(cli), "batch-csv", "--csv", str(src_bom), "--out-csv", str(target_out)],
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(p_ow_bom.returncode, 0)
                self.assertIn("refusing to overwrite target file", p_ow_bom.stderr)
                self.assertEqual(src_bom.read_text(encoding="utf-8"), orig_bom_txt)

            # L3 v19 P2: --out-csv and --out-json resolving to the same file (or hard link) MUST fail closed
            same_out = Path(td) / "same_artifact.out"
            p_same_bom = subprocess.run(
                [
                    sys.executable,
                    str(cli),
                    "batch-csv",
                    "--csv",
                    str(src_bom),
                    "--out-csv",
                    str(same_out),
                    "--out-json",
                    str(same_out),
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(p_same_bom.returncode, 0)
            self.assertIn("refusing to overwrite target file", p_same_bom.stderr)

            src_eu = Path(td) / "source_eu.csv"
            orig_eu_txt = (
                "order_id,declaration_type,sku,wco_hs6,origin_country,quantity,unit_value_eur\n"
                "EU-1,H7,S1,610910,CN,1,20.00\n"
            )
            src_eu.write_text(orig_eu_txt, encoding="utf-8")
            hl_eu = Path(td) / "hardlink_eu_alias.csv"
            os.link(src_eu, hl_eu)
            for target_out in (src_eu, hl_eu):
                p_ow_eu = subprocess.run(
                    [sys.executable, str(cli), "eu-uhf", "--csv", str(src_eu), "--out-csv", str(target_out)],
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(p_ow_eu.returncode, 0)
                self.assertIn("refusing to overwrite target file", p_ow_eu.stderr)
                self.assertEqual(src_eu.read_text(encoding="utf-8"), orig_eu_txt)

            p_same_eu = subprocess.run(
                [
                    sys.executable,
                    str(cli),
                    "eu-uhf",
                    "--csv",
                    str(src_eu),
                    "--out-csv",
                    str(same_out),
                    "--out-json",
                    str(same_out),
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(p_same_eu.returncode, 0)
            self.assertIn("refusing to overwrite target file", p_same_eu.stderr)

            # L3 v19 P2: Both Actor local runners MUST refuse --output overwriting --input (same path or hard link)
            for actor_rel, sample_rel in (
                ("actors/section232-bom-mcp/main.py", "actors/section232-bom-mcp/sample_input.json"),
                ("actors/eu2026-uhf-auditor-mcp/main.py", "actors/eu2026-uhf-auditor-mcp/sample_input.json"),
            ):
                actor_in = Path(td) / f"in_{Path(actor_rel).parent.name}.json"
                orig_in_txt = (REPO_ROOT / sample_rel).read_text(encoding="utf-8")
                actor_in.write_text(orig_in_txt, encoding="utf-8")
                actor_hl = Path(td) / f"hl_{Path(actor_rel).parent.name}.json"
                os.link(actor_in, actor_hl)
                for target_out in (actor_in, actor_hl):
                    p_act = subprocess.run(
                        [sys.executable, str(REPO_ROOT / actor_rel), "--input", str(actor_in), "--output", str(target_out)],
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(p_act.returncode, 0)
                    self.assertIn("refusing to overwrite source input JSON", p_act.stderr)
                    self.assertEqual(actor_in.read_text(encoding="utf-8"), orig_in_txt)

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
                self.assertIn("HOSTED WORKBENCH &amp; CREEM.IO CHECKOUT:", html)
                self.assertIn("https://www.creem.io/product/prod_1boTXgGBFHh7JPXfBBGSxo", html)
                self.assertIn("https://www.creem.io/product/prod_3TAwprmOEnxcpywX0QoQBQ", html)
                self.assertIn("https://mcp.apify.com/?actors=dutybom/section232-bom-mcp", html)
                self.assertIn("https://mcp.apify.com/?actors=dutybom/eu2026-uhf-auditor-mcp", html)
                self.assertNotIn("LOCAL PREVIEW — NOT CONNECTED TO LIVE BILLING", html)
                self.assertNotIn("Padd" + "le", html)
                self.assertIn("19 CFR", html)

            # 1b. GET /api/health (loopback => local; RENDER=true or bound_host=0.0.0.0 => hosted)
            prev_render = os.environ.pop("RENDER", None)
            try:
                with opener.open(f"{base}/api/health", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    health = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(health["status"], "ok")
                    self.assertEqual(health["deployment_mode"], "local")
                    self.assertTrue(health["local_preview_only"])
                    self.assertEqual(health["compliance"]["brand"], "DutyBOM.dev")

                os.environ["RENDER"] = "true"
                with opener.open(f"{base}/api/health", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    health_hosted = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(health_hosted["deployment_mode"], "hosted")
                    self.assertFalse(health_hosted["local_preview_only"])
            finally:
                os.environ.pop("RENDER", None)
                if prev_render is not None:
                    os.environ["RENDER"] = prev_render

            orig_bound_host = server.bound_host  # type: ignore[attr-defined]
            try:
                server.bound_host = "0.0.0.0"  # type: ignore[attr-defined]
                with opener.open(f"{base}/api/health", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    health_0000 = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(health_0000["deployment_mode"], "hosted")
                    self.assertFalse(health_0000["local_preview_only"])
            finally:
                server.bound_host = orig_bound_host  # type: ignore[attr-defined]

            # 2. POST /api/section232
            req_s232 = urllib.request.Request(
                f"{base}/api/section232",
                data=json.dumps(
                    {
                        "clickwrap_accepted": True,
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
                self.assertTrue(body["clickwrap_acknowledged"])
                self.assertFalse(body["result"]["exempt_9903_82_03"])
                self.assertAlmostEqual(body["result"]["metal_weight_ratio_pct"], 20.0, places=4)

            # 2b. POST /api/section232/batch
            sample_bom = (REPO_ROOT / "samples" / "sample_bom_batch.csv").read_text(encoding="utf-8")
            req_batch = urllib.request.Request(
                f"{base}/api/section232/batch",
                data=json.dumps({"clickwrap_accepted": True, "csv_text": sample_bom}).encode("utf-8"),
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
                data=json.dumps({"clickwrap_accepted": True, "csv_text": sample_eu, "period_days": 7}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req_eu, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body["summary"]["batch_full_line_savings_eur"], 15.0)
                self.assertEqual(body["summary"]["eliminated_redundant_lines"], 3)
                self.assertEqual(body["summary"]["uhf_rate_eur_per_item"], 2.0)

            # 3b. L3 v16 P0-1: Unsupported uhf_regime (e.g. nonexistent EUR 0.50 warehouse rate) rejected with HTTP 400
            req_eu_bad_regime = urllib.request.Request(
                f"{base}/api/eu-uhf",
                data=json.dumps(
                    {
                        "clickwrap_accepted": True,
                        "csv_text": sample_eu,
                        "period_days": 7,
                        "uhf_regime": "customs_warehouse_050eur",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_bad_reg:
                opener.open(req_eu_bad_regime, timeout=5)
            self.assertEqual(ctx_bad_reg.exception.code, 400)
            ctx_bad_reg.exception.close()

            # 4. POST /api/bigquery-sql
            req_bq = urllib.request.Request(
                f"{base}/api/bigquery-sql",
                data=json.dumps(
                    {"clickwrap_accepted": True, "publication_number": "US-RE48123-E1", "mode": "usre-family"}
                ).encode("utf-8"),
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
        # Dynamically construct forbidden strings so this test file itself is included in the scan
        forbidden_brand = "Clear" + "ToShip"
        forbidden_scrape_host = "patents.google" + ".com"
        scanned_self = False
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts or ".git" in path.parts:
                continue
            if path.resolve() == Path(__file__).resolve():
                scanned_self = True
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
        self.assertTrue(scanned_self, "Repo-wide compliance guard must scan tests/test_dutybom_mvp.py itself")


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
        self.assertIn("function openCreemCheckout(", html)
        self.assertIn("checkoutConsentCheck", html)
        self.assertIn("stripUnusedCsvColumns", html)
        self.assertIn("Hosted Data-Handling Notice:", html)
        self.assertIn("python3 cli/dutybom_cli.py section232", html)
        self.assertIn("pseudonymized locally in your browser before upload", html)
        self.assertIn("INVALID_IOSS_REDACTED", html)
        self.assertIn("s232SingleRunSeq", html)
        self.assertIn("s232RunSeq", html)
        self.assertIn("euRunSeq", html)
        self.assertIn("s232FileLoading", html)
        self.assertIn("euFileLoading", html)
        self.assertIn("s232FileLoadSeq", html)
        self.assertIn("euFileLoadSeq", html)
        self.assertIn("CREEM_CHECKOUT_URLS", html)
        self.assertIn("Object.prototype.hasOwnProperty.call(CREEM_CHECKOUT_URLS, planId)", html)
        self.assertIn("noopener,noreferrer", html)
        self.assertIn("openCreemCheckout(this.dataset.reopenPlan, this.dataset.reopenLabel)", html)
        self.assertIn("${escHtml(label)}", html)
        self.assertIn("${escHtml(planId)}", html)
        self.assertNotIn("readOnlyHint: true", html)
        self.assertNotIn("idempotentHint: true", html)
        self.assertNotIn("Padd" + "le", html)
        # Ensure README does not expose raw Creem links that bypass workbench consent
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("creem.io/product/", readme)
        self.assertNotIn("readOnlyHint: true", readme)
        self.assertNotIn("idempotentHint: true", readme)
        self.assertIn("navigation gate before opening Creem.io checkout", readme)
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
                (
                    "/api/section232",
                    json.dumps(
                        {"clickwrap_accepted": True, "wco_hs6": "851822", "steel_g": "NaN", "non_metal_g": 100}
                    ).encode(),
                ),
                (
                    "/api/section232",
                    json.dumps(
                        {
                            "clickwrap_accepted": True,
                            "wco_hs6": "851822",
                            "steel_g": 10,
                            "non_metal_g": 90,
                            "customs_value_usd": -50,
                        }
                    ).encode(),
                ),
                (
                    "/api/section232/batch",
                    json.dumps(
                        {"clickwrap_accepted": True, "csv_text": "sku,non_metal_g\nA,100", "section232_rate_pct": None}
                    ).encode(),
                ),
                (
                    "/api/eu-uhf",
                    json.dumps({"clickwrap_accepted": True, "items": [], "period_days": None}).encode(),
                ),
            ]
            # L3 v15 P1-1: Server-side literal boolean clickwrap_accepted=True gate across ALL 4 POST endpoints
            valid_bodies = {
                "/api/section232": {"sku": "CW-1", "wco_hs6": "851822", "steel_g": 10, "non_metal_g": 90},
                "/api/section232/batch": {"csv_text": "sku,wco_hs6,steel_g,non_metal_g\nCW-1,851822,10,90\n"},
                "/api/eu-uhf": {
                    "csv_text": "order_id,declaration_type,sku,wco_hs6,origin_country,quantity,unit_value_eur\nO1,H7,S1,610910,CN,1,20\n"
                },
                "/api/bigquery-sql": {"publication_number": "US-RE48123-E1", "mode": "usre-family"},
            }
            for ep, base_body in valid_bodies.items():
                bad_requests.append((ep, json.dumps(base_body).encode()))  # missing clickwrap_accepted
                for bad_cw in (False, "false", "true", 1):
                    bad_requests.append((ep, json.dumps({**base_body, "clickwrap_accepted": bad_cw}).encode()))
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

        # 6. P2-1 & P2-2 warnings: short numeric wco_hs6 (<4 digits) triggers UNVERIFIED_SCOPE (no false exemption),
        #    and L3 v21 P0-3: non-numeric/annotated HS codes fail closed with ValueError (never silently strip letters!)
        res_warn = calculate_section232_sku(
            sku="WARN-CHECK",
            wco_hs6="85",
            steel_g=0,
            aluminum_g=50,
            non_metal_g=950,
            applicable_metals=["steel"],
        )
        self.assertTrue(any("INVALID_WCO_HS6_INPUT" in w for w in res_warn["anti_cheat_warnings"]))
        self.assertTrue(any("OTHER_ANNEX_IV_METAL_PRESENT" in w for w in res_warn["anti_cheat_warnings"]))
        self.assertEqual(res_warn["scope_status"], "UNVERIFIED_SCOPE_WEIGHT_MODEL_ONLY")
        self.assertFalse(res_warn["exempt_9903_82_03"])
        self.assertIn("UNVERIFIED_SCOPE", res_warn["suggested_ch99_reference"])

        for bad_hs in ("invalid", "8504.40 (TBD)", "6109100010 / classification pending", "851822?"):
            with self.assertRaises(ValueError):
                calculate_section232_sku(sku="BAD-HS", wco_hs6=bad_hs, steel_g=10, non_metal_g=990)
            with self.assertRaises(ValueError):
                audit_batch_bom_csv(f"sku,wco_hs6,steel_g,non_metal_g\nBAD-HS,{bad_hs},10,990\n")

        for good_hs in ("8504.40.95", "8504-40-95", "8504 40 95"):
            ok_hs = calculate_section232_sku(sku="GOOD-HS", wco_hs6=good_hs, steel_g=10, non_metal_g=990)
            self.assertEqual(ok_hs["wco_hs6_reference"], "850440")
            self.assertTrue(ok_hs["exempt_9903_82_03"])

        res_ref_other_metal = calculate_section232_sku(
            sku="REF-OTHER-METAL",
            wco_hs6="851822",
            steel_g=0,
            aluminum_g=50,
            non_metal_g=950,
            applicable_metals=["steel"],
            aluminum_smelt_cast_country="CN",
        )
        self.assertTrue(any("OTHER_ANNEX_IV_METAL_PRESENT" in w for w in res_ref_other_metal["anti_cheat_warnings"]))
        self.assertTrue(
            any("CUSTOM_APPLICABLE_METALS_NARROWER_THAN_REFERENCE_MODEL" in w for w in res_ref_other_metal["anti_cheat_warnings"])
        )
        self.assertEqual(res_ref_other_metal["scope_status"], "UNVERIFIED_CUSTOM_METAL_OVERRIDE")
        self.assertEqual(res_ref_other_metal["status"], "INDETERMINATE_UNVERIFIED_METAL_SCOPE_OVERRIDE")
        self.assertFalse(res_ref_other_metal["exempt_9903_82_03"])
        self.assertNotEqual(res_ref_other_metal["suggested_ch99_reference"], "9903.82.01")
        self.assertNotEqual(res_ref_other_metal["suggested_ch99_reference"], "9903.82.03")

        # L3 v19 P0: Narrowing applicable_metals (e.g., copper-only on 851822 with 200g steel + 10g copper)
        # MUST NOT produce REFERENCE_ANNEX_IV_MODEL or PASS_9903_82_03_SAFE_HARBOR, and MUST warn in exported CSV
        narrow_batch = audit_batch_bom_csv(
            "sku,wco_hs6,steel_g,copper_g,non_metal_g,applicable_metals\n"
            "NARROW-OVR,851822,200,10,790,copper\n"
        )
        r_narrow = narrow_batch["results"][0]
        self.assertEqual(r_narrow["scope_status"], "UNVERIFIED_CUSTOM_METAL_OVERRIDE")
        self.assertEqual(r_narrow["status"], "INDETERMINATE_UNVERIFIED_METAL_SCOPE_OVERRIDE")
        self.assertFalse(r_narrow["exempt_9903_82_03"])
        self.assertTrue(
            any("CUSTOM_APPLICABLE_METALS_NARROWER_THAN_REFERENCE_MODEL" in w for w in r_narrow["anti_cheat_warnings"])
        )
        self.assertIn("CUSTOM_APPLICABLE_METALS_NARROWER_THAN_REFERENCE_MODEL", narrow_batch["audit_csv"])
        self.assertEqual(narrow_batch["summary"]["pass_9903_82_03_count"], 0)
        self.assertEqual(narrow_batch["summary"]["custom_metal_override_count"], 1)

        # 7. L3 v7 P1-1: explicit role="device" MUST NOT be falsely excluded by packaging name heuristics
        #    (e.g. "Carton cutter blade" 30g steel + 70g plastic => 30% FAIL, NOT 0% PASS)
        res_cutter = calculate_section232_sku(
            sku="CUTTER-01",
            wco_hs6="821193",
            components=[
                {"name": "Carton cutter blade", "material_type": "steel", "weight_g": 30, "component_role": "device"},
                {"name": "ABS Handle", "material_type": "non_metal", "weight_g": 70, "component_role": "device"},
                {"name": "Retail Box", "material_type": "non_metal", "weight_g": 400},  # unspecified role -> excluded!
            ],
            customs_value_usd=10.0,
            section232_rate_pct=25.0,
        )
        self.assertFalse(res_cutter["exempt_9903_82_03"])
        self.assertEqual(res_cutter["status"], "FAIL_EXCEEDS_15PCT_THRESHOLD")
        self.assertAlmostEqual(res_cutter["metal_weight_ratio_pct"], 30.0, places=4)
        self.assertAlmostEqual(res_cutter["weights_g"]["device_net_weight_g"], 100.0, places=4)
        self.assertAlmostEqual(res_cutter["weights_g"]["excluded_non_device_g"], 400.0, places=4)

        # 8. L3 v9 P0-3: "stainless steel 304" maps to steel (20% FAIL, NOT 0% PASS),
        #    unknown material "unobtainium_x" raises ValueError, and conflicting multi-row SKU HS6 raises ValueError
        res_ss304 = calculate_section232_sku(
            sku="SS304-FAIL",
            wco_hs6="851822",
            components=[
                {"name": "Bracket", "material_type": "stainless steel 304", "weight_g": 200, "component_role": "device"},
                {"name": "Enclosure", "material_type": "ABS", "weight_g": 800, "component_role": "device"},
            ],
            customs_value_usd=100.0,
            section232_rate_pct=25.0,
        )
        self.assertFalse(res_ss304["exempt_9903_82_03"])
        self.assertEqual(res_ss304["status"], "FAIL_EXCEEDS_15PCT_THRESHOLD")
        self.assertAlmostEqual(res_ss304["metal_weight_ratio_pct"], 20.0, places=4)
        self.assertAlmostEqual(res_ss304["duty_exposure"]["estimated_232_duty_per_unit_usd"], 25.0, places=2)

        with self.assertRaises(ValueError):
            calculate_section232_sku(
                sku="UNKNOWN-MAT",
                wco_hs6="851822",
                components=[
                    {"name": "Mystery Core", "material_type": "unobtainium_x", "weight_g": 200, "component_role": "device"},
                    {"name": "Enclosure", "material_type": "plastic", "weight_g": 800, "component_role": "device"},
                ],
            )

        with self.assertRaises(ValueError):
            audit_batch_bom_csv(
                "sku,wco_hs6,part_name,material_type,weight_g,component_role\n"
                "CONFLICT-SKU,851822,Shell,plastic,900,device\n"
                "CONFLICT-SKU,732690,Screw,steel,50,device\n"
            )

        # 9. L3 v9 P0-4: Unlisted HS6 (999999) returns UNVERIFIED_SCOPE_WEIGHT_MODEL_ONLY and exempt_9903_82_03=False
        res_unlisted = calculate_section232_sku(
            sku="UNLISTED-HS6",
            wco_hs6="999999",
            steel_g=50,
            non_metal_g=950,
            customs_value_usd=50.0,
            section232_rate_pct=25.0,
        )
        self.assertEqual(res_unlisted["scope_status"], "UNVERIFIED_SCOPE_WEIGHT_MODEL_ONLY")
        self.assertFalse(res_unlisted["verified_reference_scope"])
        self.assertTrue(res_unlisted["weight_threshold_met_under_15pct"])
        self.assertFalse(res_unlisted["exempt_9903_82_03"])
        self.assertEqual(res_unlisted["status"], "INDETERMINATE_UNVERIFIED_ANNEX_IV_SCOPE")
        self.assertIn("UNVERIFIED_SCOPE", res_unlisted["recommended_ch99_reference"])

        # 10. L2 Major: Missing/blank wco_hs6 NEVER fabricates 851822 or false PASS_9903_82_03_SAFE_HARBOR
        res_no_hs_batch = audit_batch_bom_csv("sku,steel_g,non_metal_g\nNO-HS,50,950\n")
        r_no_hs_b = res_no_hs_batch["results"][0]
        self.assertEqual(r_no_hs_b["scope_status"], "UNVERIFIED_SCOPE_WEIGHT_MODEL_ONLY")
        self.assertEqual(r_no_hs_b["status"], "INDETERMINATE_UNVERIFIED_ANNEX_IV_SCOPE")
        self.assertFalse(r_no_hs_b["exempt_9903_82_03"])
        self.assertNotEqual(r_no_hs_b["wco_hs6_reference"], "851822")
        self.assertTrue(any("INVALID_WCO_HS6_INPUT" in w for w in r_no_hs_b["anti_cheat_warnings"]))
        self.assertEqual(res_no_hs_batch["summary"]["unverified_scope_count"], 1)

        res_no_hs_single = audit_single_bom_response({"sku": "NO-HS", "wco_hs6": "", "steel_g": 50, "non_metal_g": 950})
        r_no_hs_s = res_no_hs_single["result"]
        self.assertEqual(r_no_hs_s["scope_status"], "UNVERIFIED_SCOPE_WEIGHT_MODEL_ONLY")
        self.assertEqual(r_no_hs_s["status"], "INDETERMINATE_UNVERIFIED_ANNEX_IV_SCOPE")
        self.assertFalse(r_no_hs_s["exempt_9903_82_03"])
        self.assertNotEqual(r_no_hs_s["wco_hs6_reference"], "851822")
        self.assertTrue(any("INVALID_WCO_HS6_INPUT" in w for w in r_no_hs_s["anti_cheat_warnings"]))

        # 11. L3 v12 P0-1: CBP Russian aluminum smelt/cast exclusion & mandatory origin attestation when aluminum_g > 0
        res_ru_al = calculate_section232_sku(
            sku="AL-RU-5PCT",
            wco_hs6="851822",
            aluminum_g=50,
            non_metal_g=950,
            aluminum_smelt_cast_country="RU",
            non_russian_aluminum_attested=True,  # Explicit RU origin MUST win fail-closed
            customs_value_usd=50.0,
            section232_rate_pct=25.0,
        )
        self.assertFalse(res_ru_al["exempt_9903_82_03"])
        self.assertEqual(res_ru_al["status"], "INELIGIBLE_RUSSIAN_ALUMINUM_EXCLUSION")
        self.assertAlmostEqual(res_ru_al["duty_exposure"]["estimated_232_duty_per_unit_usd"], 12.5, places=2)
        self.assertTrue(any("RUSSIAN_ALUMINUM_EXCLUDED_FROM_9903_82_03" in w for w in res_ru_al["anti_cheat_warnings"]))
        self.assertFalse(res_ru_al["weight_reduction_simulator"]["applicable"])

        res_missing_al = calculate_section232_sku(
            sku="AL-NO-ORIGIN-5PCT",
            wco_hs6="851822",
            aluminum_g=50,
            non_metal_g=950,
            customs_value_usd=50.0,
            section232_rate_pct=25.0,
        )
        self.assertFalse(res_missing_al["exempt_9903_82_03"])
        self.assertEqual(res_missing_al["status"], "INDETERMINATE_ALUMINUM_SMELT_CAST_REQUIRED")
        self.assertIn("ATTEST NON-RUSSIAN ALUMINUM SMELT", res_missing_al["recommended_ch99_reference"])
        self.assertTrue(any("MISSING_ALUMINUM_SMELT_CAST_ORIGIN" in w for w in res_missing_al["anti_cheat_warnings"]))
        self.assertFalse(res_missing_al["weight_reduction_simulator"]["applicable"])

        res_ca_al = calculate_section232_sku(
            sku="AL-CA-5PCT",
            wco_hs6="851822",
            aluminum_g=50,
            non_metal_g=950,
            aluminum_smelt_cast_country="CA",
            customs_value_usd=50.0,
            section232_rate_pct=25.0,
        )
        self.assertTrue(res_ca_al["exempt_9903_82_03"])
        self.assertEqual(res_ca_al["status"], "PASS_9903_82_03_SAFE_HARBOR")
        self.assertEqual(res_ca_al["duty_exposure"]["estimated_232_duty_per_unit_usd"], 0.0)

        # L3 v13 P0-1: Unrecognized aluminum origin text ("UNKNOWN", "N/A", "NA", "TBD") MUST return
        # INDETERMINATE_ALUMINUM_SMELT_CAST_REQUIRED (exempt_9903_82_03=False) when not explicitly attested
        for bogus_origin in ("UNKNOWN", "N/A", "NA", "TBD", "OTHER", "FOOBAR"):
            res_unknown_al = calculate_section232_sku(
                sku=f"AL-BOGUS-{bogus_origin}",
                wco_hs6="851822",
                aluminum_g=50,
                non_metal_g=950,
                aluminum_smelt_cast_country=bogus_origin,
                customs_value_usd=50.0,
                section232_rate_pct=25.0,
            )
            self.assertFalse(res_unknown_al["exempt_9903_82_03"], f"{bogus_origin!r} must NOT pass 9903.82.03")
            self.assertEqual(res_unknown_al["status"], "INDETERMINATE_ALUMINUM_SMELT_CAST_REQUIRED")
            self.assertTrue(
                any("MISSING_ALUMINUM_SMELT_CAST_ORIGIN" in w for w in res_unknown_al["anti_cheat_warnings"])
            )

        res_full_country = calculate_section232_sku(
            sku="AL-CANADA-FULL",
            wco_hs6="851822",
            aluminum_g=50,
            non_metal_g=950,
            aluminum_smelt_cast_country="Canada",
            customs_value_usd=50.0,
            section232_rate_pct=25.0,
        )
        self.assertTrue(res_full_country["exempt_9903_82_03"])
        self.assertEqual(res_full_country["status"], "PASS_9903_82_03_SAFE_HARBOR")

        # Batch CSV alias (smelt_cast_country) + multi-row conflict guard
        res_al_batch = audit_batch_bom_csv(
            "sku,wco_hs6,aluminum_g,non_metal_g,smelt_cast_country,customs_value_usd\n"
            "AL-B-RU,851822,50,950,Russia,40\n"
            "AL-B-NONE,851822,50,950,,40\n"
            "AL-B-US,851822,50,950,US,40\n"
        )
        self.assertEqual(res_al_batch["summary"]["russian_aluminum_excluded_count"], 1)
        self.assertEqual(res_al_batch["summary"]["indeterminate_aluminum_origin_count"], 1)
        self.assertEqual(res_al_batch["summary"]["pass_9903_82_03_count"], 1)

        with self.assertRaises(ValueError):
            audit_batch_bom_csv(
                "sku,wco_hs6,part_name,material_type,weight_g,component_role,aluminum_smelt_cast_country\n"
                "AL-CONF,851822,Frame,aluminum,50,device,US\n"
                "AL-CONF,851822,Shell,plastic,950,device,RU\n"
            )

        # 12. L3 v15 P0-1: Mixed summary + component BOM CSVs and incomplete component CSVs MUST fail closed
        for mixed_or_incomplete_csv in (
            "sku,wco_hs6,steel_g,non_metal_g,material_type,weight_g\nMIX-1,851822,200,800,plastic,800\n",
            "sku,wco_hs6,steel_g,non_metal_g,part_name\nMIX-2,851822,200,800,Shell\n",
            "sku,wco_hs6,material_type\nINC-1,851822,steel\n",
            "sku,wco_hs6,weight_g\nINC-2,851822,500\n",
        ):
            with self.assertRaises(ValueError):
                audit_batch_bom_csv(mixed_or_incomplete_csv)

        # 13. L3 v16 P0-2: Mixed 'components' list + summary weight fields in single-SKU payload MUST fail closed
        mixed_single_payload = {
            "sku": "MIX-SINGLE-1",
            "wco_hs6": "851822",
            "steel_g": 30,
            "non_metal_g": 100,
            "components": [
                {"name": "ABS Shell", "material_type": "plastic", "weight_g": 100, "component_role": "device"}
            ],
        }
        with self.assertRaises(ValueError):
            audit_single_bom_response(mixed_single_payload)

        spec_s232_mix = importlib.util.spec_from_file_location(
            "s232_actor_mixed_single_test",
            REPO_ROOT / "actors" / "section232-bom-mcp" / "main.py",
        )
        mod_s232_mix = importlib.util.module_from_spec(spec_s232_mix)
        assert spec_s232_mix and spec_s232_mix.loader
        spec_s232_mix.loader.exec_module(mod_s232_mix)
        mixed_single_charges = []

        class _MixedSingleSpy:
            async def charge(self, event_name: str, count: int = 1):
                mixed_single_charges.append((event_name, count))
                return None

        with self.assertRaises(ValueError):
            asyncio.run(
                mod_s232_mix.execute_actor_payload(
                    {"mode": "single", **mixed_single_payload},
                    mod_s232_mix.PPEChargeAdapter(apify_actor=_MixedSingleSpy()),
                )
            )
        self.assertEqual(len(mixed_single_charges), 0)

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

        # Verify EU Actor input_schema.json is valid Apify schema JSON with zero forbidden keys
        # and explicitly discloses cloud vs browser IOSS privacy distinction
        eu_schema_path = REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp" / ".actor" / "input_schema.json"
        eu_schema = json.loads(eu_schema_path.read_text(encoding="utf-8"))
        forbidden_schema_keys = {"$schema", "$id", "$defs", "definitions", "additionalProperties", "oneOf", "anyOf", "allOf", "not"}
        def _assert_no_forbidden_keys(obj: object) -> None:
            if isinstance(obj, dict):
                overlap = forbidden_schema_keys.intersection(obj.keys())
                self.assertFalse(overlap, f"Forbidden Apify schema keys found in {eu_schema_path}: {overlap}")
                for v in obj.values():
                    _assert_no_forbidden_keys(v)
            elif isinstance(obj, list):
                for item in obj:
                    _assert_no_forbidden_keys(item)
        _assert_no_forbidden_keys(eu_schema)
        self.assertIn("pseudonymizes IOSS", eu_schema["description"])
        self.assertIn("IM0000000001", eu_schema["description"])
        self.assertIn("offline MIT CLI", eu_schema["description"])
        self.assertIn("IM0000000001", eu_schema["properties"]["items"]["description"])
        self.assertIn("IM0000000001", eu_schema["properties"]["csv_text"]["description"])
        self.assertIn("offline MIT CLI", eu_schema["properties"]["csv_text"]["description"])

        eu_actor_proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp" / "main.py"),
                "--input",
                str(REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp" / "sample_input.json"),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        eu_actor_out = json.loads(eu_actor_proc.stdout)
        self.assertIn("IM0000000001", eu_actor_out["actor_meta"]["ioss_privacy_notice"])
        self.assertIn("offline MIT CLI", eu_actor_out["actor_meta"]["ioss_privacy_notice"])

        # P1-3 & v0.1.2 Store/Registry Metadata: Verify actor.json 'name', output_schema.json,
        # .actor/README.md, Official MCP Registry server.json (io.github.narkco-kang/* + repository), and glama.json
        for slug in ("section232-bom-mcp", "eu2026-uhf-auditor-mcp"):
            actor_dir = REPO_ROOT / "actors" / slug
            actor_json = json.loads((actor_dir / ".actor" / "actor.json").read_text(encoding="utf-8"))
            server_json = json.loads((actor_dir / "server.json").read_text(encoding="utf-8"))
            self.assertEqual(actor_json["name"], slug)
            self.assertEqual(actor_json.get("output"), "./output_schema.json")
            self.assertEqual(actor_json.get("readme"), "./README.md")

            out_schema_path = (actor_dir / ".actor" / actor_json["output"]).resolve()
            readme_path = (actor_dir / ".actor" / actor_json["readme"]).resolve()
            self.assertTrue(out_schema_path.is_file(), f"Missing output_schema.json at {out_schema_path}")
            self.assertTrue(readme_path.is_file(), f"Missing .actor/README.md at {readme_path}")

            out_schema = json.loads(out_schema_path.read_text(encoding="utf-8"))
            _assert_no_forbidden_keys(out_schema)
            self.assertEqual(out_schema.get("actorOutputSchemaVersion"), 1)
            self.assertEqual(out_schema.get("type"), "object")
            audit_prop = out_schema["properties"]["auditReport"]
            self.assertEqual(audit_prop.get("type"), "string")
            self.assertIn("{{links.apiDefaultDatasetUrl}}", audit_prop.get("template", ""))
            out_txt = out_schema_path.read_text(encoding="utf-8")
            self.assertIn("19 CFR § 111.1", out_txt)
            self.assertIn("HQ H350722", out_txt)
            self.assertIn("37 CFR § 11.14", out_txt)

            readme_txt = readme_path.read_text(encoding="utf-8")
            self.assertGreater(len(readme_txt.strip()), 500)
            self.assertIn("19 CFR", readme_txt)
            self.assertIn("37 CFR § 11.14", readme_txt)
            self.assertIn(f"dutybom/{slug}", readme_txt)

            self.assertEqual(server_json["name"], f"io.github.narkco-kang/{slug}")
            self.assertEqual(server_json["version"], "0.1.2")
            self.assertEqual(
                server_json.get("repository"),
                {"url": "https://github.com/narkco-kang/dutybom-cli", "source": "github"},
            )
            self.assertIn(f"dutybom/{slug}", server_json["remotes"][0]["url"])

        glama_path = REPO_ROOT / "glama.json"
        self.assertTrue(glama_path.is_file(), "Missing root glama.json")
        glama_json = json.loads(glama_path.read_text(encoding="utf-8"))
        self.assertEqual(glama_json.get("$schema"), "https://glama.ai/mcp/schemas/server.json")
        self.assertEqual(glama_json.get("maintainers"), ["narkco-kang"])

    def test_p0_duplicate_headers_consignment_boundary_and_actor_modes(self) -> None:
        # 1. P0-2 Backend Section 232: duplicate steel_g (300 and 10) & alias collision (steel_g + steel_weight_g, hs6 + wco_hs6) rejected
        with self.assertRaises(ValueError):
            audit_batch_bom_csv(
                "sku,wco_hs6,steel_g,non_metal_g,steel_g\n"
                "SPK-DUP,851822,300,900,10\n"
            )
        with self.assertRaises(ValueError):
            audit_batch_bom_csv(
                "sku,wco_hs6,steel_g,steel_weight_g,non_metal_g\n"
                "SPK-ALIAS,851822,300,10,900\n"
            )
        with self.assertRaises(ValueError):
            audit_batch_bom_csv(
                "sku,wco_hs6,hs6,steel_g,non_metal_g\n"
                "SPK-HS,851822,732690,10,900\n"
            )

        # 2. P0-2 Backend EU: duplicate headers and alias collisions rejected
        for bad_eu_csv in (
            "order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,unit_value_eur\nO1,S1,610910,CN,1,10,200\n",
            "order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss,ioss_number\nO1,S1,610910,CN,1,10,IM2760000123,IM2760000999\n",
            "order_id,sku,wco_hs6,hs6,origin_country,quantity,unit_value_eur\nO1,S1,610910,620140,CN,1,10\n",
            "order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,pid,gtin\nO1,S1,610910,CN,1,10,111,222\n",
            "order_id,consignment_id,parcel_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\nO1,C1,C2,S1,610910,CN,1,90\n",
        ):
            with self.assertRaises(ValueError, msg=f"Expected ValueError for colliding EU CSV: {bad_eu_csv!r}"):
                audit_eu2026_csv(bad_eu_csv)

        # 2b. L3 v8 P0-2: Section 232 weight aliases (e.g. steel_weight_g=200, non_metal_g=800) MUST canonicalize
        #     to steel_g and produce 20.0% FAIL (identical to steel_g=200, NEVER 0% PASS!)
        res_alias_s232 = audit_batch_bom_csv(
            "sku,wco_hs6,steel_weight_g,non_metal_weight_g,customs_value_usd,section232_rate_pct\n"
            "SPK-ALIAS-20,851822,200,800,50,25\n"
        )
        res_canon_s232 = audit_batch_bom_csv(
            "sku,wco_hs6,steel_g,non_metal_g,customs_value_usd,section232_rate_pct\n"
            "SPK-ALIAS-20,851822,200,800,50,25\n"
        )
        self.assertFalse(res_alias_s232["results"][0]["exempt_9903_82_03"])
        self.assertEqual(res_alias_s232["results"][0]["status"], "FAIL_EXCEEDS_15PCT_THRESHOLD")
        self.assertAlmostEqual(res_alias_s232["results"][0]["metal_weight_ratio_pct"], 20.0, places=4)
        self.assertEqual(res_alias_s232["results"], res_canon_s232["results"])

        # 3. P0-3 Backend EU: two EUR 90 consignments under ONE order_id MUST be assessed as TWO <= EUR 150 consignments (EUR 6 flat duty, NOT EUR 0!)
        split_csv = (
            "order_id,consignment_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,pid,ioss_number\n"
            "ORD-SPLIT,CONS-1,JACKET-1,620140,CN,1,90.00,4006381333931,IM2760000123\n"
            "ORD-SPLIT,CONS-2,JACKET-2,620140,CN,1,90.00,4006381333932,IM2760000123\n"
        )
        res_split = audit_eu2026_csv(split_csv, period_days=7)
        self.assertEqual(res_split["summary"]["consignment_grouping_mode"], "explicit_consignment_id")
        self.assertEqual(res_split["summary"]["total_orders"], 1)
        self.assertEqual(res_split["summary"]["total_consignments"], 2)
        self.assertEqual(res_split["summary"]["low_value_orders_le_150_eur"], 2)
        self.assertEqual(res_split["summary"]["standard_customs_orders_gt_150_eur"], 0)
        self.assertEqual(res_split["summary"]["raw_total_flat_duty_eur"], 6.0)
        self.assertEqual(res_split["summary"]["raw_total_fee_eur"], 10.0)
        self.assertEqual([o["consignment_id"] for o in res_split["orders"]], ["CONS-1", "CONS-2"])
        self.assertTrue(all(o["raw_flat_duty_eur"] == 3.0 for o in res_split["orders"]))

        # Missing consignment_id in a consignment-column CSV MUST fail closed
        with self.assertRaises(ValueError):
            audit_eu2026_csv(
                "order_id,consignment_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\n"
                "ORD-1,CONS-1,S1,620140,CN,1,90.00\n"
                "ORD-1,,S2,620140,CN,1,90.00\n"
            )
        with self.assertRaises(ValueError):
            audit_eu2026_orders(
                [
                    {"order_id": "ORD-1", "consignment_id": "CONS-1", "sku": "S1", "wco_hs6": "620140", "quantity": 1, "unit_value_eur": 90.0},
                    {"order_id": "ORD-1", "sku": "S2", "wco_hs6": "620140", "quantity": 1, "unit_value_eur": 90.0},
                ]
            )

        # Without consignment column, metadata explicitly notes single-consignment-per-order assumption
        no_cons_res = audit_eu2026_csv(
            "order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\n"
            "ORD-SINGLE,S1,620140,CN,1,90.00\n"
        )
        self.assertEqual(no_cons_res["summary"]["consignment_grouping_mode"], "order_id_single_consignment_assumed")

        # 3b. L3 v7 P1-3 & L3 v8 P1-1: Missing/blank order_id or unit_value_eur MUST fail closed
        with self.assertRaises(ValueError):
            audit_eu2026_csv(
                "order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\n"
                ",S1,620140,CN,1,80.00\n"
                ",S2,620140,CN,1,80.00\n"
            )
        with self.assertRaises(ValueError):
            audit_eu2026_orders(
                [
                    {"order_id": "", "sku": "S1", "wco_hs6": "620140", "quantity": 1, "unit_value_eur": 80.0},
                    {"sku": "S2", "wco_hs6": "620140", "quantity": 1, "unit_value_eur": 80.0},
                ]
            )
        with self.assertRaises(ValueError):
            audit_eu2026_csv(
                "order_id,sku,wco_hs6,origin_country,quantity\n"
                "ORD-NO-VAL,S1,620140,CN,1\n"
            )
        with self.assertRaises(ValueError):
            audit_eu2026_csv(
                "order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\n"
                "ORD-BLANK-VAL,S1,620140,CN,1,\n"
            )
        with self.assertRaises(ValueError):
            audit_eu2026_orders(
                [{"order_id": "ORD-NO-VAL", "sku": "S1", "wco_hs6": "620140", "quantity": 1}]
            )
        # L2 Minor: Missing/blank/short wco_hs6 in EU MUST fail closed (never fabricate 610910)
        with self.assertRaises(ValueError):
            audit_eu2026_csv(
                "order_id,sku,origin_country,quantity,unit_value_eur\n"
                "ORD-NO-HS,S1,CN,1,20.00\n"
            )
        with self.assertRaises(ValueError):
            audit_eu2026_csv(
                "order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\n"
                "ORD-BLANK-HS,S1,,CN,1,20.00\n"
            )
        with self.assertRaises(ValueError):
            audit_eu2026_orders(
                [{"order_id": "ORD-NO-HS", "sku": "S1", "wco_hs6": "", "quantity": 1, "unit_value_eur": 20.0}]
            )
        with self.assertRaises(ValueError):
            audit_eu2026_orders(
                [{"order_id": "ORD-SHORT-HS", "sku": "S1", "wco_hs6": "6109", "quantity": 1, "unit_value_eur": 20.0}]
            )

        # 3c. L3 v7 P2: PPEChargeAdapter records requested_count and actual SDK charged_count separately
        class _PartialChargeResult:
            event_charge_limit_reached = True
            charged_count = 1

        class _PartialChargeActor:
            async def charge(self, event_name: str, count: int = 1):
                return _PartialChargeResult()

        for mod_name, rel_path in (
            ("s232_actor_partial_charge", REPO_ROOT / "actors" / "section232-bom-mcp" / "main.py"),
            ("eu_actor_partial_charge", REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp" / "main.py"),
        ):
            spec = importlib.util.spec_from_file_location(mod_name, rel_path)
            mod = importlib.util.module_from_spec(spec)
            assert spec and spec.loader
            spec.loader.exec_module(mod)
            charger = mod.PPEChargeAdapter(apify_actor=_PartialChargeActor())
            entry = asyncio.run(charger.charge("order-audit", count=3))
            self.assertEqual(entry["requested_count"], 3)
            self.assertEqual(entry["charged_count"], 1)
            self.assertEqual(entry["count"], 1)
            self.assertTrue(entry["event_charge_limit_reached"])
            self.assertTrue(charger.charge_limit_reached)

        # 3d. L3 v9 P0-1, P0-5, P0-6, P2: controlled deploy, cross-order consignment grouping,
        #     explicit EU rule_assumptions, and exact apify==4.3.0 pin
        render_yaml = (REPO_ROOT / "render.yaml").read_text(encoding="utf-8")
        self.assertIn("domains:", render_yaml)
        self.assertIn("dutybom.yuemishuma.com", render_yaml)
        self.assertIn("autoDeploy: false", render_yaml)
        self.assertNotIn("autoDeploy: true", render_yaml)
        readme_txt = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("https://dutybom.yuemishuma.com", readme_txt)
        self.assertIn("https://dutybom-web.onrender.com", readme_txt)
        self.assertIn("2026/2152", readme_txt)
        self.assertIn("order_id", readme_txt)
        self.assertIn("consignment_id", readme_txt)
        index_txt = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("https://dutybom.yuemishuma.com", index_txt)
        self.assertIn("dutybom-web.onrender.com", index_txt)
        self.assertIn("2026/2152", index_txt)
        self.assertIn("Do NOT place personal emails or customer names inside", index_txt)

        # P2: Both Actor requirements.txt pin exact apify==4.3.0
        for req_path in (
            REPO_ROOT / "actors" / "section232-bom-mcp" / "requirements.txt",
            REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp" / "requirements.txt",
        ):
            req_txt = req_path.read_text(encoding="utf-8")
            self.assertIn("apify==4.3.0", req_txt)
            self.assertNotIn("apify>=", req_txt)

        # P0-5: Two EUR 100 lines with SAME consignment_id="PARCEL-1" across DIFFERENT order_ids (ORD-A, ORD-B)
        # MUST be assessed as ONE EUR 200 consignment (> EUR 150 standard regime, NOT two EUR 100 consignments!)
        cross_order_parcel_csv = (
            "order_id,consignment_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,pid,ioss_number\n"
            "ORD-A,PARCEL-1,ITEM-A,620140,CN,1,100.00,4006381333931,IM2760000123\n"
            "ORD-B,PARCEL-1,ITEM-B,620140,CN,1,100.00,4006381333932,IM2760000123\n"
        )
        res_parcel = audit_eu2026_csv(cross_order_parcel_csv, period_days=7)
        self.assertEqual(res_parcel["summary"]["total_consignments"], 1)
        self.assertEqual(res_parcel["summary"]["total_orders"], 2)
        self.assertEqual(res_parcel["summary"]["standard_customs_orders_gt_150_eur"], 1)
        self.assertEqual(res_parcel["summary"]["low_value_orders_le_150_eur"], 0)
        self.assertEqual(res_parcel["orders"][0]["consignment_id"], "PARCEL-1")
        self.assertEqual(res_parcel["orders"][0]["order_ids"], ["ORD-A", "ORD-B"])
        self.assertEqual(res_parcel["orders"][0]["intrinsic_value_eur"], 200.0)
        self.assertEqual(res_parcel["orders"][0]["regime"], "STANDARD_EU_CUSTOMS_GT_150_EUR")
        self.assertEqual(res_parcel["orders"][0]["raw_flat_duty_eur"], 0.0)

        # L3 v11 P0: Delegated Regulation (EU) 2026/2152 citation + Commission H1 distinct TARIC anti-false-merge
        self.assertIn("rule_assumptions", res_parcel)
        self.assertIn("flat_duty_eur_3_rule", res_parcel["rule_assumptions"])
        self.assertIn("union_handling_fee_uhf_rule", res_parcel["rule_assumptions"])
        self.assertIn("2026/2152", res_parcel["rule_assumptions"]["union_handling_fee_uhf_rule"]["legal_basis"])
        self.assertEqual(
            res_parcel["rule_assumptions"]["union_handling_fee_uhf_rule"]["uhf_fee_status"],
            "DELEGATED_REG_EU_2026_2152_EFF_2026_11_01",
        )
        self.assertEqual(
            res_parcel["summary"]["uhf_fee_status"],
            "DELEGATED_REG_EU_2026_2152_EFF_2026_11_01",
        )
        eu_server_json = json.loads(
            (REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp" / "server.json").read_text(encoding="utf-8")
        )
        self.assertIn("2026/2152", eu_server_json["description"])

        # Exact European Commission H1 suit example: 3 Chinese-origin suit lines in one <= EUR 150 consignment
        # with 3 distinct 10-digit TARIC codes sharing prefix 620311 MUST stay 3 separate items (EUR 0 savings!),
        # while output STILL exposes strictly 6-digit wco_hs6_reference == "620311"
        for decl_col_hdr, decl_val in (("", ""), (",declaration_type", ",H1")):
            h1_suit_csv = (
                f"order_id,consignment_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,pid,ioss_number{decl_col_hdr}\n"
                f"ORD-SUIT,PARCEL-SUIT,SUIT-A,6203110010,CN,1,40.00,4006381333901,IM2760000123{decl_val}\n"
                f"ORD-SUIT,PARCEL-SUIT,SUIT-B,6203110020,CN,1,40.00,4006381333902,IM2760000123{decl_val}\n"
                f"ORD-SUIT,PARCEL-SUIT,SUIT-C,6203110090,CN,1,40.00,4006381333903,IM2760000123{decl_val}\n"
            )
            res_h1 = audit_eu2026_csv(h1_suit_csv, period_days=7)
            o_h1 = res_h1["orders"][0]
            self.assertEqual(o_h1["raw_customs_lines"], 3)
            self.assertEqual(o_h1["consolidated_customs_lines"], 3)
            self.assertEqual(o_h1["eliminated_redundant_lines"], 0)
            self.assertEqual(o_h1["full_line_consolidation_savings_eur"], 0.0)
            self.assertEqual(o_h1["raw_total_fee_eur"], 15.0)
            self.assertEqual(o_h1["optimized_total_fee_eur"], 15.0)
            self.assertEqual(len(o_h1["consolidation_plan"]), 3)
            self.assertTrue(all(g["wco_hs6_reference"] == "620311" for g in o_h1["consolidation_plan"]))
            self.assertNotIn("6203110010", json.dumps(o_h1))
            self.assertNotIn("6203110020", json.dumps(o_h1))
            self.assertNotIn("6203110090", json.dumps(o_h1))

        # Explicit declaration_type="H1" with only 6-digit codes MUST suppress merging (EUR 0 savings + flag)
        h1_hs6_only_csv = (
            "order_id,declaration_type,sku,wco_hs6,origin_country,quantity,unit_value_eur,pid,ioss_number\n"
            "ORD-H1-6D,H1,SUIT-1,620311,CN,1,40.00,4006381333901,IM2760000123\n"
            "ORD-H1-6D,H1,SUIT-2,620311,CN,1,40.00,4006381333902,IM2760000123\n"
            "ORD-H1-6D,H1,SUIT-3,620311,CN,1,40.00,4006381333903,IM2760000123\n"
        )
        res_h1_6d = audit_eu2026_csv(h1_hs6_only_csv, period_days=7)
        o_h1_6d = res_h1_6d["orders"][0]
        self.assertEqual(o_h1_6d["consolidated_customs_lines"], 3)
        self.assertEqual(o_h1_6d["eliminated_redundant_lines"], 0)
        self.assertEqual(o_h1_6d["full_line_consolidation_savings_eur"], 0.0)
        self.assertIn("HS6_INSUFFICIENT_FOR_H1_MERGING", o_h1_6d["compliance_flags"])
        self.assertEqual(o_h1_6d["declaration_basis"], "H1_TARIC10_INSUFFICIENT_PRECISION_NO_MERGE")

        # Invalid declaration_type MUST fail closed
        with self.assertRaises(ValueError):
            audit_eu2026_orders(
                [
                    {
                        "order_id": "ORD-BAD-DECL",
                        "declaration_type": "H9",
                        "sku": "S1",
                        "wco_hs6": "620311",
                        "quantity": 1,
                        "unit_value_eur": 40.0,
                    }
                ]
            )

        # L3 v12 P0-2: Consignments > EUR 150 MUST reject explicit H7 and default omitted declaration_type to H1
        # (suppressing 6-digit HS6 merging -> 0 merged lines, EUR 0 savings, HS6_INSUFFICIENT_FOR_H1_MERGING)
        with self.assertRaises(ValueError):
            audit_eu2026_orders(
                [
                    {
                        "order_id": "ORD-OVER150-H7",
                        "declaration_type": "H7",
                        "sku": "A",
                        "wco_hs6": "610910",
                        "origin_country": "CN",
                        "quantity": 1,
                        "unit_value_eur": 90.0,
                        "pid": "123",
                        "ioss_number": "IM2760000123",
                    },
                    {
                        "order_id": "ORD-OVER150-H7",
                        "declaration_type": "H7",
                        "sku": "B",
                        "wco_hs6": "610910",
                        "origin_country": "CN",
                        "quantity": 1,
                        "unit_value_eur": 90.0,
                        "pid": "124",
                        "ioss_number": "IM2760000123",
                    },
                ]
            )

        res_over150_omitted = audit_eu2026_orders(
            [
                {
                    "order_id": "ORD-OVER150-OMIT",
                    "sku": "A",
                    "wco_hs6": "610910",
                    "origin_country": "CN",
                    "quantity": 1,
                    "unit_value_eur": 90.0,
                    "pid": "123",
                    "ioss_number": "IM2760000123",
                },
                {
                    "order_id": "ORD-OVER150-OMIT",
                    "sku": "B",
                    "wco_hs6": "610910",
                    "origin_country": "CN",
                    "quantity": 1,
                    "unit_value_eur": 90.0,
                    "pid": "124",
                    "ioss_number": "IM2760000123",
                },
            ]
        )
        o_gt150 = res_over150_omitted["orders"][0]
        self.assertEqual(o_gt150["regime"], "STANDARD_EU_CUSTOMS_GT_150_EUR")
        self.assertEqual(o_gt150["declaration_type"], "H1")
        self.assertEqual(o_gt150["raw_customs_lines"], 2)
        self.assertEqual(o_gt150["consolidated_customs_lines"], 2)
        self.assertEqual(o_gt150["eliminated_redundant_lines"], 0)
        self.assertEqual(o_gt150["full_line_consolidation_savings_eur"], 0.0)
        self.assertIn("HS6_INSUFFICIENT_FOR_H1_MERGING", o_gt150["compliance_flags"])

        # L3 v13 P0-2: Omitted declaration_type MUST default to H1 across ALL consignments (including <= EUR 150);
        # two matching 6-digit 610910 lines in a EUR 20 consignment yield 0 merged lines & EUR 0 savings when omitted,
        # whereas explicit declaration_type="H7" merges them for EUR 5.00 savings!
        low_val_base = [
            {
                "order_id": "ORD-20EUR",
                "sku": "T1",
                "wco_hs6": "610910",
                "origin_country": "CN",
                "quantity": 1,
                "unit_value_eur": 10.0,
                "pid": "123",
                "ioss_number": "IM2760000123",
            },
            {
                "order_id": "ORD-20EUR",
                "sku": "T2",
                "wco_hs6": "610910",
                "origin_country": "CN",
                "quantity": 1,
                "unit_value_eur": 10.0,
                "pid": "124",
                "ioss_number": "IM2760000123",
            },
        ]
        res_omitted_low = audit_eu2026_orders(low_val_base)
        o_omit_low = res_omitted_low["orders"][0]
        self.assertEqual(o_omit_low["declaration_type"], "H1")
        self.assertEqual(o_omit_low["consolidated_customs_lines"], 2)
        self.assertEqual(o_omit_low["eliminated_redundant_lines"], 0)
        self.assertEqual(o_omit_low["full_line_consolidation_savings_eur"], 0.0)
        self.assertIn("HS6_INSUFFICIENT_FOR_H1_MERGING", o_omit_low["compliance_flags"])

        res_explicit_h7 = audit_eu2026_orders([{**x, "declaration_type": "H7"} for x in low_val_base])
        o_exp_h7 = res_explicit_h7["orders"][0]
        self.assertEqual(o_exp_h7["declaration_type"], "H7")
        self.assertEqual(o_exp_h7["consolidated_customs_lines"], 1)
        self.assertEqual(o_exp_h7["eliminated_redundant_lines"], 1)
        self.assertEqual(o_exp_h7["full_line_consolidation_savings_eur"], 5.0)

        # L3 v16 P0-1: Uniform EUR 2.00/item UHF strictly per Delegated Regulation (EU) 2026/2152 Article 1
        # (NO EUR 0.50 customs warehouse exception anywhere in product code/docs; uhf_regime rejected with 0 PPE charges)
        self.assertEqual(res_explicit_h7["summary"]["uhf_rate_eur_per_item"], 2.0)
        for rel_check in (
            "README.md",
            "web/index.html",
            "web/app.py",
            "cli/dutybom_cli.py",
            "dutybom_core/eu2026_uhf_engine.py",
            "actors/eu2026-uhf-auditor-mcp/main.py",
            "actors/eu2026-uhf-auditor-mcp/.actor/input_schema.json",
            "actors/eu2026-uhf-auditor-mcp/server.json",
        ):
            txt = (REPO_ROOT / rel_check).read_text(encoding="utf-8")
            self.assertNotIn("customs_warehouse_050eur", txt, f"Unsupported 0.50 regime found in {rel_check}")
            self.assertNotIn("0.50", txt, f"Unsupported 0.50 rate claim found in {rel_check}")

        # Verify EU Actor rejects unsupported uhf_regime with 0 PPE charges
        spec_eu_reg = importlib.util.spec_from_file_location(
            "eu_actor_uhf_regime_test",
            REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp" / "main.py",
        )
        mod_eu_reg = importlib.util.module_from_spec(spec_eu_reg)
        assert spec_eu_reg and spec_eu_reg.loader
        spec_eu_reg.loader.exec_module(mod_eu_reg)

        bad_regime_charges = []

        class _BadRegimeSpy:
            async def charge(self, event_name: str, count: int = 1):
                bad_regime_charges.append((event_name, count))
                return None

        with self.assertRaises(ValueError):
            asyncio.run(
                mod_eu_reg.execute_actor_payload(
                    {
                        "mode": "orders_json",
                        "uhf_regime": "customs_warehouse_050eur",
                        "items": [{**x, "declaration_type": "H7"} for x in low_val_base],
                    },
                    mod_eu_reg.PPEChargeAdapter(apify_actor=_BadRegimeSpy()),
                )
            )
        self.assertEqual(len(bad_regime_charges), 0)

        # L3 v16 P1: Validation ValueError messages MUST NOT echo user order_id / raw input strings into cloud logs
        secret_ioss_in_oid = "IM2760000123"
        with self.assertRaises(ValueError) as ctx_missing_cid:
            audit_eu2026_orders(
                [
                    {
                        "order_id": secret_ioss_in_oid,
                        "consignment_id": "CONS-OK",
                        "declaration_type": "H7",
                        "sku": "S1",
                        "wco_hs6": "610910",
                        "origin_country": "CN",
                        "quantity": 1,
                        "unit_value_eur": 20.0,
                        "ioss_number": secret_ioss_in_oid,
                    },
                    {
                        "order_id": secret_ioss_in_oid,
                        "consignment_id": "",
                        "declaration_type": "H7",
                        "sku": "S2",
                        "wco_hs6": "610910",
                        "origin_country": "CN",
                        "quantity": 1,
                        "unit_value_eur": 20.0,
                        "ioss_number": secret_ioss_in_oid,
                    },
                ]
            )
        self.assertNotIn(secret_ioss_in_oid, str(ctx_missing_cid.exception))

        # L3 v16 P2: Public EU sample fixtures use explicitly synthetic IM0000000999 (NOT IM2760000123)
        for fixture_rel in (
            "samples/sample_eu_orders.csv",
            "actors/eu2026-uhf-auditor-mcp/sample_input.json",
        ):
            ftxt = (REPO_ROOT / fixture_rel).read_text(encoding="utf-8")
            self.assertIn("IM0000000999", ftxt)
            self.assertNotIn("IM2760000123", ftxt)

        # L3 v13 P1: EU Actor & engine MUST fail closed (0 PPE charges, never written to report/Dataset)
        # when raw IOSS appears in sku, order_id, consignment_id, or pid
        ioss_leak_charges = []

        class _IossLeakSpy:
            async def charge(self, event_name: str, count: int = 1):
                ioss_leak_charges.append((event_name, count))
                return None

        for leak_item in (
            {
                "order_id": "ORD-LEAK-SKU",
                "declaration_type": "H7",
                "sku": "IM2760000123",
                "wco_hs6": "610910",
                "origin_country": "CN",
                "quantity": 1,
                "unit_value_eur": 20.0,
                "pid": "123",
                "ioss_number": "IM2760000123",
            },
            {
                "order_id": "ORD-LEAK-MALFORMED",
                "declaration_type": "H7",
                "sku": "SKU-BAD-SECRET-IOSS",
                "wco_hs6": "610910",
                "origin_country": "CN",
                "quantity": 1,
                "unit_value_eur": 20.0,
                "pid": "123",
                "ioss_number": "BAD-SECRET-IOSS",
            },
            # L3 v14 P0-1: Raw IOSS in origin_country or invalid/missing origin_country MUST fail closed (0 PPE charges)
            {
                "order_id": "ORD-LEAK-ORIGIN",
                "declaration_type": "H7",
                "sku": "S1",
                "wco_hs6": "610910",
                "origin_country": "IM2760000123",
                "quantity": 1,
                "unit_value_eur": 20.0,
                "pid": "123",
                "ioss_number": "IM2760000123",
            },
            {
                "order_id": "ORD-BAD-ORIGIN",
                "declaration_type": "H7",
                "sku": "S1",
                "wco_hs6": "610910",
                "origin_country": "CHINA_INVALID",
                "quantity": 1,
                "unit_value_eur": 20.0,
                "pid": "123",
                "ioss_number": "IM2760000123",
            },
            {
                "order_id": "ORD-EMPTY-ORIGIN",
                "declaration_type": "H7",
                "sku": "S1",
                "wco_hs6": "610910",
                "origin_country": "",
                "quantity": 1,
                "unit_value_eur": 20.0,
                "pid": "123",
                "ioss_number": "IM2760000123",
            },
        ):
            with self.assertRaises(ValueError):
                asyncio.run(
                    mod_eu_reg.execute_actor_payload(
                        {"mode": "orders_json", "items": [leak_item]},
                        mod_eu_reg.PPEChargeAdapter(apify_actor=_IossLeakSpy()),
                    )
                )
        self.assertEqual(len(ioss_leak_charges), 0)

        # L3 v14 P0-2: Populated Section 232 CSV row with blank SKU and header-only 0-row CSVs (S232 & EU)
        # MUST raise ValueError fail-closed with ZERO Actor PPE charges
        spec_s232_empty = importlib.util.spec_from_file_location(
            "s232_actor_empty_batch_test",
            REPO_ROOT / "actors" / "section232-bom-mcp" / "main.py",
        )
        mod_s232_empty = importlib.util.module_from_spec(spec_s232_empty)
        assert spec_s232_empty and spec_s232_empty.loader
        spec_s232_empty.loader.exec_module(mod_s232_empty)

        s232_empty_charges = []

        class _S232EmptySpy:
            async def charge(self, event_name: str, count: int = 1):
                s232_empty_charges.append((event_name, count))
                return None

        for bad_s232_csv in (
            "sku,wco_hs6,steel_g,non_metal_g\n,851822,500,500\n",
            "sku,wco_hs6,part_name,material_type,weight_g,component_role\n,851822,Frame,steel,500,device\n",
            "sku,wco_hs6,steel_g,non_metal_g\n",
            "sku,wco_hs6,steel_g,non_metal_g\n,,,\n",
        ):
            with self.assertRaises(ValueError):
                audit_batch_bom_csv(bad_s232_csv)
            with self.assertRaises(ValueError):
                asyncio.run(
                    mod_s232_empty.execute_actor_payload(
                        {"mode": "batch_csv", "csv_text": bad_s232_csv},
                        mod_s232_empty.PPEChargeAdapter(apify_actor=_S232EmptySpy()),
                    )
                )
        self.assertEqual(len(s232_empty_charges), 0)

        eu_header_only_csv = "order_id,declaration_type,sku,wco_hs6,origin_country,quantity,unit_value_eur\n"
        with self.assertRaises(ValueError):
            audit_eu2026_csv(eu_header_only_csv)
        with self.assertRaises(ValueError):
            asyncio.run(
                mod_eu_reg.execute_actor_payload(
                    {"mode": "batch_csv", "csv_text": eu_header_only_csv},
                    mod_eu_reg.PPEChargeAdapter(apify_actor=_IossLeakSpy()),
                )
            )
        self.assertEqual(len(ioss_leak_charges), 0)

        # L3 v20 P0: Strict RFC-4180 quoting & exact row-width enforcement in BOTH backend CSV parsers
        # (unquoted 1,000, short rows, stray quotes, unclosed EOF quotes MUST fail closed with 0 PPE charges)
        for bad_s232_malformed in (
            "sku,wco_hs6,non_metal_g,steel_g\nSPK-1000,851822,900,1,000\n",
            "sku,wco_hs6,non_metal_g,steel_g\nSPK-SHORT,851822,900\n",
            'sku,wco_hs6,non_metal_g,steel_g\nSPK-"STRAY",851822,900,10\n',
            'sku,wco_hs6,non_metal_g,steel_g\n"SPK-UNCLOSED,851822,900,10\n',
        ):
            with self.assertRaises(ValueError):
                audit_batch_bom_csv(bad_s232_malformed)
            with self.assertRaises(ValueError):
                asyncio.run(
                    mod_s232_empty.execute_actor_payload(
                        {"mode": "batch_csv", "csv_text": bad_s232_malformed},
                        mod_s232_empty.PPEChargeAdapter(apify_actor=_S232EmptySpy()),
                    )
                )
        self.assertEqual(len(s232_empty_charges), 0)

        for bad_eu_malformed in (
            "order_id,declaration_type,sku,wco_hs6,origin_country,quantity,unit_value_eur\n"
            "ORD-1000,H7,S1,610910,CN,1,1,000\n",
            "order_id,declaration_type,sku,wco_hs6,origin_country,quantity,unit_value_eur\n"
            "ORD-SHORT,H7,S1,610910,CN,1\n",
            "order_id,declaration_type,sku,wco_hs6,origin_country,quantity,unit_value_eur\n"
            'ORD-IM2760000123,H7,S1"BAD,610910,CN,1,20.00\n',
            "order_id,declaration_type,sku,wco_hs6,origin_country,quantity,unit_value_eur\n"
            '"ORD-IM2760000123,H7,S1,610910,CN,1,20.00\n',
        ):
            with self.assertRaises(ValueError) as ctx_eu_m:
                audit_eu2026_csv(bad_eu_malformed)
            self.assertNotIn("IM2760000123", str(ctx_eu_m.exception))
            with self.assertRaises(ValueError):
                asyncio.run(
                    mod_eu_reg.execute_actor_payload(
                        {"mode": "batch_csv", "csv_text": bad_eu_malformed},
                        mod_eu_reg.PPEChargeAdapter(apify_actor=_IossLeakSpy()),
                    )
                )
        self.assertEqual(len(ioss_leak_charges), 0)

        # L3 v21 P0-2: Unknown parcel/consignment/shipment boundary keys MUST fail closed in BOTH CSV & JSON
        # (0 PPE charges), while unrelated fields like shipping_eur still pass cleanly
        for unknown_key in ("shipment_number", "parcel_no", "tracking_number", "waybill", "package_id"):
            bad_boundary_csv = (
                f"order_id,{unknown_key},declaration_type,sku,wco_hs6,origin_country,quantity,unit_value_eur\n"
                f"ORD-1,P1,H7,S1,610910,CN,1,20.00\n"
                f"ORD-1,P2,H7,S2,610910,CN,1,20.00\n"
            )
            with self.assertRaises(ValueError):
                audit_eu2026_csv(bad_boundary_csv)
            bad_boundary_items = [
                {
                    "order_id": "ORD-1",
                    unknown_key: "P1",
                    "declaration_type": "H7",
                    "sku": "S1",
                    "wco_hs6": "610910",
                    "origin_country": "CN",
                    "quantity": 1,
                    "unit_value_eur": 20.0,
                }
            ]
            with self.assertRaises(ValueError):
                asyncio.run(
                    mod_eu_reg.execute_actor_payload(
                        {"mode": "orders_json", "items": bad_boundary_items},
                        mod_eu_reg.PPEChargeAdapter(apify_actor=_IossLeakSpy()),
                    )
                )
        self.assertEqual(len(ioss_leak_charges), 0)

        # Non-boundary field shipping_eur MUST NOT false-positive
        ok_shipping = audit_eu2026_orders(
            [
                {
                    "order_id": "ORD-SHIP-OK",
                    "declaration_type": "H7",
                    "sku": "S1",
                    "wco_hs6": "610910",
                    "origin_country": "CN",
                    "quantity": 1,
                    "unit_value_eur": 20.0,
                    "shipping_eur": 4.50,
                }
            ]
        )
        self.assertEqual(ok_shipping["summary"]["total_orders"], 1)

        # L3 v21 P0-3: Malformed/annotated HS/TARIC codes MUST fail closed in EU engine & Actor (0 PPE charges),
        # while clean formatted codes (dots, hyphens, spaces) still work and merge identically under H1
        for bad_eu_hs in ("6109100010 / classification pending", "8504.40 (TBD)", "610910?"):
            bad_hs_items = [
                {
                    "order_id": "ORD-BAD-HS",
                    "declaration_type": "H1",
                    "sku": "S1",
                    "wco_hs6": bad_eu_hs,
                    "origin_country": "CN",
                    "quantity": 1,
                    "unit_value_eur": 20.0,
                }
            ]
            with self.assertRaises(ValueError) as ctx_bad_hs:
                asyncio.run(
                    mod_eu_reg.execute_actor_payload(
                        {"mode": "orders_json", "items": bad_hs_items},
                        mod_eu_reg.PPEChargeAdapter(apify_actor=_IossLeakSpy()),
                    )
                )
            self.assertNotIn("classification pending", str(ctx_bad_hs.exception))
        self.assertEqual(len(ioss_leak_charges), 0)

        formatted_h1 = audit_eu2026_orders(
            [
                {
                    "order_id": "ORD-FMT-H1",
                    "declaration_type": "H1",
                    "sku": "S1",
                    "wco_hs6": "6109.10.00.10",
                    "origin_country": "CN",
                    "quantity": 1,
                    "unit_value_eur": 20.0,
                },
                {
                    "order_id": "ORD-FMT-H1",
                    "declaration_type": "H1",
                    "sku": "S2",
                    "wco_hs6": "6109-10-00-10",
                    "origin_country": "CN",
                    "quantity": 1,
                    "unit_value_eur": 20.0,
                },
                {
                    "order_id": "ORD-FMT-H1",
                    "declaration_type": "H1",
                    "sku": "S3",
                    "wco_hs6": "6109 10 00 10",
                    "origin_country": "CN",
                    "quantity": 1,
                    "unit_value_eur": 20.0,
                },
            ]
        )
        self.assertEqual(formatted_h1["orders"][0]["consolidated_customs_lines"], 1)
        self.assertEqual(formatted_h1["orders"][0]["eliminated_redundant_lines"], 2)

        # L3 v21 P0-1: Oversized Apify Dataset payload (> MAX_DATASET_ITEM_BYTES = 8 MiB) MUST fail BEFORE charging
        # in BOTH Section 232 and EU 2026 Actors (0 PPE charges, never pushed to Dataset)
        for mod_obj, payload_obj, spy_list in (
            (
                mod_s232_empty,
                {"mode": "single", "sku": "BIG-S232", "wco_hs6": "851822", "steel_g": 10, "non_metal_g": 90},
                s232_empty_charges,
            ),
            (
                mod_eu_reg,
                {
                    "mode": "orders_json",
                    "items": [
                        {
                            "order_id": "BIG-EU-1",
                            "declaration_type": "H7",
                            "sku": "S1",
                            "wco_hs6": "610910",
                            "origin_country": "CN",
                            "quantity": 1,
                            "unit_value_eur": 20.0,
                        }
                    ],
                },
                ioss_leak_charges,
            ),
        ):
            self.assertEqual(mod_obj.MAX_DATASET_ITEM_BYTES, 8 * 1024 * 1024)
            orig_limit = mod_obj.MAX_DATASET_ITEM_BYTES
            charges_before = len(spy_list)
            try:
                mod_obj.MAX_DATASET_ITEM_BYTES = 1024  # Force oversized condition cleanly & fast
                with self.assertRaises(ValueError) as ctx_big:
                    asyncio.run(
                        mod_obj.execute_actor_payload(
                            payload_obj,
                            mod_obj.PPEChargeAdapter(
                                apify_actor=_S232EmptySpy() if mod_obj is mod_s232_empty else _IossLeakSpy()
                            ),
                        )
                    )
                self.assertIn("8 MiB", str(ctx_big.exception))
                self.assertEqual(len(spy_list), charges_before)
            finally:
                mod_obj.MAX_DATASET_ITEM_BYTES = orig_limit

        # L3 v15 P0-2: Oversized 11-digit code MUST fail closed (never treated as valid TARIC10 for H1 merge!)
        oversized_code_items = [
            {
                "order_id": "ORD-11DIG",
                "declaration_type": "H1",
                "sku": "S1",
                "wco_hs6": "62031100101",
                "origin_country": "CN",
                "quantity": 1,
                "unit_value_eur": 30.0,
                "pid": "123",
                "ioss_number": "IM2760000123",
            },
            {
                "order_id": "ORD-11DIG",
                "declaration_type": "H1",
                "sku": "S2",
                "wco_hs6": "62031100101",
                "origin_country": "CN",
                "quantity": 1,
                "unit_value_eur": 30.0,
                "pid": "124",
                "ioss_number": "IM2760000123",
            },
        ]
        with self.assertRaises(ValueError):
            audit_eu2026_orders(oversized_code_items)

        # L3 v15 P0-3: Conflicting JSON aliases (ioss + ioss_number, wco_hs6 + hs6, pid + ean, consignment_id + parcel_id)
        # MUST fail closed BEFORE PPE billing (0 charges, 0 Dataset writes)
        for alias_conflict_item in (
            {
                "order_id": "ORD-IOSS-ALIAS",
                "declaration_type": "H7",
                "sku": "MALFORMED-SHADOW",
                "wco_hs6": "610910",
                "origin_country": "CN",
                "quantity": 1,
                "unit_value_eur": 20.0,
                "ioss_number": "IM2760000123",
                "ioss": "MALFORMED-SHADOW",
            },
            {
                "order_id": "ORD-HS-ALIAS",
                "declaration_type": "H7",
                "sku": "S1",
                "wco_hs6": "610910",
                "hs6": "620311",
                "origin_country": "CN",
                "quantity": 1,
                "unit_value_eur": 20.0,
            },
            {
                "order_id": "ORD-PID-ALIAS",
                "declaration_type": "H7",
                "sku": "S1",
                "wco_hs6": "610910",
                "origin_country": "CN",
                "quantity": 1,
                "unit_value_eur": 20.0,
                "pid": "111",
                "ean": "222",
            },
            {
                "order_id": "ORD-CID-ALIAS",
                "declaration_type": "H7",
                "consignment_id": "C1",
                "parcel_id": "",
                "sku": "S1",
                "wco_hs6": "610910",
                "origin_country": "CN",
                "quantity": 1,
                "unit_value_eur": 20.0,
            },
        ):
            with self.assertRaises(ValueError):
                asyncio.run(
                    mod_eu_reg.execute_actor_payload(
                        {"mode": "orders_json", "items": [alias_conflict_item]},
                        mod_eu_reg.PPEChargeAdapter(apify_actor=_IossLeakSpy()),
                    )
                )
        self.assertEqual(len(ioss_leak_charges), 0)

        # L3 v12 P2 & L3 v16 P0-1: EU input_schema.json clearly distinguishes Apify Cloud Run Input vs Dataset Output
        # and does NOT expose unsupported uhf_regime / EUR 0.50 option
        eu_schema_obj = json.loads(
            (REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp" / ".actor" / "input_schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertNotIn("uhf_regime", eu_schema_obj["properties"])
        self.assertIn("Apify Cloud Run Input", eu_schema_obj["description"])
        self.assertIn("Apify Run Dataset Output", eu_schema_obj["description"])
        self.assertIn("even if a user copies a barcode/PID into sku", eu_schema_obj["description"])
        self.assertIn("even if a user duplicates a barcode/PID inside sku", eu_schema_obj["properties"]["items"]["description"])
        self.assertIn("even if a user duplicates a barcode/PID inside sku", eu_schema_obj["properties"]["csv_text"]["description"])

        s232_schema_obj = json.loads(
            (REPO_ROOT / "actors" / "section232-bom-mcp" / ".actor" / "input_schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertIn("aluminum_smelt_cast_country", s232_schema_obj["properties"])
        self.assertIn("non_russian_aluminum_attested", s232_schema_obj["properties"])
        # L3 v21 P1-1 & P0-1: Section 232 Actor input_schema discloses cloud Run Input, Dataset output, <= 8 MiB limit & offline CLI
        self.assertIn("8 MiB", s232_schema_obj["description"])
        self.assertIn("Apify Cloud", s232_schema_obj["description"])
        self.assertIn("offline MIT CLI", s232_schema_obj["description"])
        self.assertIn("Apify Cloud Run Input", s232_schema_obj["properties"]["product_name"]["description"])
        self.assertIn("Apify Cloud Run Input", s232_schema_obj["properties"]["csv_text"]["description"])
        self.assertIn("8 MiB", s232_schema_obj["properties"]["csv_text"]["description"])
        self.assertIn("offline MIT CLI", s232_schema_obj["properties"]["csv_text"]["description"])
        self.assertIn("8 MiB", eu_schema_obj["description"])

        # 4. P1-2: Unknown mode ("typo") in BOTH Apify Actors MUST raise ValueError with ZERO PPE charges
        for mod_name, rel_path, payload in (
            (
                "s232_actor_mode_test",
                REPO_ROOT / "actors" / "section232-bom-mcp" / "main.py",
                {"mode": "typo", "sku": "TEST", "wco_hs6": "851822", "steel_g": 10, "non_metal_g": 90},
            ),
            (
                "eu_actor_mode_test",
                REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp" / "main.py",
                {
                    "mode": "typo",
                    "period_days": 7,
                    "items": [{"order_id": "O1", "sku": "S1", "wco_hs6": "610910", "quantity": 1, "unit_value_eur": 20}],
                },
            ),
        ):
            spec = importlib.util.spec_from_file_location(mod_name, rel_path)
            mod = importlib.util.module_from_spec(spec)
            assert spec and spec.loader
            spec.loader.exec_module(mod)

            charge_calls = []

            class _SpyActor:
                async def charge(self, event_name: str, count: int = 1):
                    charge_calls.append((event_name, count))
                    return None

            charger = mod.PPEChargeAdapter(apify_actor=_SpyActor())
            with self.assertRaises(ValueError):
                asyncio.run(mod.execute_actor_payload(payload, charger))
            self.assertEqual(len(charge_calls), 0, f"Unknown mode charged PPE in {rel_path}")
            self.assertEqual(len(charger.ledger), 0, f"Unknown mode recorded ledger entry in {rel_path}")

        cit_sql = build_bigquery_citation_tree_sql("US-RE48123-E1")["standard_sql"]
        self.assertIn("37 CFR § 11.14", cit_sql)
        self.assertIn("19 CFR § 111.1", cit_sql)

        # Verify PPEChargeAdapter handles BOTH partial-charge (charged_count=1 -> delivers report + warns)
        # AND zero-charge budget cap (charged_count=0 -> withholds paid report, returns CHARGE_LIMIT_REACHED_UNPAID)
        class _PartialLimitResult:
            event_charge_limit_reached = True
            charged_count = 1

        class _PartialLimitActor:
            async def charge(self, event_name: str, count: int = 1):
                return _PartialLimitResult()

        class _ZeroChargeLimitResult:
            event_charge_limit_reached = True
            charged_count = 0

        class _ZeroChargeLimitActor:
            async def charge(self, event_name: str, count: int = 1):
                return _ZeroChargeLimitResult()

        for mod_name, rel_path, sample_payload, paid_key in (
            (
                "s232_actor_ppe_limit_test",
                REPO_ROOT / "actors" / "section232-bom-mcp" / "main.py",
                {"mode": "single", "sku": "PPE-TEST", "wco_hs6": "851822", "steel_g": 10, "non_metal_g": 90},
                "result",
            ),
            (
                "eu_actor_ppe_limit_test",
                REPO_ROOT / "actors" / "eu2026-uhf-auditor-mcp" / "main.py",
                {
                    "mode": "orders_json",
                    "items": [
                        {
                            "order_id": "PPE-EU-1",
                            "declaration_type": "H7",
                            "sku": "S1",
                            "wco_hs6": "610910",
                            "origin_country": "CN",
                            "quantity": 1,
                            "unit_value_eur": 20.0,
                        }
                    ],
                },
                "orders",
            ),
        ):
            spec = importlib.util.spec_from_file_location(mod_name, rel_path)
            mod = importlib.util.module_from_spec(spec)
            assert spec and spec.loader
            spec.loader.exec_module(mod)

            # Case A: partial charge (charged_count=1) with limit reached -> delivers paid report + warns
            charger_partial = mod.PPEChargeAdapter(apify_actor=_PartialLimitActor())
            out_partial = asyncio.run(mod.execute_actor_payload(sample_payload, charger_partial))
            self.assertTrue(charger_partial.charge_limit_reached)
            self.assertTrue(out_partial["actor_meta"]["ppe_charge_limit_reached"])
            self.assertTrue(out_partial["actor_meta"]["ppe_charges"][0]["event_charge_limit_reached"])
            self.assertIn(paid_key, out_partial)

            # Case B: zero charge (charged_count=0) with limit reached -> withholds paid report!
            charger_zero = mod.PPEChargeAdapter(apify_actor=_ZeroChargeLimitActor())
            out_zero = asyncio.run(mod.execute_actor_payload(sample_payload, charger_zero))
            self.assertTrue(charger_zero.charge_limit_reached)
            self.assertEqual(out_zero.get("status"), "CHARGE_LIMIT_REACHED_UNPAID")
            self.assertNotIn(paid_key, out_zero)
            self.assertNotIn("audit_csv", out_zero)
            self.assertIn("compliance", out_zero)
            self.assertTrue(out_zero["actor_meta"]["ppe_charge_limit_reached"])
            self.assertEqual(out_zero["actor_meta"]["ppe_charges"][0]["charged_count"], 0)

    def test_p0_eu_ioss_pseudonymization_backend_equivalence(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary not available for browser script pseudonymization equivalence test")

        html = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        start = html.index("<script>") + len("<script>")
        end = html.rindex("</script>")
        script_src = html[start:end]

        raw_csv = (
            "order_id,sku,product_name,wco_hs6,origin_country,quantity,unit_value_eur,pid,ioss_number\n"
            "EU-VALID,T1,Cotton Tee S,610910,CN,1,18.00,4006381333931,IM2760000123\n"
            "EU-VALID,T2,Cotton Tee M,610910,CN,1,18.00,4006381333932,im2760000123\n"
            "EU-CONFLICT,C1,Cable A,854442,CN,1,15.00,4006381333933,IM2760000123\n"
            "EU-CONFLICT,C2,Cable B,854442,CN,1,15.00,4006381333934,IM2760000999\n"
            "EU-INVALID,I1,Case A,392690,CN,1,12.00,4006381333935,BAD-SECRET-IOSS\n"
            "EU-MISSING,M1,Case B,392690,CN,1,12.00,,   \n"
            "EU-OVER150,H1,Monitor,851822,CN,1,180.00,4006381333936,IM2760000999\n"
        )

        node_script = r"""
const vm = require('vm');
const stubEl = () => ({
  checked: false,
  disabled: false,
  value: '',
  innerHTML: '',
  style: { display: '' },
  classList: { add() {}, remove() {}, toggle() {} },
  addEventListener() {},
  scrollIntoView() {},
});
const els = { clickwrapCheck: stubEl(), clickwrapBanner: stubEl() };
const sandbox = {
  document: { getElementById(id) { return els[id] || null; }, querySelectorAll() { return []; } },
  localStorage: { getItem() { return null; }, setItem() {} },
  window: { open() {} },
  alert() {},
  console, Date, Set, Object, String, Number, JSON, Array, RegExp, Boolean,
};
vm.createContext(sandbox);
vm.runInContext(process.env.DUTYBOM_SCRIPT_SRC, sandbox);
const out = sandbox.stripUnusedCsvColumns(
  process.env.RAW_EU_CSV,
  vm.runInContext('EU_ALLOWED_CSV_COLS', sandbox),
  { pseudonymizeIoss: true, canonicalAliasMap: vm.runInContext('EU_HEADER_ALIAS_MAP', sandbox) }
);
if (out.malformed || out.noAllowedColumns) {
  console.error('Unexpected block:', out);
  process.exit(1);
}
process.stdout.write(out.csv);
"""
        env = dict(os.environ)
        env["DUTYBOM_SCRIPT_SRC"] = script_src
        env["RAW_EU_CSV"] = raw_csv
        proc = subprocess.run([node_bin, "-e", node_script], capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 0, f"Node pseudonymizer failed: {proc.stderr}")
        pseudo_csv = proc.stdout

        for secret in ("IM2760000123", "im2760000123", "IM2760000999", "BAD-SECRET-IOSS", "Cotton Tee S", "product_name"):
            self.assertNotIn(secret, pseudo_csv)
        self.assertIn("IM0000000001", pseudo_csv)
        self.assertIn("IM0000000002", pseudo_csv)
        self.assertIn("INVALID_IOSS_REDACTED", pseudo_csv)

        res_raw = audit_eu2026_csv(raw_csv, period_days=7)
        res_pseudo = audit_eu2026_csv(pseudo_csv, period_days=7)

        self.assertEqual(res_pseudo["summary"], res_raw["summary"])
        self.assertEqual(res_pseudo["orders"], res_raw["orders"])
        self.assertEqual(res_pseudo["audit_csv"], res_raw["audit_csv"])
        self.assertEqual(res_pseudo["reproducibility"]["output_sha256"], res_raw["reproducibility"]["output_sha256"])

        orders_by_id = {o["order_id"]: o for o in res_pseudo["orders"]}
        self.assertEqual(orders_by_id["EU-VALID"]["ioss_status"], "VALID")
        self.assertEqual(orders_by_id["EU-CONFLICT"]["ioss_status"], "CONFLICTING_IOSS")
        self.assertEqual(orders_by_id["EU-INVALID"]["ioss_status"], "INVALID_IOSS_FORMAT")
        self.assertEqual(orders_by_id["EU-MISSING"]["ioss_status"], "MISSING_IOSS")
        self.assertEqual(orders_by_id["EU-OVER150"]["ioss_status"], "VALID")
        self.assertEqual(res_pseudo["summary"]["orders_with_missing_or_invalid_ioss"], 3)

    def test_p2_web_checkout_consent_and_csv_stripper_behavior(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary not available for browser script behavioral test")

        html = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        start = html.index("<script>") + len("<script>")
        end = html.rindex("</script>")
        script_src = html[start:end]

        harness = r"""
const vm = require('vm');
const assert = require('assert');
const scriptSrc = process.env.DUTYBOM_SCRIPT_SRC;

function makeEl(id, extra = {}) {
  const listeners = {};
  return Object.assign({
    id,
    checked: false,
    disabled: false,
    value: '',
    textContent: '',
    innerHTML: '',
    style: { display: '' },
    classList: {
      _set: new Set(),
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); },
      toggle(c, f) { if (f) this._set.add(c); else this._set.delete(c); },
      contains(c) { return this._set.has(c); }
    },
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    dispatch(ev) { (listeners[ev] || []).forEach(fn => fn()); },
    scrollIntoView() {}
  }, extra);
}

const elements = {
  clickwrapCheck: makeEl('clickwrapCheck'),
  clickwrapBanner: makeEl('clickwrapBanner'),
  checkoutConsentCheck: makeEl('checkoutConsentCheck'),
  checkoutConsentBox: makeEl('checkoutConsentBox'),
  checkoutPreviewBox: makeEl('checkoutPreviewBox'),
  s_sku: makeEl('s_sku', { value: 'SPKR-MINI-2026' }),
  s_hs6: makeEl('s_hs6', { value: '851822' }),
  s_name: makeEl('s_name', { value: 'Compact Wireless Reference Monitor' }),
  s_steel: makeEl('s_steel', { value: '45' }),
  s_alum: makeEl('s_alum', { value: '110' }),
  s_al_origin: makeEl('s_al_origin', { value: 'CN' }),
  s_copper: makeEl('s_copper', { value: '25' }),
  s_nonmetal: makeEl('s_nonmetal', { value: '720' }),
  s_pkg: makeEl('s_pkg', { value: '400' }),
  s_acc: makeEl('s_acc', { value: '0' }),
  s_cv: makeEl('s_cv', { value: '48' }),
  s_rate: makeEl('s_rate', { value: '25' }),
  s_target: makeEl('s_target', { value: '14.5' }),
  s_kpoly: makeEl('s_kpoly', { value: '0.45' }),
  s232ResultBox: makeEl('s232ResultBox'),
  s232SingleExportJsonBtn: makeEl('s232SingleExportJsonBtn', { disabled: true }),
  s232RunBtn: makeEl('s232RunBtn', { disabled: false }),
  s232CsvFile: makeEl('s232CsvFile', { value: '' }),
  s232SourceBadge: makeEl('s232SourceBadge', { textContent: 'Source: Manual input' }),
  s232CsvInput: makeEl('s232CsvInput'),
  s232BatchOut: makeEl('s232BatchOut'),
  s232ExportCsvBtn: makeEl('s232ExportCsvBtn', { disabled: true }),
  s232ExportJsonBtn: makeEl('s232ExportJsonBtn', { disabled: true }),
  euRunBtn: makeEl('euRunBtn', { disabled: false }),
  euCsvFile: makeEl('euCsvFile', { value: '' }),
  euSourceBadge: makeEl('euSourceBadge', { textContent: 'Source: Manual input' }),
  euCsvInput: makeEl('euCsvInput'),
  euBatchOut: makeEl('euBatchOut'),
  euExportCsvBtn: makeEl('euExportCsvBtn', { disabled: true }),
  euExportJsonBtn: makeEl('euExportJsonBtn', { disabled: true }),
  euPeriodDays: makeEl('euPeriodDays', { value: '7' }),
};
const openedCalls = [];
const fetchCalls = [];
const downloadCalls = [];
const alertMessages = [];
const deferredHandlers = [];
const pendingReaders = [];

class MockFileReader {
  constructor() {
    this.result = null;
    this.onload = null;
    this.onerror = null;
    this.onabort = null;
    this._file = null;
  }
  readAsText(file) {
    this._file = file;
    pendingReaders.push(this);
  }
  completeLoad(text) {
    this.result = text;
    if (this.onload) this.onload();
  }
  failLoad() {
    if (this.onerror) this.onerror(new Error('read failure'));
  }
}

function defaultSinglePayload(skuTag = 'SINGLE-OK') {
  return {
    result: {
      sku: skuTag,
      status: 'PASS_9903_82_03_SAFE_HARBOR',
      exempt_9903_82_03: true,
      suggested_ch99_reference: '9903.82.03',
      wco_hs6_reference: '851822',
      wco_chapter: '85',
      decision_reason: `Verified ${skuTag}`,
      metal_weight_ratio_pct: 10.0,
      weights_g: { device_net_weight_g: 900 },
      duty_exposure: { estimated_232_duty_per_unit_usd: 0 },
      anti_cheat_warnings: [],
      csms_worksheet_row: { sku: skuTag, applicable_metal_kg: 0.09 },
      weight_reduction_simulator: {
        applicable: false,
        reason: 'Already exempt',
        savings_per_1000_units_usd: 0
      }
    },
    reproducibility: { input_sha256: `sin-${skuTag}`, output_sha256: `sout-${skuTag}` }
  };
}

function defaultResponsePayload(tag = 'DEFAULT') {
  return {
    summary: {
      total_skus: 1, pass_9903_82_03_count: 1, pass_zero_metal_9903_82_01_count: 0,
      fail_over_15pct_count: 0, ineligible_base_metal_chapter_count: 0,
      total_weight_reduction_savings_per_1000_units_usd: 0,
      raw_total_fee_eur: 5, optimized_total_fee_eur: 5, batch_full_line_savings_eur: 0,
      projected_monthly_full_savings_eur: 0, missing_pid_line_items: 0,
      orders_with_missing_or_invalid_ioss: 0
    },
    results: [{
      sku: `SKU-${tag}`, wco_hs6_reference: '851822', metal_weight_ratio_pct: 10,
      exempt_9903_82_03: true, status: 'PASS_9903_82_03_SAFE_HARBOR',
      csms_worksheet_row: { applicable_metal_kg: 0.02 },
      duty_exposure: { estimated_232_duty_per_unit_usd: 0 },
      weight_reduction_simulator: { polymer_sub_metal_to_replace_g: null, savings_per_1000_units_usd: 0 }
    }],
    orders: [{
      order_id: `ORDER-${tag}`, intrinsic_value_eur: 18, raw_customs_lines: 1,
      consolidated_customs_lines: 1, raw_total_fee_eur: 5, optimized_total_fee_eur: 5,
      full_line_consolidation_savings_eur: 0, conservative_uhf_only_savings_eur: 0,
      ioss_status: 'VALID', compliance_flags: []
    }],
    reproducibility: { input_sha256: `in-${tag}`, output_sha256: `out-${tag}` },
    audit_csv: `CSV-${tag}`
  };
}

function enqueueDeferredFetch() {
  let resolveFetch, rejectFetch;
  const p = new Promise((res, rej) => { resolveFetch = res; rejectFetch = rej; });
  deferredHandlers.push(() => p);
  return {
    resolve(payload, ok = true) {
      resolveFetch({ ok, async json() { return payload; } });
    },
    reject(err) {
      rejectFetch(err);
    }
  };
}

const sandbox = {
  document: {
    getElementById(id) { return elements[id] || null; },
    querySelectorAll() { return []; },
    createElement(tag) {
      return {
        tag,
        href: '',
        download: '',
        click() { downloadCalls.push({ download: this.download, href: this.href }); }
      };
    }
  },
  Blob: class Blob { constructor(parts, opts) { this.parts = parts; this.opts = opts; } },
  FileReader: MockFileReader,
  URL: {
    createObjectURL(blob) { return `blob:${blob.parts.join('')}`; },
    revokeObjectURL() {}
  },
  localStorage: {
    _m: { dutybom_clickwrap_ok: '1' },
    getItem(k) { return Object.prototype.hasOwnProperty.call(this._m, k) ? this._m[k] : null; },
    setItem(k, v) { this._m[k] = String(v); }
  },
  window: {
    open(url, target, features) { openedCalls.push({ url, target, features }); }
  },
  async fetch(url, opts) {
    fetchCalls.push({ url, body: opts && opts.body });
    if (deferredHandlers.length > 0) {
      const next = deferredHandlers.shift();
      return await next(url, opts);
    }
    return {
      ok: true,
      async json() { return defaultResponsePayload('OK'); }
    };
  },
  alert(msg) { alertMessages.push(msg); },
  console,
  Date,
  Set,
  Object,
  String,
  Number,
  JSON,
  Array,
  RegExp,
  Boolean,
};
vm.createContext(sandbox);
vm.runInContext(scriptSrc, sandbox);

(async () => {
  // 1. Even with saved localStorage clickwrap=1, unchecked checkoutConsentCheck MUST fail closed
  assert.strictEqual(elements.clickwrapCheck.checked, true);
  assert.strictEqual(elements.checkoutConsentCheck.checked, false);
  assert.strictEqual(elements.s232ExportCsvBtn.disabled, true);
  assert.strictEqual(elements.euExportCsvBtn.disabled, true);
  assert.strictEqual(sandbox.openCreemCheckout('creem_batch_49', '$49 Pack'), false);
  assert.strictEqual(openedCalls.length, 0);
  assert.ok(elements.checkoutPreviewBox.innerHTML.includes('fail-closed'));

  // 2. After explicit per-session checkout consent, allowlisted tiers open with noopener,noreferrer
  //    AND fallback uses guarded button (NO raw <a href> bypass!)
  elements.checkoutConsentCheck.checked = true;
  assert.strictEqual(sandbox.openCreemCheckout('creem_batch_49', '$49 Pack'), true);
  assert.strictEqual(openedCalls.length, 1);
  assert.strictEqual(openedCalls[0].url, 'https://www.creem.io/product/prod_1boTXgGBFHh7JPXfBBGSxo');
  assert.strictEqual(openedCalls[0].features, 'noopener,noreferrer');
  assert.ok(!elements.checkoutPreviewBox.innerHTML.includes('<a href='));
  assert.ok(elements.checkoutPreviewBox.innerHTML.includes('openCreemCheckout('));

  assert.strictEqual(sandbox.openCreemCheckout('creem_pro_149', '$149 Pack'), true);
  assert.strictEqual(openedCalls.length, 2);
  assert.strictEqual(openedCalls[1].url, 'https://www.creem.io/product/prod_3TAwprmOEnxcpywX0QoQBQ');

  // 2b. Withdrawing consent MUST immediately clear & hide checkout box and block re-open
  elements.checkoutConsentCheck.checked = false;
  elements.checkoutConsentCheck.dispatch('change');
  assert.strictEqual(elements.checkoutPreviewBox.innerHTML, '');
  assert.strictEqual(elements.checkoutPreviewBox.style.display, 'none');
  assert.strictEqual(sandbox.openCreemCheckout('creem_batch_49', '$49 Pack'), false);
  assert.strictEqual(openedCalls.length, 2);

  // Re-check for tier allowlist tests
  elements.checkoutConsentCheck.checked = true;
  // 3. Prototype keys and XSS payloads MUST be rejected and escaped
  assert.strictEqual(sandbox.openCreemCheckout('toString', 'bad'), false);
  assert.strictEqual(sandbox.openCreemCheckout('__proto__', 'bad'), false);
  assert.strictEqual(sandbox.openCreemCheckout('<img src=x onerror=alert(1)>', 'xss'), false);
  assert.strictEqual(openedCalls.length, 2);
  assert.ok(!elements.checkoutPreviewBox.innerHTML.includes('<img '));
  assert.ok(elements.checkoutPreviewBox.innerHTML.includes('&lt;img '));

  // 4. Outgoing fetch body test: EU CSV strips customer_email AND locally pseudonymizes IOSS values
  //    (raw valid/invalid IOSS MUST NEVER be transmitted; distinct valid IOSS map to distinct IM0000000001/IM0000000002)
  elements.euCsvInput.value = 'order_id,customer_email,sku,product_name,wco_hs6,origin_country,quantity,unit_value_eur,ean,ioss\n'
    + 'EU-1,alice@example.com,T1,Cotton Tee,610910,CN,1,18.00,4006381333931,IM2760000123\n'
    + 'EU-1,alice@example.com,T2,Cotton Tee M,610910,CN,1,18.00,4006381333932,im2760000123\n'
    + 'EU-2,bob@example.com,T3,Jacket,610910,CN,1,22.00,4006381333933,IM2760000999\n'
    + 'EU-3,carol@example.com,T4,Cap,610910,CN,1,10.00,4006381333934,BAD-SECRET-IOSS\n'
    + 'EU-4,dave@example.com,T5,Socks,610910,CN,1,5.00,4006381333935,   \n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, 1);
  const euBody0 = fetchCalls[0].body;
  assert.ok(!euBody0.includes('alice@example.com'));
  assert.ok(!euBody0.includes('IM2760000123'), 'Raw valid IOSS #1 leaked in fetch body');
  assert.ok(!euBody0.includes('im2760000123'), 'Raw lowercase valid IOSS #1 leaked in fetch body');
  assert.ok(!euBody0.includes('IM2760000999'), 'Raw valid IOSS #2 leaked in fetch body');
  assert.ok(!euBody0.includes('BAD-SECRET-IOSS'), 'Raw invalid IOSS leaked in fetch body');
  assert.ok(euBody0.includes('4006381333931'));
  const euParsedBody = JSON.parse(euBody0);
  const euCsvLines = euParsedBody.csv_text.split('\n');
  assert.strictEqual(euCsvLines.length, 6);
  assert.ok(euCsvLines[1].endsWith(',IM0000000001'), `Expected IM0000000001 on row 1, got: ${euCsvLines[1]}`);
  assert.ok(euCsvLines[2].endsWith(',IM0000000001'), `Expected same placeholder IM0000000001 on row 2, got: ${euCsvLines[2]}`);
  assert.ok(euCsvLines[3].endsWith(',IM0000000002'), `Expected IM0000000002 on row 3, got: ${euCsvLines[3]}`);
  assert.ok(euCsvLines[4].endsWith(',INVALID_IOSS_REDACTED'), `Expected INVALID_IOSS_REDACTED on row 4, got: ${euCsvLines[4]}`);
  assert.ok(euCsvLines[5].endsWith(','), `Expected empty IOSS on row 5, got: ${euCsvLines[5]}`);
  assert.ok(vm.runInContext('STATE.eu_batch !== null', sandbox));
  assert.strictEqual(elements.euExportCsvBtn.disabled, false);
  assert.strictEqual(elements.euExportJsonBtn.disabled, false);

  // 5. Malformed CSV (unquoted comma shifting customer_email into retained column) MUST block locally (0 new fetch) AND clear stale STATE!
  elements.euCsvInput.value = 'order_id,title,customer_email,sku,wco_hs6,origin_country,quantity,unit_value_eur\n'
    + 'EU-2,Shirt, Blue,leak@example.com,T2,610910,CN,1,18.00\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, 1);
  assert.ok(elements.euBatchOut.innerHTML.includes('fail-closed'));
  assert.strictEqual(vm.runInContext('STATE.eu_batch', sandbox), null);
  assert.strictEqual(elements.euExportCsvBtn.disabled, true);
  assert.strictEqual(elements.euExportJsonBtn.disabled, true);

  // 6. Unclosed quote in BOM CSV MUST block locally (0 new fetch)
  elements.s232CsvInput.value = 'sku,supplier_secret,wco_hs6,steel_g,non_metal_g\n"SPK-1,SECRET_FACTORY,851822,20,800\n';
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, 1);
  assert.ok(elements.s232BatchOut.innerHTML.includes('fail-closed'));
  assert.strictEqual(vm.runInContext('STATE.s232_batch', sandbox), null);
  assert.strictEqual(elements.s232ExportCsvBtn.disabled, true);

  // 7. Leading blank lines MUST NOT bypass stripping, and unrecognized PII-only CSVs MUST fail closed (0 new fetch)
  elements.s232CsvInput.value = '\n\nsku,supplier_secret,wco_hs6,steel_g,non_metal_g,applicable_metals\n'
    + 'SPK-2,SECRET_FACTORY,851822,20,800,"steel,aluminum,copper"\n';
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, 2);
  assert.ok(!fetchCalls[1].body.includes('SECRET_FACTORY'));
  assert.ok(fetchCalls[1].body.includes('steel,aluminum,copper'));
  assert.strictEqual(elements.s232ExportCsvBtn.disabled, false);

  elements.euCsvInput.value = 'customer_name,customer_email,credit_card\nAlice,alice@acme.com,4111111111111111\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, 2);
  assert.ok(elements.euBatchOut.innerHTML.includes('fail-closed'));

  // 8. Out-of-order async completion for EU: Run A starts first and resolves AFTER Run B completes
  //    MUST NOT overwrite STATE.eu_batch or DOM output with Run A's stale data!
  const euDefA = enqueueDeferredFetch();
  const euDefB = enqueueDeferredFetch();
  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\nORDER-A,SA,610910,CN,1,10,IM2760000123\n';
  const euRunA = sandbox.runEuUhfAudit();
  assert.strictEqual(vm.runInContext('STATE.eu_batch', sandbox), null);
  assert.strictEqual(elements.euExportCsvBtn.disabled, true);

  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\nORDER-B,SB,610910,CN,1,20,IM2760000999\n';
  const euRunB = sandbox.runEuUhfAudit();

  // Resolve B FIRST
  euDefB.resolve(defaultResponsePayload('EU-B'));
  await euRunB;
  assert.strictEqual(vm.runInContext('STATE.eu_batch.audit_csv', sandbox), 'CSV-EU-B');
  assert.ok(elements.euBatchOut.innerHTML.includes('ORDER-EU-B'));
  assert.strictEqual(elements.euExportCsvBtn.disabled, false);

  // Now resolve stale A AFTER B
  euDefA.resolve(defaultResponsePayload('EU-A'));
  await euRunA;
  assert.strictEqual(vm.runInContext('STATE.eu_batch.audit_csv', sandbox), 'CSV-EU-B');
  assert.ok(elements.euBatchOut.innerHTML.includes('ORDER-EU-B'));
  assert.ok(!elements.euBatchOut.innerHTML.includes('ORDER-EU-A'));
  assert.strictEqual(elements.euExportCsvBtn.disabled, false);

  // Verify export uses Run B's CSV
  const dlBefore = downloadCalls.length;
  sandbox.downloadLastCsv('eu_batch');
  assert.strictEqual(downloadCalls.length, dlBefore + 1);
  assert.ok(downloadCalls[dlBefore].href.includes('CSV-EU-B'));

  // 9. Out-of-order async completion for Section 232: Run A resolves AFTER Run B completes
  const s232DefA = enqueueDeferredFetch();
  const s232DefB = enqueueDeferredFetch();
  elements.s232CsvInput.value = 'sku,wco_hs6,steel_g,non_metal_g\nSKU-A,851822,10,900\n';
  const s232RunA = sandbox.runBatchS232();
  assert.strictEqual(vm.runInContext('STATE.s232_batch', sandbox), null);
  assert.strictEqual(elements.s232ExportCsvBtn.disabled, true);

  elements.s232CsvInput.value = 'sku,wco_hs6,steel_g,non_metal_g\nSKU-B,851822,20,900\n';
  const s232RunB = sandbox.runBatchS232();

  // Resolve B FIRST
  s232DefB.resolve(defaultResponsePayload('S232-B'));
  await s232RunB;
  assert.strictEqual(vm.runInContext('STATE.s232_batch.audit_csv', sandbox), 'CSV-S232-B');
  assert.ok(elements.s232BatchOut.innerHTML.includes('SKU-S232-B'));
  assert.strictEqual(elements.s232ExportCsvBtn.disabled, false);

  // Resolve stale A AFTER B
  s232DefA.resolve(defaultResponsePayload('S232-A'));
  await s232RunA;
  assert.strictEqual(vm.runInContext('STATE.s232_batch.audit_csv', sandbox), 'CSV-S232-B');
  assert.ok(elements.s232BatchOut.innerHTML.includes('SKU-S232-B'));
  assert.ok(!elements.s232BatchOut.innerHTML.includes('SKU-S232-A'));

  // 10. Editing textarea input while Run A is in-flight invalidates Run A so its late response is discarded and STATE remains null
  const euDefEdit = enqueueDeferredFetch();
  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\nORDER-INFLIGHT,SX,610910,CN,1,10,IM2760000123\n';
  const euInflight = sandbox.runEuUhfAudit();
  // User edits textarea while in-flight
  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\nORDER-EDITED,SY,610910,CN,1,15,IM2760000123\n';
  elements.euCsvInput.dispatch('input');
  assert.strictEqual(vm.runInContext('STATE.eu_batch', sandbox), null);
  assert.strictEqual(elements.euExportCsvBtn.disabled, true);
  // Late response arrives -> MUST be discarded!
  euDefEdit.resolve(defaultResponsePayload('EU-STALE-EDIT'));
  await euInflight;
  assert.strictEqual(vm.runInContext('STATE.eu_batch', sandbox), null);
  assert.strictEqual(elements.euExportCsvBtn.disabled, true);
  assert.strictEqual(elements.euExportJsonBtn.disabled, true);
  assert.ok(!elements.euBatchOut.innerHTML.includes('ORDER-EU-STALE-EDIT'));
  const dlBeforeBlocked = downloadCalls.length;
  sandbox.downloadLastCsv('eu_batch');
  assert.strictEqual(downloadCalls.length, dlBeforeBlocked);

  // Same in-flight edit invalidation test for Section 232
  const s232DefEdit = enqueueDeferredFetch();
  elements.s232CsvInput.value = 'sku,wco_hs6,steel_g,non_metal_g\nSKU-INFLIGHT,851822,10,900\n';
  const s232Inflight = sandbox.runBatchS232();
  elements.s232CsvInput.value = 'sku,wco_hs6,steel_g,non_metal_g\nSKU-EDITED,851822,30,900\n';
  elements.s232CsvInput.dispatch('input');
  assert.strictEqual(vm.runInContext('STATE.s232_batch', sandbox), null);
  assert.strictEqual(elements.s232ExportCsvBtn.disabled, true);
  s232DefEdit.resolve(defaultResponsePayload('S232-STALE-EDIT'));
  await s232Inflight;
  assert.strictEqual(vm.runInContext('STATE.s232_batch', sandbox), null);
  assert.strictEqual(elements.s232ExportCsvBtn.disabled, true);
  assert.strictEqual(elements.s232ExportJsonBtn.disabled, true);
  assert.ok(!elements.s232BatchOut.innerHTML.includes('SKU-S232-STALE-EDIT'));
  const dlBeforeS232Blocked = downloadCalls.length;
  sandbox.downloadLastCsv('s232_batch');
  assert.strictEqual(downloadCalls.length, dlBeforeS232Blocked);

  // 11. Late rejection from a superseded run MUST NOT clobber newer completed run STATE or DOM
  const euDefReject = enqueueDeferredFetch();
  const euDefGood = enqueueDeferredFetch();
  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\nORDER-ERR,SE,610910,CN,1,10,IM2760000123\n';
  const euErrRun = sandbox.runEuUhfAudit();
  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\nORDER-GOOD,SG,610910,CN,1,12,IM2760000123\n';
  const euGoodRun = sandbox.runEuUhfAudit();
  euDefGood.resolve(defaultResponsePayload('EU-GOOD'));
  await euGoodRun;
  euDefReject.reject(new Error('network timeout on old run'));
  await euErrRun;
  assert.strictEqual(vm.runInContext('STATE.eu_batch.audit_csv', sandbox), 'CSV-EU-GOOD');
  assert.ok(elements.euBatchOut.innerHTML.includes('ORDER-EU-GOOD'));
  assert.ok(!elements.euBatchOut.innerHTML.includes('network timeout on old run'));

  // 12. P0-1: handleCsvUpload clears old CSV immediately, disables Run, blocks runBatchS232/runEuUhfAudit (0 fetch) while reading,
  //     and cleanly loads replacement file on FileReader.onload (without being discarded by blocked run attempt)
  elements.s232CsvInput.value = 'sku,wco_hs6,steel_g,non_metal_g\nOLD-SKU-1,851822,10,900\n';
  await sandbox.runBatchS232();
  assert.strictEqual(elements.s232ExportCsvBtn.disabled, false);
  const fetchCountBeforeS232Upload = fetchCalls.length;

  sandbox.handleCsvUpload({ target: { files: [{ name: 'replacement_bom.csv' }] } }, 's232CsvInput');
  assert.strictEqual(elements.s232CsvInput.value, '', 'Old S232 CSV must be cleared immediately on file selection');
  assert.strictEqual(vm.runInContext('STATE.s232_batch', sandbox), null);
  assert.strictEqual(elements.s232RunBtn.disabled, true);
  assert.strictEqual(elements.s232ExportCsvBtn.disabled, true);
  const s232Reader = pendingReaders.pop();
  assert.ok(s232Reader, 'Expected pending FileReader for S232');

  // Attempting to run while reading MUST fail closed with 0 fetches AND MUST NOT discard the pending file load
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeS232Upload, 'Must not fetch while S232 file is loading');
  assert.ok(elements.s232BatchOut.innerHTML.includes('fail-closed'));

  // Now finish reading replacement file -> populates textarea, re-enables Run, next run submits NEW CSV
  const newS232Csv = 'sku,wco_hs6,steel_g,non_metal_g\nNEW-SKU-999,851822,15,900\n';
  s232Reader.completeLoad(newS232Csv);
  assert.strictEqual(elements.s232CsvInput.value, newS232Csv);
  assert.strictEqual(elements.s232RunBtn.disabled, false);
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeS232Upload + 1);
  assert.ok(fetchCalls[fetchCalls.length - 1].body.includes('NEW-SKU-999'));
  assert.ok(!fetchCalls[fetchCalls.length - 1].body.includes('OLD-SKU-1'));

  // FileReader.onerror keeps textarea cleared, re-enables Run, and displays error
  sandbox.handleCsvUpload({ target: { files: [{ name: 'broken.csv' }] } }, 's232CsvInput');
  const brokenReader = pendingReaders.pop();
  assert.strictEqual(elements.s232CsvInput.value, '');
  assert.strictEqual(elements.s232RunBtn.disabled, true);
  brokenReader.failLoad();
  assert.strictEqual(elements.s232CsvInput.value, '');
  assert.strictEqual(elements.s232RunBtn.disabled, false);
  assert.ok(elements.s232BatchOut.innerHTML.includes('Failed to load'));

  // Same handleCsvUpload race + rapid double-selection check for EU form
  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\nOLD-EU-1,S0,610910,CN,1,10,IM2760000123\n';
  const fetchCountBeforeEuUpload = fetchCalls.length;
  sandbox.handleCsvUpload({ target: { files: [{ name: 'first_eu.csv' }] } }, 'euCsvInput');
  const euReader1 = pendingReaders.pop();
  assert.strictEqual(elements.euCsvInput.value, '');
  assert.strictEqual(elements.euRunBtn.disabled, true);
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEuUpload, 'Must not fetch while EU file is loading');
  assert.ok(elements.euBatchOut.innerHTML.includes('fail-closed'));

  // Select a second file before first finishes -> first completing late MUST be ignored
  sandbox.handleCsvUpload({ target: { files: [{ name: 'second_eu.csv' }] } }, 'euCsvInput');
  const euReader2 = pendingReaders.pop();
  euReader1.completeLoad('order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\nSTALE-EU-1,S1,610910,CN,1,10,IM2760000123\n');
  assert.strictEqual(elements.euCsvInput.value, '', 'Superseded FileReader 1 must not populate textarea');
  assert.strictEqual(elements.euRunBtn.disabled, true, 'Superseded FileReader 1 must not re-enable Run');

  const newEuCsv = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\nNEW-EU-2,S2,610910,CN,1,18,IM2760000999\n';
  euReader2.completeLoad(newEuCsv);
  assert.strictEqual(elements.euCsvInput.value, newEuCsv);
  assert.strictEqual(elements.euRunBtn.disabled, false);
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEuUpload + 1);
  assert.ok(fetchCalls[fetchCalls.length - 1].body.includes('NEW-EU-2'));
  assert.ok(!fetchCalls[fetchCalls.length - 1].body.includes('OLD-EU-1'));
  assert.ok(!fetchCalls[fetchCalls.length - 1].body.includes('IM2760000999'));
  assert.ok(fetchCalls[fetchCalls.length - 1].body.includes('IM0000000001'));

  // 13. P0-2: Single-SKU stale export, failed recalculation, input edit, and out-of-order async race protection
  assert.strictEqual(elements.s232SingleExportJsonBtn.disabled, true);

  // 13a. Valid run populates STATE.s232_single and enables export
  elements.s_sku.value = 'SKU-OLD-VALID';
  const singleDef1 = enqueueDeferredFetch();
  const singleP1 = sandbox.runSingleS232();
  assert.strictEqual(vm.runInContext('STATE.s232_single', sandbox), null);
  assert.strictEqual(elements.s232SingleExportJsonBtn.disabled, true);
  singleDef1.resolve(defaultSinglePayload('SKU-OLD-VALID'));
  await singleP1;
  assert.strictEqual(vm.runInContext('STATE.s232_single.result.sku', sandbox), 'SKU-OLD-VALID');
  assert.strictEqual(elements.s232SingleExportJsonBtn.disabled, false);
  const dlSingleBefore = downloadCalls.length;
  sandbox.downloadLastJson('s232_single');
  assert.strictEqual(downloadCalls.length, dlSingleBefore + 1);
  assert.ok(downloadCalls[dlSingleBefore].href.includes('SKU-OLD-VALID'));

  // 13b. Failed recalculation for a different SKU MUST clear STATE.s232_single and block downloading previous SKU
  elements.s_sku.value = 'SKU-BROKEN-NEW';
  const singleDefFail = enqueueDeferredFetch();
  const singlePFail = sandbox.runSingleS232();
  singleDefFail.resolve({ error: 'Invalid customs value' }, false);
  await singlePFail;
  assert.strictEqual(vm.runInContext('STATE.s232_single', sandbox), null);
  assert.strictEqual(elements.s232SingleExportJsonBtn.disabled, true);
  assert.ok(elements.s232ResultBox.innerHTML.includes('Invalid customs value'));
  const dlAfterFail = downloadCalls.length;
  sandbox.downloadLastJson('s232_single');
  sandbox.downloadLastCsv('s232_single');
  assert.strictEqual(downloadCalls.length, dlAfterFail, 'Failed single-SKU run must block exporting previous worksheet');

  // 13c. Out-of-order async completion on runSingleS232: Run A resolves AFTER Run B completes -> MUST NOT overwrite Run B
  const singleDefA = enqueueDeferredFetch();
  const singleDefB = enqueueDeferredFetch();
  elements.s_sku.value = 'SKU-SINGLE-A';
  const singleRunA = sandbox.runSingleS232();
  elements.s_sku.value = 'SKU-SINGLE-B';
  const singleRunB = sandbox.runSingleS232();
  singleDefB.resolve(defaultSinglePayload('SKU-SINGLE-B'));
  await singleRunB;
  assert.strictEqual(vm.runInContext('STATE.s232_single.result.sku', sandbox), 'SKU-SINGLE-B');
  assert.strictEqual(elements.s232SingleExportJsonBtn.disabled, false);

  singleDefA.resolve(defaultSinglePayload('SKU-SINGLE-A'));
  await singleRunA;
  assert.strictEqual(vm.runInContext('STATE.s232_single.result.sku', sandbox), 'SKU-SINGLE-B');
  assert.ok(elements.s232ResultBox.innerHTML.includes('SKU-SINGLE-B'));
  assert.ok(!elements.s232ResultBox.innerHTML.includes('SKU-SINGLE-A'));
  const dlAfterOrder = downloadCalls.length;
  sandbox.downloadLastJson('s232_single');
  assert.strictEqual(downloadCalls.length, dlAfterOrder + 1);
  assert.ok(downloadCalls[dlAfterOrder].href.includes('SKU-SINGLE-B'));

  // 13d. Editing a single-SKU field after completion OR while in-flight clears STATE.s232_single and disables/blocks export
  elements.s_steel.value = '99';
  elements.s_steel.dispatch('input');
  assert.strictEqual(vm.runInContext('STATE.s232_single', sandbox), null);
  assert.strictEqual(elements.s232SingleExportJsonBtn.disabled, true);
  const dlAfterEdit = downloadCalls.length;
  sandbox.downloadLastJson('s232_single');
  assert.strictEqual(downloadCalls.length, dlAfterEdit);

  const singleDefInflight = enqueueDeferredFetch();
  const singleInflight = sandbox.runSingleS232();
  elements.s_steel.value = '120';
  elements.s_steel.dispatch('input');
  singleDefInflight.resolve(defaultSinglePayload('SKU-INFLIGHT-STALE'));
  await singleInflight;
  assert.strictEqual(vm.runInContext('STATE.s232_single', sandbox), null);
  assert.strictEqual(elements.s232SingleExportJsonBtn.disabled, true);
  assert.ok(!elements.s232ResultBox.innerHTML.includes('SKU-INFLIGHT-STALE'));

  // 14. L3 v8 P0-1: EU upload MUST strip unused title & product_name (including customer names),
  //     AND L3 v7 P0: Raw IOSS (standalone OR alphanumeric-embedded) in retained non-IOSS columns (sku / order_id) MUST fail closed (0 fetches)
  const fetchCountBeforeTitleStrip = fetchCalls.length;
  elements.euCsvInput.value = 'order_id,sku,title,product_name,wco_hs6,origin_country,quantity,unit_value_eur,ioss\n'
    + 'EU-PRIV,T1,Custom Mug for Jane Doe,Gift for John Smith,610910,CN,1,18.00,IM2760000123\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeTitleStrip + 1);
  const euPrivBody = fetchCalls[fetchCalls.length - 1].body;
  assert.ok(!euPrivBody.includes('Jane Doe'), 'title column content leaked into EU upload');
  assert.ok(!euPrivBody.includes('John Smith'), 'product_name column content leaked into EU upload');
  assert.ok(!euPrivBody.includes('title'), 'title header leaked into EU upload');
  assert.ok(!euPrivBody.includes('product_name'), 'product_name header leaked into EU upload');
  assert.ok(!euPrivBody.includes('IM2760000123'), 'raw IOSS leaked into EU upload');
  assert.ok(euPrivBody.includes('IM0000000001'));

  const fetchCountBeforeEmbeddedIoss = fetchCalls.length;
  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\n'
    + 'EU-LEAK,Ref IM2760000123,610910,CN,1,18.00,IM2760000123\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEmbeddedIoss, 'Standalone raw IOSS in sku MUST fail closed locally with 0 fetch');
  assert.ok(elements.euBatchOut.innerHTML.includes('fail-closed'));
  assert.ok(elements.euBatchOut.innerHTML.includes('Raw IOSS identifier detected'));

  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\n'
    + 'EU-LEAK2,SKUIM2760000123X,610910,CN,1,18.00,IM2760000123\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEmbeddedIoss, 'Alphanumeric-embedded IOSS in sku MUST fail closed locally with 0 fetch');
  assert.ok(elements.euBatchOut.innerHTML.includes('Raw IOSS identifier detected'));

  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\n'
    + 'ORDIM2760000123Z,T1,610910,CN,1,18.00,IM2760000123\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEmbeddedIoss, 'Alphanumeric-embedded IOSS in order_id MUST fail closed locally with 0 fetch');
  assert.ok(elements.euBatchOut.innerHTML.includes('Raw IOSS identifier detected'));

  // L3 v9 P0-2: Malformed raw IOSS value echoed into sku or pid MUST ALSO be blocked locally with 0 fetches
  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,pid,ioss\n'
    + 'EU-MALF-1,BAD-SECRET-IOSS,610910,CN,1,18.00,4006381333931,BAD-SECRET-IOSS\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEmbeddedIoss, 'Malformed IOSS echoed into sku MUST fail closed locally with 0 fetch');
  assert.ok(elements.euBatchOut.innerHTML.includes('Raw IOSS identifier detected'));

  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,pid,ioss\n'
    + 'EU-MALF-2,T1,610910,CN,1,18.00,PID-bad-secret-ioss-99,BAD-SECRET-IOSS\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEmbeddedIoss, 'Malformed IOSS embedded in pid MUST fail closed locally with 0 fetch');
  assert.ok(elements.euBatchOut.innerHTML.includes('Raw IOSS identifier detected'));

  // L3 v7 P1-3 & L3 v8 P1-1: Blank or missing order_id / unit_value_eur MUST fail closed locally with 0 fetches
  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\n'
    + ',S1,610910,CN,1,80.00\n'
    + ',S2,610910,CN,1,80.00\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEmbeddedIoss, 'Blank order_id in EU CSV MUST fail closed locally with 0 fetch');
  assert.ok(elements.euBatchOut.innerHTML.includes('Missing or blank &#39;order_id&#39;'));

  elements.euCsvInput.value = 'sku,wco_hs6,origin_country,quantity,unit_value_eur\nS1,610910,CN,1,80.00\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEmbeddedIoss, 'Missing order_id column in EU CSV MUST fail closed locally with 0 fetch');
  assert.ok(elements.euBatchOut.innerHTML.includes('Missing required &#39;order_id&#39; column'));

  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity\nORD-NOVAL,S1,610910,CN,1\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEmbeddedIoss, 'Missing unit_value_eur column MUST fail closed locally with 0 fetch');
  assert.ok(elements.euBatchOut.innerHTML.includes('Missing required &#39;unit_value_eur&#39; column'));

  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\nORD-BLANKVAL,S1,610910,CN,1,\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEmbeddedIoss, 'Blank unit_value_eur cell MUST fail closed locally with 0 fetch');
  assert.ok(elements.euBatchOut.innerHTML.includes('Missing or blank &#39;unit_value_eur&#39;'));

  // L2 Minor: Missing/blank/short wco_hs6 in EU CSV MUST fail closed locally with 0 fetches
  elements.euCsvInput.value = 'order_id,sku,origin_country,quantity,unit_value_eur\nORD-NOHS,S1,CN,1,20.00\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEmbeddedIoss, 'Missing wco_hs6 column MUST fail closed locally with 0 fetch');
  assert.ok(elements.euBatchOut.innerHTML.includes('Missing required &#39;wco_hs6&#39; column'));

  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\nORD-BLANKHS,S1,,CN,1,20.00\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEmbeddedIoss, 'Blank wco_hs6 cell MUST fail closed locally with 0 fetch');
  assert.ok(elements.euBatchOut.innerHTML.includes('Missing or invalid &#39;wco_hs6&#39;'));

  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\nORD-SHORTHS,S1,6109,CN,1,20.00\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeEmbeddedIoss, 'Short wco_hs6 cell MUST fail closed locally with 0 fetch');
  assert.ok(elements.euBatchOut.innerHTML.includes('Missing or invalid &#39;wco_hs6&#39;'));

  // L2 Minor: Single-SKU non-exempt indeterminate/ineligible notice uses warning .alert (NOT .alert.ok),
  //           and Batch KPI grid renders Unverified Scope card
  const singleUnverifiedDef = enqueueDeferredFetch();
  const singleUnverifiedP = sandbox.runSingleS232();
  const unverifiedPayload = defaultSinglePayload('SKU-UNVERIFIED');
  unverifiedPayload.result.exempt_9903_82_03 = false;
  unverifiedPayload.result.status = 'INDETERMINATE_UNVERIFIED_ANNEX_IV_SCOPE';
  unverifiedPayload.result.weight_reduction_simulator.reason = 'HS6 Annex IV scope is unverified';
  singleUnverifiedDef.resolve(unverifiedPayload);
  await singleUnverifiedP;
  assert.ok(elements.s232ResultBox.innerHTML.includes('<div class="alert">HS6 Annex IV scope is unverified</div>'));
  assert.ok(!elements.s232ResultBox.innerHTML.includes('<div class="alert ok">HS6 Annex IV scope is unverified</div>'));

  // L3 v8 P0-2: 100% parity between alias maps and allowed sets + steel_weight_g canonicalized to steel_g (NEVER dropped!)
  const s232Allowed = vm.runInContext('S232_ALLOWED_CSV_COLS', sandbox);
  const s232Aliases = vm.runInContext('S232_HEADER_ALIAS_MAP', sandbox);
  for (const target of Object.values(s232Aliases)) {
    assert.ok(s232Allowed.has(target), `S232 alias target '${target}' missing from S232_ALLOWED_CSV_COLS`);
  }
  const euAllowed = vm.runInContext('EU_ALLOWED_CSV_COLS', sandbox);
  const euAliases = vm.runInContext('EU_HEADER_ALIAS_MAP', sandbox);
  for (const target of Object.values(euAliases)) {
    assert.ok(euAllowed.has(target), `EU alias target '${target}' missing from EU_ALLOWED_CSV_COLS`);
  }
  const fetchCountBeforeWeightAlias = fetchCalls.length;
  elements.s232CsvInput.value = 'sku,hs6,steel_weight_g,non_metal_weight_g\nSPK-WEIGHT-ALIAS,851822,200,800\n';
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeWeightAlias + 1);
  const s232WeightAliasBody = JSON.parse(fetchCalls[fetchCalls.length - 1].body);
  assert.strictEqual(
    s232WeightAliasBody.csv_text,
    'sku,wco_hs6,steel_g,non_metal_g\nSPK-WEIGHT-ALIAS,851822,200,800',
    `Expected canonicalized S232 CSV preserving steel_weight_g=200, got: ${s232WeightAliasBody.csv_text}`
  );
  assert.ok(elements.s232BatchOut.innerHTML.includes('Unverified Scope'));

  // 15. L3 v6 P0-2: Duplicate headers & alias-colliding headers MUST fail closed locally (0 fetches) on BOTH S232 and EU
  const fetchCountBeforeDupHeaders = fetchCalls.length;
  elements.s232CsvInput.value = 'sku,wco_hs6,steel_g,non_metal_g,steel_g\nSPK-DUP,851822,300,900,10\n';
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeDupHeaders, 'Duplicate steel_g must fail closed locally');
  assert.ok(elements.s232BatchOut.innerHTML.includes('Duplicate CSV header'));

  elements.s232CsvInput.value = 'sku,wco_hs6,steel_g,steel_weight_g,non_metal_g\nSPK-ALIAS,851822,300,10,900\n';
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeDupHeaders, 'steel_g + steel_weight_g alias collision must fail closed locally');
  assert.ok(elements.s232BatchOut.innerHTML.includes('Conflicting CSV header aliases'));

  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss,ioss_number\n'
    + 'EU-DUP,T1,610910,CN,1,18.00,IM2760000123,IM2760000999\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeDupHeaders, 'ioss + ioss_number collision must fail closed locally');
  assert.ok(elements.euBatchOut.innerHTML.includes('Conflicting CSV header aliases'));

  elements.euCsvInput.value = 'order_id,consignment_id,parcel_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\n'
    + 'EU-CP,C1,C2,T1,610910,CN,1,90.00\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeDupHeaders, 'consignment_id + parcel_id collision must fail closed locally');
  assert.ok(elements.euBatchOut.innerHTML.includes('Conflicting CSV header aliases'));

  // 16. L3 v6 P0-3: Consignment boundary preservation in EU frontend sanitizer
  // 16a. Unknown *consignment* / *shipment* / *tracking* header MUST fail closed locally (never silently dropped)
  for (const badHdr of ['tracking_consignment', 'shipment_number', 'parcel_no', 'waybill']) {
    elements.euCsvInput.value = `order_id,${badHdr},sku,wco_hs6,origin_country,quantity,unit_value_eur\n`
      + 'ORD-1,TRK-1,S1,620140,CN,1,90.00\n';
    await sandbox.runEuUhfAudit();
    assert.strictEqual(fetchCalls.length, fetchCountBeforeDupHeaders, `Unknown boundary column ${badHdr} must fail closed locally`);
    assert.ok(elements.euBatchOut.innerHTML.includes('Unrecognized consignment boundary column'));
  }

  // 16a-2. L3 v21 P0-3: Annotated/malformed HS code in EU CSV MUST fail closed locally (0 fetches)
  elements.euCsvInput.value = 'order_id,declaration_type,sku,wco_hs6,origin_country,quantity,unit_value_eur\n'
    + 'ORD-1,H1,S1,6109100010 / classification pending,CN,1,20.00\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeDupHeaders, 'Annotated HS code must fail closed locally');
  assert.ok(elements.euBatchOut.innerHTML.includes('letters and annotations are rejected'));

  // 16b. Empty consignment_id cell when consignment_id column is present MUST fail closed locally
  elements.euCsvInput.value = 'order_id,consignment_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\n'
    + 'ORD-1,CONS-1,S1,620140,CN,1,90.00\n'
    + 'ORD-1,,S2,620140,CN,1,90.00\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeDupHeaders, 'Missing consignment_id value must fail closed locally');
  assert.ok(elements.euBatchOut.innerHTML.includes('Missing consignment boundary value'));

  // 16c. Valid consignment_id column is retained in outgoing fetch body
  elements.euCsvInput.value = 'order_id,consignment_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss\n'
    + 'ORD-SPLIT,CONS-1,S1,620140,CN,1,90.00,IM2760000123\n'
    + 'ORD-SPLIT,CONS-2,S2,620140,CN,1,90.00,IM2760000123\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeDupHeaders + 1);
  assert.ok(fetchCalls[fetchCalls.length - 1].body.includes('consignment_id'));
  assert.ok(fetchCalls[fetchCalls.length - 1].body.includes('CONS-1'));
  assert.ok(fetchCalls[fetchCalls.length - 1].body.includes('CONS-2'));

  // 17. L3 v6 P1-1: Loading built-in sample clears <input type="file"> and updates active source badge
  elements.s232CsvFile.value = 'C:\\fakepath\\old_upload.csv';
  elements.euCsvFile.value = 'C:\\fakepath\\old_eu.csv';
  const sampleS232Def = enqueueDeferredFetch();
  const sampleS232P = sandbox.loadSampleS232Csv();
  assert.strictEqual(elements.s232CsvFile.value, '', 'Loading S232 sample must clear file chooser immediately');
  sampleS232Def.resolve({ sample_bom_csv: 'sku,wco_hs6,steel_g,non_metal_g\nSMP-1,851822,10,900\n' });
  await sampleS232P;
  assert.strictEqual(elements.s232CsvFile.value, '');
  assert.strictEqual(elements.s232SourceBadge.textContent, 'Source: Built-in sample');

  const sampleEuDef = enqueueDeferredFetch();
  const sampleEuP = sandbox.loadSampleEuCsv();
  assert.strictEqual(elements.euCsvFile.value, '', 'Loading EU sample must clear file chooser immediately');
  sampleEuDef.resolve({ sample_eu_csv: 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur\nSMP-EU,S1,610910,CN,1,15\n' });
  await sampleEuP;
  assert.strictEqual(elements.euCsvFile.value, '');
  assert.strictEqual(elements.euSourceBadge.textContent, 'Source: Built-in sample');

  // Uploading file updates badge to Uploaded file, and manual textarea edit clears chooser + sets Manual edit
  elements.s232CsvFile.value = 'C:\\fakepath\\uploaded_bom.csv';
  sandbox.handleCsvUpload({ target: { files: [{ name: 'uploaded_bom.csv' }] } }, 's232CsvInput');
  const badgeReader = pendingReaders.pop();
  badgeReader.completeLoad('sku,wco_hs6,steel_g,non_metal_g\nUP-1,851822,10,900\n');
  assert.strictEqual(elements.s232SourceBadge.textContent, 'Source: Uploaded file (uploaded_bom.csv)');
  elements.s232CsvInput.dispatch('input');
  assert.strictEqual(elements.s232CsvFile.value, '');
  assert.strictEqual(elements.s232SourceBadge.textContent, 'Source: Manual edit');

  // 18. L3 v10 P0 & L3 v15 P0-1: Format-specific Section 232 allowlist, no bare 'name' alias,
  //     and strict fail-closed rejection of mixed summary + component BOM CSVs (0 fetches)
  assert.ok(!('name' in s232Aliases), "Ambiguous bare 'name' alias must be removed from S232_HEADER_ALIAS_MAP");
  const fetchCountBeforeS232Privacy = fetchCalls.length;
  elements.s232CsvInput.value = 'sku,wco_hs6,name,product_name,steel_g,non_metal_g\n'
    + 'SPK-SUM-1,851822,Alice Supplier,Secret Audio Model,50,950\n';
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeS232Privacy + 1);
  const s232SumBody = fetchCalls[fetchCalls.length - 1].body;
  assert.ok(!s232SumBody.includes('Alice Supplier'), 'Bare name column leaked into summary S232 upload');
  assert.ok(!s232SumBody.includes('Secret Audio Model'), 'product_name leaked into summary S232 upload');
  assert.strictEqual(
    JSON.parse(s232SumBody).csv_text,
    'sku,wco_hs6,steel_g,non_metal_g\nSPK-SUM-1,851822,50,950'
  );

  // Mixed summary + component CSV MUST fail closed locally (0 fetches)
  const fetchCountBeforeMixed = fetchCalls.length;
  elements.s232CsvInput.value = 'sku,wco_hs6,steel_g,non_metal_g,material_type,weight_g\n'
    + 'SPK-MIX-1,851822,200,800,plastic,800\n';
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeMixed, 'Mixed summary + component BOM must fail closed locally');
  assert.ok(elements.s232BatchOut.innerHTML.includes('Mixed summary and component BOM columns'));

  elements.s232CsvInput.value = 'sku,wco_hs6,steel_g,non_metal_g,part_name\n'
    + 'SPK-MIX-2,851822,200,800,Private SubPart\n';
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeMixed, 'Summary + part_name mixed BOM must fail closed locally');
  assert.ok(elements.s232BatchOut.innerHTML.includes('Mixed summary and component BOM columns'));

  // Incomplete component CSV (material_type without weight_g) MUST fail closed locally (0 fetches)
  elements.s232CsvInput.value = 'sku,wco_hs6,material_type\nSPK-INC-1,851822,steel\n';
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeMixed, 'Incomplete component BOM must fail closed locally');
  assert.ok(elements.s232BatchOut.innerHTML.includes('Incomplete component-level BOM CSV'));

  // Component-level BOM retains component_name -> part_name + material_type + weight_g, while stripping bare 'name' & 'product_name'
  elements.s232CsvInput.value = 'sku,wco_hs6,name,product_name,component_name,material_type,weight_g,component_role\n'
    + 'SPK-COMP-1,851822,Alice Supplier,Secret Model,Aluminum Frame,aluminum,100,device\n';
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeS232Privacy + 2);
  const s232CompBody = fetchCalls[fetchCalls.length - 1].body;
  assert.ok(!s232CompBody.includes('Alice Supplier'), 'Bare name column leaked into component S232 upload');
  assert.ok(!s232CompBody.includes('Secret Model'), 'product_name leaked into component S232 upload');
  assert.strictEqual(
    JSON.parse(s232CompBody).csv_text,
    'sku,wco_hs6,part_name,material_type,weight_g,component_role\nSPK-COMP-1,851822,Aluminum Frame,aluminum,100,device'
  );

  // 19. L3 v10 P1-2 & P2-1: EU result cards clearly labeled Modeled Scenario + generated pseudonyms NEVER echo input IOSS (e.g. IM0000000001 -> IM0000000002)
  const fetchCountBeforeIossCollision = fetchCalls.length;
  elements.euCsvInput.value = 'order_id,sku,wco_hs6,origin_country,quantity,unit_value_eur,ioss_number\n'
    + 'EU-PSEUDO-1,S1,610910,CN,1,18.00,IM0000000001\n';
  await sandbox.runEuUhfAudit();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeIossCollision + 1);
  const euPseudoBody = fetchCalls[fetchCalls.length - 1].body;
  assert.ok(!euPseudoBody.includes('IM0000000001'), 'Generated pseudonym must NEVER echo input IOSS IM0000000001');
  assert.ok(euPseudoBody.includes('IM0000000002'), 'Expected pseudonym IM0000000002 when input is IM0000000001');
  assert.ok(elements.euBatchOut.innerHTML.includes('Modeled Raw Fee'));
  assert.ok(elements.euBatchOut.innerHTML.includes('Modeled Optimized Fee'));
  assert.ok(elements.euBatchOut.innerHTML.includes('Modeled Scenario Savings'));
  assert.ok(elements.euBatchOut.innerHTML.includes('Projected Monthly Modeled Savings'));
  assert.ok(elements.euBatchOut.innerHTML.includes('Modeled Scenario Assumptions'));

  // 20. L3 v12 P0-1: Web UI forwards aluminum_smelt_cast_country (single & batch CSV alias)
  const fetchCountBeforeV12 = fetchCalls.length;
  elements.s_al_origin.value = 'RU';
  await sandbox.runSingleS232();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeV12 + 1);
  assert.strictEqual(JSON.parse(fetchCalls[fetchCalls.length - 1].body).aluminum_smelt_cast_country, 'RU');

  elements.s232CsvInput.value = 'sku,wco_hs6,aluminum_g,non_metal_g,smelt_cast_country\nAL-UI,851822,50,950,CA\n';
  await sandbox.runBatchS232();
  assert.strictEqual(fetchCalls.length, fetchCountBeforeV12 + 2);
  assert.strictEqual(
    JSON.parse(fetchCalls[fetchCalls.length - 1].body).csv_text,
    'sku,wco_hs6,aluminum_g,non_metal_g,aluminum_smelt_cast_country\nAL-UI,851822,50,950,CA'
  );

  console.log('BEHAVIOR_TESTS_OK');
})().catch(err => { console.error(err); process.exit(1); });
"""
        env = dict(os.environ)
        env["DUTYBOM_SCRIPT_SRC"] = script_src
        proc = subprocess.run(
            [node_bin, "-e", harness],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, f"Node harness failed: {proc.stderr}\n{proc.stdout}")
        self.assertIn("BEHAVIOR_TESTS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
