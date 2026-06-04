"""Re-parse device_list child rows from stored ADE detail PDF attachments."""

from __future__ import annotations

import os

import frappe
from frappe.utils.file_manager import get_file_path

from sfda_parser.sfda_scraper.detail_pdf import parse_affected_device_list


def _read_detail_pdf_bytes(file_url: str) -> bytes:
    file_name = file_url.split("/files/")[-1]
    path = get_file_path(file_name)
    if not path or not os.path.isfile(path):
        site_path = frappe.get_site_path("public", "files", file_name)
        if os.path.isfile(site_path):
            path = site_path
        else:
            raise FileNotFoundError(f"PDF not found for {file_url}")
    with open(path, "rb") as f:
        return f.read()


def reparse_sfda_entry_device_list(doc_name: str) -> dict:
    """Rebuild device_list on one SFDA Entries doc from its detail_pdf attachment."""
    doc = frappe.get_doc("SFDA Entries", doc_name)
    if not doc.detail_pdf:
        return {"name": doc_name, "device_rows": 0, "skipped": "no_pdf"}

    pdf_bytes = _read_detail_pdf_bytes(doc.detail_pdf)
    devices = parse_affected_device_list(pdf_bytes)

    doc.set("device_list", [])
    for device in devices:
        doc.append("device_list", device.as_dict())

    doc.save(ignore_permissions=True)
    frappe.db.commit()

    return {"name": doc_name, "ncmdr_ref": doc.ncmdr_ref, "device_rows": len(devices)}


def reparse_all_stored_pdf_device_lists(sfda_entries_name: str | None = None) -> dict:
    """Re-parse device_list from detail_pdf for one or all SFDA Entries."""
    if sfda_entries_name:
        names = [sfda_entries_name]
    else:
        names = frappe.get_all(
            "SFDA Entries",
            filters={"detail_pdf": ["!=", ""]},
            pluck="name",
        )

    summary = {
        "processed": 0,
        "updated": 0,
        "total_device_rows": 0,
        "errors": [],
    }

    for name in names:
        summary["processed"] += 1
        try:
            result = reparse_sfda_entry_device_list(name)
            summary["updated"] += 1
            summary["total_device_rows"] += result.get("device_rows", 0)
        except Exception as exc:
            frappe.db.rollback()
            summary["errors"].append(f"{name}: {exc}")

    return summary
