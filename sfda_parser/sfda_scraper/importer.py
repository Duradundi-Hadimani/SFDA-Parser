"""Import scraped SFDA alerts into SFDA Entries documents."""

from __future__ import annotations

import re

import frappe
from frappe.utils import now_datetime
from frappe.utils.file_manager import save_file

from sfda_parser.sfda_scraper.detail_page import fetch_ade_detail
from sfda_parser.sfda_scraper.detail_pdf import parse_affected_device_list
from sfda_parser.sfda_scraper.http_client import create_session
from sfda_parser.sfda_scraper.weekly_list import (
    WEEKLY_BULLETINS_TO_IMPORT,
    fetch_recent_weekly_alerts,
)
from sfda_parser.sfda_scraper.weekly_pdf import parse_safety_alerts_from_pdf

# Tracks which weekly PDF was last processed (persists across scheduled runs).
LAST_WEEKLY_PDF_KEY = "sfda_parser_last_processed_weekly_pdf_url"


def _attach_detail_pdf(doc_name: str, ncmdr_ref: str, pdf_bytes: bytes) -> str:
    safe_ref = re.sub(r"[^\w\-]", "_", ncmdr_ref)
    file_doc = save_file(
        f"{safe_ref}-ade-detail.pdf",
        pdf_bytes,
        "SFDA Entries",
        doc_name,
        decode=False,
        is_private=0,
        df="detail_pdf",
    )
    frappe.db.set_value("SFDA Entries", doc_name, "detail_pdf", file_doc.file_url)
    return file_doc.file_url


def import_latest_weekly_alerts() -> dict:
    """
    Recurring job: reads the most recent weekly bulletin(s) from SFDA and imports
    only **new** NCMDR refs not already in ERP.

    Each scheduled run:
    - Fetches https://www.sfda.gov.sa/en/weekly-alert
    - Uses the last WEEKLY_BULLETINS_TO_IMPORT weekly PDFs (temporary: 5 weeks)
    - Creates SFDA Entries + SFDA Device Entries child rows for new alerts
    - Skips ncmdr_ref that already exist (safe to run every week)
    """
    session = create_session()
    summary = {
        "weekly_bulletins_to_import": WEEKLY_BULLETINS_TO_IMPORT,
        "weekly_title": "",
        "weekly_date": None,
        "weekly_pdf_url": "",
        "weekly_titles": [],
        "alerts_found": 0,
        "created": 0,
        "pdfs_saved": 0,
        "skipped_existing": 0,
        "weekly_already_processed": False,
        "errors": [],
    }

    weeklies = fetch_recent_weekly_alerts(session=session)
    if not weeklies:
        frappe.log_error(
            title="SFDA Scraper: No weekly bulletins found",
            message="https://www.sfda.gov.sa/en/weekly-alert",
        )
        return summary

    weekly_newest = weeklies[0]
    summary["weekly_title"] = weekly_newest.title
    summary["weekly_date"] = (
        str(weekly_newest.alert_date) if weekly_newest.alert_date else None
    )
    summary["weekly_pdf_url"] = weekly_newest.pdf_url
    summary["weekly_titles"] = [w.title for w in weeklies]

    last_pdf_url = frappe.db.get_default(LAST_WEEKLY_PDF_KEY)

    # Oldest week first so backfill order matches bulletin dates.
    for weekly in reversed(weeklies):
        pdf_response = session.get(weekly.pdf_url, timeout=120)
        pdf_response.raise_for_status()
        alerts = parse_safety_alerts_from_pdf(pdf_response.content)

        if not alerts:
            frappe.log_error(
                title="SFDA Scraper: No alerts in weekly PDF",
                message=f"URL: {weekly.pdf_url}",
            )
            continue

        summary["alerts_found"] += len(alerts)

        for alert in alerts:
            ncmdr_ref = (alert.ncmdr_ref or "").strip()
            if not ncmdr_ref:
                continue

            if frappe.db.exists("SFDA Entries", {"ncmdr_ref": ncmdr_ref}):
                summary["skipped_existing"] += 1
                continue

            try:
                detail_pdf, publish_details = fetch_ade_detail(
                    alert.detail_url, session=session
                )
                manufacturer = (publish_details.get("manufacturer") or "").strip()
                devices = parse_affected_device_list(detail_pdf)
                device_rows = [
                    {
                        "doctype": "SFDA Device Entries",
                        **device.as_dict(),
                    }
                    for device in devices
                ]

                doc = frappe.get_doc(
                    {
                        "doctype": "SFDA Entries",
                        "title": weekly.title,
                        "ncmdr_ref": ncmdr_ref,
                        "manufacturer": manufacturer,
                        "date": weekly.alert_date,
                        "ade_detail_url": alert.detail_url,
                        "device_list": device_rows,
                    }
                )
                doc.insert(ignore_permissions=True)
                _attach_detail_pdf(doc.name, ncmdr_ref, detail_pdf)
                frappe.db.commit()
                summary["created"] += 1
                summary["pdfs_saved"] += 1

            except Exception as exc:
                frappe.db.rollback()
                error_msg = f"{ncmdr_ref} ({alert.detail_url}): {exc}"
                summary["errors"].append(error_msg)
                frappe.log_error(
                    title="SFDA Scraper: Alert import failed",
                    message=error_msg,
                )

    # Same newest weekly PDF as last run and every alert already in ERP
    if (
        last_pdf_url == weekly_newest.pdf_url
        and summary["created"] == 0
        and summary["skipped_existing"] == summary["alerts_found"]
        and summary["alerts_found"] > 0
    ):
        summary["weekly_already_processed"] = True

    # Track newest bulletin URL (detect when SFDA publishes a new top-row PDF)
    frappe.db.set_default(LAST_WEEKLY_PDF_KEY, weekly_newest.pdf_url)

    _log_run_summary(summary)
    return summary


def _log_run_summary(summary: dict) -> None:
    frappe.logger("sfda_scraper").info(
        "SFDA scheduled import at %s — latest weekly bulletin '%s' (%s): %s",
        now_datetime(),
        summary.get("weekly_title"),
        summary.get("weekly_date"),
        summary,
    )
    if summary.get("errors"):
        frappe.log_error(
            title="SFDA Scraper: Run completed with errors",
            message=frappe.as_json(summary, indent=2),
        )
