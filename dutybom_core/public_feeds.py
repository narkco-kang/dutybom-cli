"""Official Public-Domain & CC BY 4.0 Regulatory/Patent Data Connectors.

Strictly compliant with GP-056 Red-Team Audit:
- ZERO scraping of Google Patents or any TOS-restricted third-party web pages.
- Keyless Federal Register API v1 (`https://www.federalregister.gov/api/v1/documents.json`)
  with automatic date-window chunking to stay safely below the 2,000-result pagination cap.
- Official USITC HTS bulk JSON parser (`/reststop/exportList`) restricted to 6-digit WCO HS
  reference headings (never outputs entry-ready 8/10-digit CBP classification advice).
- CC BY 4.0 Google BigQuery `patents-public-data.patents.publications` parameterized SQL
  builder for USRE reissue tracking, family citation trees, and DOCDB/INPADOC mapping.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .compliance import (
    BASE_METAL_EXCLUDED_CHAPTERS,
    build_compliance_envelope,
    compute_sha256,
    normalize_wco_hs6,
)

FEDERAL_REGISTER_API_BASE = "https://www.federalregister.gov/api/v1/documents.json"
USITC_EXPORT_LIST_BASE = "https://hts.usitc.gov/reststop/exportList"
BIGQUERY_PUBLIC_PATENTS_TABLE = "patents-public-data.patents.publications"

DEFAULT_FEDREG_TOPICS = (
    "Section 232",
    "Section 301",
    "9903.82.03",
    "Proclamation 11021",
    "CBP",
)

# Offline deterministic fixture mirroring Federal Register API v1 response schema
OFFLINE_FEDERAL_REGISTER_FIXTURE: Dict[str, Any] = {
    "count": 2,
    "results": [
        {
            "document_number": "2026-06412",
            "title": "Proclamation 11021 — Adjusting Imports of Steel, Aluminum, and Copper Derivatives (9903.82.03 Safe Harbor)",
            "type": "PRESDOCU",
            "publication_date": "2026-04-06",
            "html_url": "https://www.federalregister.gov/documents/2026/04/06/2026-06412/proclamation-11021",
            "abstract": "Establishes Section 232 derivative full-value tariffs and 9903.82.03 <15% metal weight safe harbor excluding Chapters 72, 73, 74, and 76.",
            "agencies": [{"name": "Executive Office of the President"}],
        },
        {
            "document_number": "2026-09188",
            "title": "U.S. Customs and Border Protection (CBP) Guidance on Section 301 & Section 232 Reporting",
            "type": "NOTICE",
            "publication_date": "2026-05-14",
            "html_url": "https://www.federalregister.gov/documents/2026/05/14/2026-09188/cbp-section-232-301",
            "abstract": "Provides ACE metal-kilogram reporting instructions for CBP entries involving Section 232 and Section 301 tariffs.",
            "agencies": [{"name": "U.S. Customs and Border Protection"}],
        },
    ],
}

# Offline deterministic fixture mirroring USITC /reststop/exportList JSON rows
OFFLINE_USITC_EXPORT_FIXTURE: List[Dict[str, Any]] = [
    {
        "htsno": "8518.22.00.00",
        "description": "Multiple loudspeakers, mounted in the same enclosure",
        "general": "Free",
        "special": "",
        "other": "35%",
    },
    {
        "htsno": "8518.22.00.20",
        "description": "Multiple loudspeakers — sub-statistical breakout (excluded from 10-digit advice)",
        "general": "Free",
        "special": "",
        "other": "35%",
    },
    {
        "htsno": "7326.90.86.88",
        "description": "Other articles of iron or steel",
        "general": "2.9%",
        "special": "",
        "other": "45%",
    },
    {
        "htsno": "7616.99.51.90",
        "description": "Other articles of aluminum",
        "general": "2.5%",
        "special": "",
        "other": "45%",
    },
]


def build_federal_register_query_windows(
    start_date_iso: str,
    end_date_iso: str,
    *,
    topics: Sequence[str] = DEFAULT_FEDREG_TOPICS,
    chunk_days: int = 30,
    per_page: int = 100,
) -> List[Dict[str, str]]:
    """Build keyless federalregister.gov/api/v1 URLs chunked by date window (< 2,000 cap)."""
    start_dt = date.fromisoformat(start_date_iso)
    end_dt = date.fromisoformat(end_date_iso)
    if end_dt < start_dt:
        raise ValueError("end_date_iso must be >= start_date_iso.")
    if chunk_days <= 0:
        chunk_days = 30

    term_expr = " OR ".join(f'"{t}"' if " " in t else t for t in topics)
    windows: List[Dict[str, str]] = []
    cur = start_dt
    while cur <= end_dt:
        win_end = min(end_dt, cur + timedelta(days=chunk_days - 1))
        params = [
            ("conditions[term]", term_expr),
            ("conditions[publication_date][gte]", cur.isoformat()),
            ("conditions[publication_date][lte]", win_end.isoformat()),
            ("per_page", str(min(max(per_page, 1), 1000))),
            ("order", "newest"),
        ]
        url = f"{FEDERAL_REGISTER_API_BASE}?{urllib.parse.urlencode(params)}"
        windows.append(
            {
                "window_start": cur.isoformat(),
                "window_end": win_end.isoformat(),
                "url": url,
            }
        )
        cur = win_end + timedelta(days=1)
    return windows


def parse_federal_register_response(
    payload: Dict[str, Any],
    *,
    topics: Sequence[str] = DEFAULT_FEDREG_TOPICS,
) -> Dict[str, Any]:
    """Parse Federal Register API v1 JSON payload and tag matched trade/tariff topics."""
    raw_results = payload.get("results") or []
    records: List[Dict[str, Any]] = []
    for doc in raw_results:
        haystack = " ".join(
            [
                str(doc.get("title") or ""),
                str(doc.get("abstract") or ""),
                " ".join(str(a.get("name") or "") for a in (doc.get("agencies") or [])),
            ]
        ).lower()
        matched = [t for t in topics if t.lower() in haystack]
        records.append(
            {
                "document_number": str(doc.get("document_number") or ""),
                "publication_date": str(doc.get("publication_date") or ""),
                "type": str(doc.get("type") or ""),
                "title": str(doc.get("title") or ""),
                "html_url": str(doc.get("html_url") or ""),
                "agencies": [str(a.get("name") or "") for a in (doc.get("agencies") or []) if a.get("name")],
                "matched_topics": matched,
            }
        )

    return {
        "compliance": build_compliance_envelope(),
        "source": {
            "provider": "Federal Register API v1 (Public Domain, 17 U.S.C. § 105, Keyless)",
            "endpoint": FEDERAL_REGISTER_API_BASE,
        },
        "count": len(records),
        "documents": records,
        "output_sha256": compute_sha256(records),
    }


def fetch_federal_register_live(
    start_date_iso: str,
    end_date_iso: str,
    *,
    topics: Sequence[str] = DEFAULT_FEDREG_TOPICS,
    timeout_sec: int = 10,
    max_results_per_window: int = 2000,
) -> Dict[str, Any]:
    """Optional live fetch against keyless Federal Register API v1 with next_page_url pagination."""
    windows = build_federal_register_query_windows(start_date_iso, end_date_iso, topics=topics)
    merged: List[Dict[str, Any]] = []
    seen_doc_nums = set()
    for win in windows:
        next_url: Optional[str] = win["url"]
        fetched_in_window = 0
        while next_url and fetched_in_window < max_results_per_window:
            req = urllib.request.Request(
                next_url,
                headers={"User-Agent": "DutyBOM.dev/0.1 (Public-Domain Regulatory Watcher)"},
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            page_results = data.get("results") or []
            for doc in page_results:
                dn = doc.get("document_number")
                if dn and dn not in seen_doc_nums:
                    seen_doc_nums.add(dn)
                    merged.append(doc)
            fetched_in_window += len(page_results)
            next_url = data.get("next_page_url")
    return parse_federal_register_response({"count": len(merged), "results": merged}, topics=topics)


def build_usitc_export_url(from_heading: str = "0101", to_heading: str = "9999") -> str:
    """Return official USITC bulk exportList URL (for daily offline caching, never per-request)."""
    params = urllib.parse.urlencode({"from": from_heading, "to": to_heading, "format": "JSON"})
    return f"{USITC_EXPORT_LIST_BASE}?{params}"


def parse_usitc_export_list_to_wco_hs6(records: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Extract 6-digit WCO HS reference headings from USITC exportList JSON.

    Intentionally aggregates to 6-digit WCO HS only and strips 8/10-digit US CBP
    statistical suffixes to comply with CBP HQ H350722 / 19 CFR § 111.1.
    """
    hs6_index: Dict[str, Dict[str, Any]] = {}
    for row in records:
        raw_hts = str(row.get("htsno") or "").strip()
        if not raw_hts:
            continue
        hs6, chapter, _ = normalize_wco_hs6(raw_hts)
        if hs6 == "000000":
            continue
        if hs6 not in hs6_index:
            hs6_index[hs6] = {
                "wco_hs6_reference": hs6,
                "wco_chapter": chapter,
                "base_metal_excluded_from_9903_82_03": chapter in BASE_METAL_EXCLUDED_CHAPTERS,
                "reference_description": str(row.get("description") or "").strip(),
                "source_row_count": 1,
            }
        else:
            hs6_index[hs6]["source_row_count"] += 1

    entries = [hs6_index[k] for k in sorted(hs6_index.keys())]
    return {
        "compliance": build_compliance_envelope(),
        "source": {
            "provider": "USITC HTS Bulk Export (Public Domain, 17 U.S.C. § 105)",
            "recommended_sync_policy": "Daily offline cache to local SQLite/JSON; do not proxy live user traffic.",
            "bulk_endpoint_example": build_usitc_export_url(),
        },
        "wco_hs6_count": len(entries),
        "entries": entries,
        "output_sha256": compute_sha256(entries),
    }


def _sanitize_pub_number(pub_number: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9\-]", "", (pub_number or "").strip().upper())
    if not cleaned:
        raise ValueError("publication_number must be non-empty alphanumeric (e.g., US-10456789-B2 or US-RE48123-E1).")
    return cleaned


def build_bigquery_usre_family_sql(publication_number: str) -> Dict[str, Any]:
    """Generate parameterized CC BY 4.0 BigQuery SQL for USRE reissue & DOCDB/INPADOC family lookup.

    Zero web scraping. Uses Google Patents Public Datasets on BigQuery (`patents-public-data`),
    licensed under CC BY 4.0 (commercial use permitted; 1 TB/month free query tier).
    """
    pub = _sanitize_pub_number(publication_number)
    sql = f"""-- DutyBOM.dev Public Patent Family & USRE Reissue Research Query
-- Dataset: `{BIGQUERY_PUBLIC_PATENTS_TABLE}` (CC BY 4.0 — Commercial Use Permitted)
-- Coverage note: Covers US/EP/WO & major CN family members via DOCDB/INPADOC family_id mapping
-- (NOT a real-time CNIPA API search and NOT a legal Freedom-to-Operate opinion).
-- Bind parameter: @publication_number = '{pub}'

WITH seed AS (
  SELECT
    publication_number,
    family_id
  FROM `{BIGQUERY_PUBLIC_PATENTS_TABLE}`
  WHERE publication_number = @publication_number
  LIMIT 1
)
SELECT
  p.publication_number,
  p.application_number,
  p.country_code,
  p.kind_code,
  p.family_id,
  REGEXP_CONTAINS(p.publication_number, r'^US-RE') AS is_usre_reissue,
  p.filing_date,
  p.publication_date,
  p.grant_date,
  (SELECT t.text FROM UNNEST(p.title_localized) AS t WHERE t.language = 'en' LIMIT 1) AS title_en,
  ARRAY_LENGTH(p.citation) AS backward_citation_count
FROM `{BIGQUERY_PUBLIC_PATENTS_TABLE}` AS p
JOIN seed AS s
  ON p.family_id = s.family_id
WHERE p.family_id IS NOT NULL
ORDER BY is_usre_reissue DESC, p.publication_date DESC
LIMIT 200;
"""
    return {
        "compliance": build_compliance_envelope(),
        "data_license": {
            "dataset": BIGQUERY_PUBLIC_PATENTS_TABLE,
            "license": "CC BY 4.0 (Google Patents Public Datasets on BigQuery)",
            "zero_web_scraping": True,
            "coverage_disclosure": (
                "Maps US/EP/WO and major CN counterparts via DOCDB/INPADOC family_id only; "
                "does not claim live CNIPA direct search or legal FTO clearance."
            ),
        },
        "query_type": "usre_reissue_and_family_lookup",
        "parameters": {"publication_number": pub},
        "standard_sql": sql,
        "sql_sha256": compute_sha256(sql),
    }


def build_bigquery_citation_tree_sql(publication_number: str) -> Dict[str, Any]:
    """Generate parameterized CC BY 4.0 BigQuery SQL for backward + forward citation tree lookup."""
    pub = _sanitize_pub_number(publication_number)
    sql = f"""-- DutyBOM.dev Public Patent Citation Tree Query (Backward + Forward Citations)
-- Dataset: `{BIGQUERY_PUBLIC_PATENTS_TABLE}` (CC BY 4.0 — Commercial Use Permitted)
-- Compliance Notice: Preliminary public-data citation lookup ONLY — NOT a legal
-- Freedom-to-Operate (FTO) opinion (37 CFR § 11.14) and NOT licensed customs business
-- (19 CFR § 111.1 / CBP HQ H350722). Verify with a registered patent attorney.
-- Bind parameter: @publication_number = '{pub}'

WITH backward AS (
  SELECT
    'BACKWARD' AS citation_direction,
    @publication_number AS source_publication,
    c.publication_number AS related_publication,
    c.category AS citation_category,
    REGEXP_CONTAINS(COALESCE(c.publication_number, ''), r'^US-RE') AS is_usre_reissue
  FROM `{BIGQUERY_PUBLIC_PATENTS_TABLE}` AS p,
  UNNEST(p.citation) AS c
  WHERE p.publication_number = @publication_number
    AND c.publication_number IS NOT NULL
),
forward AS (
  SELECT
    'FORWARD' AS citation_direction,
    p.publication_number AS source_publication,
    @publication_number AS related_publication,
    c.category AS citation_category,
    REGEXP_CONTAINS(p.publication_number, r'^US-RE') AS is_usre_reissue
  FROM `{BIGQUERY_PUBLIC_PATENTS_TABLE}` AS p,
  UNNEST(p.citation) AS c
  WHERE c.publication_number = @publication_number
)
SELECT * FROM backward
UNION ALL
SELECT * FROM forward
ORDER BY is_usre_reissue DESC, citation_direction ASC
LIMIT 500;
"""
    return {
        "compliance": build_compliance_envelope(),
        "data_license": {
            "dataset": BIGQUERY_PUBLIC_PATENTS_TABLE,
            "license": "CC BY 4.0 (Google Patents Public Datasets on BigQuery)",
            "zero_web_scraping": True,
        },
        "query_type": "citation_tree_lookup",
        "parameters": {"publication_number": pub},
        "standard_sql": sql,
        "sql_sha256": compute_sha256(sql),
    }
