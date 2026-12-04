"""Validations hooked on Sales / Purchase Invoice."""
import frappe
from frappe import _
from einvoice_erpgulf.core.registry import assert_provider_registered, get_profile_for_country

def block_cancel_if_reported(doc, method=None):
    """before_cancel on Sales / Purchase Invoice: an invoice that reached the
    tax authority (or is on its way) cannot be cancelled in ERPNext; the only valid
    reversal is a credit / debit note that is itself reported."""
    reporting = (doc.get("e_inv_reporting_status") or "").strip().lower()
    einvoice = (doc.get("e_inv_status") or "").strip().lower()

    # Never accepted by the tax authority -> safe to cancel
    if reporting in ("failed", "rejected"):
        return
    if einvoice != "success" and reporting not in ("reported", "pending"):
        return

    frappe.throw(
        _(
            "This invoice has already been sent for e-invoicing "
            "(reporting status: {0}) and cannot be cancelled. "
            "Create a Credit Note (Return) against it instead."
        ).format(reporting or "awaiting"),
        title=_("Cancellation not allowed"),
    )


def validate_accredited_service_provider(doc, method=None):
    """Runs before a Sales/Purchase Invoice is submitted. E-invoicing is on for
    the company when an E-Invoice Settings row is ticked Use for Submission."""
    from einvoice_erpgulf.core.provider_settings import get_submission_settings_name

    settings_name = get_submission_settings_name(doc.company)
    if not settings_name:
        return

    provider = frappe.db.get_value("E-Invoice Settings", settings_name, "provider")
    if not provider:
        frappe.throw(_(
            "Select a Provider on E-Invoice Settings {0} before submitting e-invoices."
        ).format(settings_name))

    # Fail here, with a clear message, rather than deep inside submit.
    assert_provider_registered(provider, company=doc.company)

    # Country rules (profile.validate_document) before anything is sent.
    country = frappe.get_cached_value("Company", doc.company, "country")
    get_profile_for_country(country).validate_document(doc)

    validate_party_address(doc)
    validate_line_vat_categories(doc)
    warn_goods_without_hs_code(doc)


def get_address_required_fields():
    return [
        ("address_line1", _("Address Line 1")),
        ("city", _("City")),
        ("pincode", _("Postal Code")),
        ("country", _("Country")),
        ("email_id", _("Email Address")),
        ("phone", _("Phone")),
    ]

def validate_party_address(doc):
    """Customer (Sales) / Supplier (Purchase) address must have every field
    e-invoicing needs. Lists all missing fields in one message."""
    if doc.doctype == "Sales Invoice":
        party_type, party = "Customer", doc.customer
        address_name = doc.get("customer_address") or frappe.db.get_value(
            "Customer", party, "customer_primary_address"
        )
    else:
        party_type, party = "Supplier", doc.supplier
        address_name = doc.get("supplier_address") or frappe.db.get_value(
            "Supplier", party, "supplier_primary_address"
        )

    if not address_name:
        frappe.throw(
            _("No address found for {0} <b>{1}</b>. Please add an address and select it on the invoice.").format(
                party_type, party
            ),
            title=_("Address Required"),
        )

    address = frappe.get_doc("Address", address_name)
    missing = [label for field, label in get_address_required_fields() if not (address.get(field) or "").strip()]

    # Emirate only for UAE addresses
    if (address.country or "").strip().lower() in ("united arab emirates", "uae") and not (
        address.get("emirate") or ""
    ).strip():
        missing.append(_("Emirate"))

    if missing:
        frappe.throw(
            _("Please fill these fields in {0} Address <b>{1}</b>:<br><br>• {2}").format(
                party_type, address.name, "<br>• ".join(missing)
            ),
            title=_("Address Details Missing"),
        )
  
def line_vat_category(doc, item):
    """The VAT category a line is sent with: its Item Tax Template's category,
    else the invoice's Default VAT Category."""
    category = item.get("e_inv_vat_category")
    if not category and item.get("item_tax_template"):
        category = frappe.get_cached_value("Item Tax Template", item.item_tax_template, "e_inv_vat_category")
    return category or doc.get("e_inv_vat_category")


def validate_line_vat_categories(doc):
    """The tax category code is mandatory for every invoiced item (MoF mandatory
    fields: "Invoiced item tax category code")."""
    missing = [str(item.idx) for item in doc.get("items") or [] if not line_vat_category(doc, item)]
    if missing:
        frappe.throw(
            _(
                "Row(s) {0}: no VAT Category. Set an Item Tax Template with a VAT Category on the row, "
                "or set Default VAT Category in the E-Invoice section."
            ).format(", ".join(missing)),
            title=_("VAT Category missing"),
        )


def warn_goods_without_hs_code(doc):
    """HS code is not yet a mandatory field, so only warn for goods lines without one."""
    rows = [
        str(item.idx)
        for item in doc.get("items") or []
        if (item.get("e_inv_item_type") or "").startswith(("G", "B")) and not item.get("e_inv_hs_code")
    ]
    if rows:
        frappe.msgprint(
            _("Row(s) {0}: goods without an HS Code. Add the HS Code on the Item.").format(", ".join(rows)),
            title=_("HS Code missing"),
            indicator="orange",
        )


def set_item_einvoice_defaults(doc, method=None):
    """Item.validate: default Item Type from Maintain Stock."""
    if not doc.get("e_inv_item_type"):
        doc.e_inv_item_type = "G - Goods" if doc.is_stock_item else "S - Services"
