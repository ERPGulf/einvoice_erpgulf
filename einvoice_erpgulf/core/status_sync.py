"""Common e-invoice status sync: every country, every provider."""

import json
import frappe
from einvoice_erpgulf.core.submission_log import LOG_DOCTYPE, get_log_values, update_log
from einvoice_erpgulf.core.provider_settings import get_active_provider_settings
from einvoice_erpgulf.core.registry import get_adapter

INVOICE_DOCTYPES = ("Sales Invoice", "Purchase Invoice")
DEFAULT_FINAL_STATUSES = ("reported", "delivered", "rejected", "failed")
SYNC_LOOKBACK_DAYS = 7
SYNC_BATCH_SIZE = 50


def _flag(adapter, name, default):
    return getattr(adapter, name, default)


def _final_statuses(adapter):
    """Adapter flag first, then the country profile, then the default."""
    profile_default = getattr(getattr(adapter, "profile", None), "final_reporting_statuses", DEFAULT_FINAL_STATUSES)
    return tuple(s.lower() for s in _flag(adapter, "FINAL_REPORTING_STATUSES", profile_default))


def _adapter_for(doc):
    return get_adapter(get_active_provider_settings(doc.company))


def attach_missing_documents(doctype, invoice_name):
    """Fetch only the XML / PDF this invoice doesn't have yet. attach.py
    logs failures to the Error Log; here they are swallowed (and their popup
    messages dropped) so a sync, poll or webhook is never interrupted."""
    from einvoice_erpgulf.core.attach import attach_document_pdf as get_document_pdf, attach_document_xml as get_document_xml

    current = get_log_values(doctype, invoice_name, ["document_xml", "document_pdf"])

    for attached_field, fetch_fn in (
        ("document_xml", get_document_xml),
        ("document_pdf", get_document_pdf),
    ):
        if current.get(attached_field):
            continue
        messages_before = len(frappe.local.message_log)
        try:
            fetch_fn(doctype, invoice_name)
        except Exception:
            del frappe.local.message_log[messages_before:]


def refresh_invoice_status(doctype, invoice_name):
    """Same steps as the Get Status button: ask the adapter, store the
    response, set custom_reporting_status. Once reported, attach any missing
    XML / PDF. Returns the status (lower case) or None."""
    doc = frappe.get_doc(doctype, invoice_name)
    adapter = _adapter_for(doc)

    result = adapter.get_document_status(doctype, doc)
    if isinstance(result, dict) and "http_status" in result:
        body = result.get("response")
    else:
        body = result

    update_log(doctype, invoice_name, status_response=json.dumps(body, default=str))

    status = result.get("reporting_status") if isinstance(result, dict) else None
    if not status:
        status = adapter.get_status_from_document_status(body)
    status = (status or "").strip().lower() or None

    if status and status != (doc.get("custom_reporting_status") or "").lower():
        doc.db_set("custom_reporting_status", status)

    if status == "reported" and _flag(adapter, "ATTACH_DOCUMENTS_IN_SYNC", True):
        attach_missing_documents(doctype, invoice_name)

    frappe.db.commit()  # nosemgrep: frappe-manual-commit
    return status


def _invoices_to_sync(doctype, since):
    """Submitted invoices with a Document ID, posted on or after `since`,
    whose reporting status is not final yet, or that are reported but whose
    E-Invoice Submission Log does not have both the XML and the PDF yet."""
    from frappe.query_builder.functions import IfNull

    invoice = frappe.qb.DocType(doctype)
    log = frappe.qb.DocType(LOG_DOCTYPE)
    with_documents = (
        frappe.qb.from_(log)
        .select(log.reference_name)
        .where(log.reference_doctype == doctype)
        .where(IfNull(log.document_xml, "") != "")
        .where(IfNull(log.document_pdf, "") != "")
    )
    status = IfNull(invoice.custom_reporting_status, "")
    return (
        frappe.qb.from_(invoice)
        .select(invoice.name, invoice.custom_reporting_status)
        .where(invoice.docstatus == 1)
        .where(IfNull(invoice.custom_document_id, "") != "")
        .where(invoice.posting_date >= since)
        .where(
            (status == "")
            | status.notin(list(DEFAULT_FINAL_STATUSES))
            | ((status == "reported") & invoice.name.notin(with_documents))
        )
        .orderby(invoice.modified)
        .limit(SYNC_BATCH_SIZE)
        .run(as_dict=True)
    )


def sync_pending_invoices():
    """Scheduled every 5 minutes (hooks.py). For every ASP: submitted
    invoices from the last SYNC_LOOKBACK_DAYS days that have a Document ID
    and are not final yet, or are reported and still missing XML / PDF."""
    since = frappe.utils.add_days(frappe.utils.nowdate(), -SYNC_LOOKBACK_DAYS)

    for doctype in INVOICE_DOCTYPES:
        rows = _invoices_to_sync(doctype, since)

        for row in rows:
            try:
                doc = frappe.get_doc(doctype, row.name)
                adapter = _adapter_for(doc)
                if not _flag(adapter, "STATUS_SYNC_ENABLED", True):
                    continue

                status = (row.custom_reporting_status or "").lower()
                if status in _final_statuses(adapter):
                    # Final already. Only a reported invoice can still be
                    # waiting for its XML / PDF; rejected / failed never get one.
                    if status != "reported":
                        continue
                    if _flag(adapter, "ATTACH_DOCUMENTS_IN_SYNC", True):
                        attach_missing_documents(doctype, row.name)
                        frappe.db.commit()  # nosemgrep: frappe-manual-commit
                        continue
                    # This adapter attaches files inside get_document_status.

                refresh_invoice_status(doctype, row.name)
            except Exception:
                frappe.db.rollback()
                frappe.log_error(frappe.get_traceback(), f"E-Invoice Status Sync Error - {row.name}")
