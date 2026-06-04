"""One-time post-migrate: refresh device_list from stored detail PDFs after header alias updates."""

import frappe

from sfda_parser.sfda_scraper.reparse import reparse_all_stored_pdf_device_lists


def execute():
    if not frappe.db.exists("DocType", "SFDA Entries"):
        return

    summary = reparse_all_stored_pdf_device_lists()
    frappe.logger("sfda_parser").info(
        "Re-parsed SFDA device lists from PDFs: %s", summary
    )
    if summary.get("errors"):
        frappe.log_error(
            title="SFDA Parser: PDF reparse completed with errors",
            message=frappe.as_json(summary, indent=2),
        )
