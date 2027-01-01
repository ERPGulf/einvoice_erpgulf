"""Incoming (received) e-invoices: import into E-Invoice Incoming Invoice and
create Purchase Invoices from them."""
import frappe
import json
from frappe import _
from frappe.utils import flt
from einvoice_erpgulf.core.provider_settings import get_active_provider_settings
from einvoice_erpgulf.core.registry import _providers, get_adapter


def _parse_with_adapter(company, invoice_json):
    """Read an incoming invoice JSON with the company's active provider's
    adapter. If that adapter can't find a supplier or lines in it (e.g. an
    older file from a different ASP), try the other registered adapters."""
    settings = get_active_provider_settings(company)
    tried = []

    def attempt(adapter):
        try:
            parsed = adapter.parse_incoming_invoice(invoice_json) or {}
        except (NotImplementedError, frappe.ValidationError):
            return None
        if (parsed.get("supplier_name") or parsed.get("vat_number")) and parsed.get("lines"):
            return parsed
        return None

    active = get_adapter(settings)
    tried.append(active.__class__)
    parsed = attempt(active)
    if parsed:
        return parsed

    # Other adapters of the same country (an older file from a previous provider)
    for dotted_path in _providers().get(active.profile.country_code, {}).values():
        adapter_class = frappe.get_attr(dotted_path)
        if adapter_class in tried:
            continue
        tried.append(adapter_class)
        parsed = attempt(adapter_class(settings, active.profile))
        if parsed:
            return parsed

    frappe.throw(_("Could not read supplier and invoice lines from this JSON file with any provider."))


def _payment_means_option(code):
    """Bare payment means code ("1", "30") -> the matching option of the
    Purchase Invoice Payment Means Codes field ("1 - Instrument not
    defined"). Returns None if the field or a matching option doesn't exist."""
    if not code:
        return None
    field = frappe.get_meta("Purchase Invoice").get_field("custom_payment_means_codes")
    if not field:
        return None

    code = str(code).strip()
    for option in (field.options or "").split("\n"):
        option = option.strip()
        if option == code or option.split(" - ", 1)[0].strip() == code:
            return option
    return None


@frappe.whitelist()
def get_fta_incoming_invoices():
    """Fetch E-Invoice Incoming Invoice with status Not Submitted"""
    frappe.has_permission("Purchase Invoice", "create", throw=True)
    fta_invoices = frappe.db.get_all(
        'E-Invoice Incoming Invoice',
        filters={'status': 'Not Submitted'},
        fields=['name', 'document_id', 'incoming_invoice_file']
    )
    return fta_invoices


@frappe.whitelist()
def create_purchase_invoice_from_fta(docname: str, naming_series: str | None = None, item_code: str | None = None):
    """
    Read the JSON file from E-Invoice Incoming Invoice doc
    and create a Purchase Invoice from it as Draft
    """
    frappe.has_permission("Purchase Invoice", "create", throw=True)
    try:
        # 1. Get the E-Invoice Incoming Invoice doc
        uae_doc = frappe.get_doc("E-Invoice Incoming Invoice", docname)

        if not uae_doc.incoming_invoice_file:
            frappe.throw(_("No invoice file attached to this record"))

        # 2. Get file doc and read content
        try:
            file_doc = frappe.get_doc("File", {
                "file_url": uae_doc.incoming_invoice_file
            })
            file_content = file_doc.get_content()
        except Exception as e:
            frappe.throw(_(f"Could not read file: {str(e)}"))

        if isinstance(file_content, bytes):
            file_content = file_content.decode("utf-8")

        try:
            invoice_json = json.loads(file_content)
        except Exception as e:
            frappe.throw(_(f"Invalid JSON file: {str(e)}"))

        # 3. Our company = receiving_party of the invoice
        company = _company_from_invoice(invoice_json)
        parsed = _parse_with_adapter(company, invoice_json)

        supplier_name = parsed.get("supplier_name")
        vat_number = parsed.get("vat_number")

        # Try to find supplier by VAT or name
        # supplier = None
        # if vat_number:
        #     supplier = frappe.db.get_value("Supplier", {"tax_id": vat_number}, "name")
        # if not supplier and supplier_name:
        #     supplier = frappe.db.get_value("Supplier", {"supplier_name": supplier_name}, "name")
        # if not supplier:
        #     frappe.throw(_(f"Supplier not found: {supplier_name} (VAT: {vat_number}). Please create the supplier first."))
                # Find supplier: VAT + name first, then VAT (only if unique), then name
        supplier = None
        if vat_number and supplier_name:
            supplier = frappe.db.get_value(
                "Supplier", {"tax_id": vat_number, "supplier_name": supplier_name}, "name"
            )
        if not supplier and vat_number:
            matches = frappe.get_all("Supplier", filters={"tax_id": vat_number}, pluck="name")
            if len(matches) == 1:
                supplier = matches[0]
            elif len(matches) > 1:
                frappe.throw(
                    _("More than one supplier has VAT {0}: {1}. The incoming invoice is from <b>{2}</b>. "
                      "Please make the supplier name match or correct the duplicate VAT numbers.").format(
                        vat_number, ", ".join(matches), supplier_name
                    ),
                    title=_("Duplicate Supplier VAT"),
                )
        if not supplier and supplier_name:
            supplier = frappe.db.get_value("Supplier", {"supplier_name": supplier_name}, "name")
        if not supplier:
            frappe.throw(_("Supplier not found: {0} (VAT: {1}). Please create the supplier first.").format(supplier_name, vat_number))
            
        # 4. Create Purchase Invoice
        pi = frappe.new_doc("Purchase Invoice")
        pi.company = company
        pi.supplier = supplier
        pi.set_posting_time = 1
        pi.posting_date = parsed.get("posting_date")
        pi.due_date = parsed.get("due_date") or parsed.get("posting_date")
        pi.ignore_default_payment_terms_template = 1
        pi.currency = parsed.get("currency") or "AED"
        pi.bill_no = invoice_json.get("document_identifier")
        pi.bill_date = parsed.get("posting_date")
        is_return = str(invoice_json.get("document_type")) == "381"
        if is_return:
            pi.is_return = 1
            ref = (invoice_json.get("document_references") or [{}])[0]
            original = ref.get("document_identifier") or ref.get("id")
            if original:
                pi.return_against = _original_purchase_invoice(original, supplier)
                if not pi.return_against:
                    pi.remarks = _("Credit note against supplier invoice {0} - original Purchase Invoice not found "
                                   "or not submitted. Select 'Return Against' manually.").format(original)
            series = (pi.meta.get_field("naming_series").options or "").split("\n")
            ret_series = next((s for s in series if "RET" in s.upper()), None)
            if ret_series:
                pi.naming_series = ret_series
        if naming_series:
            pi.naming_series = naming_series
        # update_stock removed — avoids stock account/warehouse mismatch error
        # VAT Category from the invoice (S / Z / E / AE / O / N)
        tax_category = ((invoice_json.get("tax_totals") or [{}])[0].get("tax_category")
                        or ((invoice_json.get("invoice_lines") or [{}])[0].get("tax_category")))
        if tax_category:
            field = pi.meta.get_field("custom_vat_category")
            option = next((o for o in (field.options or "").split("\n")
                           if o.split(" - ", 1)[0].strip() == tax_category), None) if field else None
            if option:
                pi.custom_vat_category = option
        # Set document identifier if custom field exists
        if frappe.db.exists("Custom Field", {"dt": "Purchase Invoice", "fieldname": "custom_document_id"}):
            # Same Document ID as the E-Invoice Incoming Invoice record, so
            # "Match & Approve" can find it again.
            pi.custom_document_id = uae_doc.document_id or parsed.get("document_id")

        # Exchange rate
        if parsed.get("conversion_rate"):
            pi.conversion_rate = parsed.get("conversion_rate")

        # 5. Account lookups for this company
        # Get default expense account (Cost of Goods Sold)
        expense_account = frappe.db.get_value(
            "Account",
            {
                "account_type": "Cost of Goods Sold",
                "company": company,
                "is_group": 0
            },
            "name"
        )

        # Fallback expense account if not found
        if not expense_account:
            expense_account = frappe.db.get_value(
                "Account",
                {
                    "account_name": "Cost of Goods Sold",
                    "company": company
                },
                "name"
            )

        # 6. Add invoice lines as items
        invoice_lines = parsed.get("lines") or []

        if not invoice_lines:
            frappe.throw(_("No invoice lines found in the JSON file"))

        default_item = item_code
        for line in invoice_lines:
            row_item = default_item or _item_for_line(line)

            pi.append("items", {
                "item_code": row_item,
                "item_name": line.get("name"),
                "description": line.get("description"),
                "qty": -abs(line.get("qty") or 1) if is_return else abs(line.get("qty") or 1),
                "uom": line.get("uom") or "Nos",
                "rate": line.get("rate") or 0,
                "amount": line.get("amount") or 0,
                "expense_account": expense_account,
            })
        # Return: link each row to the matching row of the original invoice (ERPNext needs this)
        if is_return and pi.return_against:
            orig_rows = {}
            for r in frappe.get_all("Purchase Invoice Item", filters={"parent": pi.return_against},
                                    fields=["name", "item_code"], order_by="idx"):
                orig_rows.setdefault(r.item_code, []).append(r.name)

            if all(orig_rows.get(row.item_code) for row in pi.items):
                used = {}
                for row in pi.items:
                    names = orig_rows[row.item_code]
                    i = used.get(row.item_code, 0)
                    row.purchase_invoice_item = names[min(i, len(names) - 1)]
                    used[row.item_code] = i + 1
            else:
                missing = ", ".join(row.item_code for row in pi.items if not orig_rows.get(row.item_code))
                pi.remarks = _("Items {0} are not in original invoice {1}. Select 'Return Against' manually.").format(
                    missing, pi.return_against)
                pi.return_against = None
        # 7. Add taxes
        # 7. VAT exactly as on the supplier's invoice, with the template that matches its rate
        vat_amount = float((invoice_json.get("invoice_totals") or {}).get("tax_amount") or 0)
        vat_rate = float(invoice_lines[0].get("vat_rate") or 0)

        template = frappe.db.sql("""
            select p.name, t.account_head
            from `tabPurchase Taxes and Charges Template` p
            join `tabPurchase Taxes and Charges` t on t.parent = p.name
            where p.company = %s and p.disabled = 0 and t.rate = %s
            limit 1""", (company, vat_rate), as_dict=True)

        if template:
            pi.taxes_and_charges = template[0].name

        if vat_amount:
            tax_account = (template[0].account_head if template else None) or frappe.db.get_value(
                "Account", {"account_type": "Tax", "company": company, "is_group": 0,
                            "account_name": ["like", "%VAT%"]}, "name")
            if not tax_account:
                frappe.throw(_("No VAT account found for {0}.").format(company))
            pi.append("taxes", {
                "charge_type": "Actual",
                "account_head": tax_account,
                "tax_amount": -abs(vat_amount) if is_return else abs(vat_amount),
                "description": f"VAT {vat_rate:g}%",
            })
        # 8. Payment means - the JSON gives a bare code ("1"), the field
        # needs the full option ("1 - Instrument not defined")
        pm_option = _payment_means_option(parsed.get("payment_means_code"))
        if pm_option:
            pi.custom_payment_means_codes = pm_option

        # 9. Insert as Draft only — never 
        if uae_doc.submit_response:
            try:
                response_data = json.loads(uae_doc.submit_response)
            except Exception:
                response_data = {}
            if not isinstance(response_data, dict):
                response_data = {}
            data = response_data.get("data") if isinstance(response_data.get("data"), dict) else {}

            reporting_status = data.get("reporting_status") or response_data.get("reporting_status")
            invoice_status = response_data.get("status") or data.get("status")
            if not isinstance(reporting_status, str):
                reporting_status = None
            if not isinstance(invoice_status, str):
                invoice_status = None
            if reporting_status:
                pi.custom_reporting_status = reporting_status.title()

            if invoice_status:
                pi.custom_einvoice_status = invoice_status.title()

    
        pi.flags.ignore_permissions = True
        pi.flags.ignore_mandatory = True
        pi.insert()

        # 10. Update Incoming Invoice status
        frappe.db.set_value("E-Invoice Incoming Invoice", docname, "status", "Submitted")
        frappe.db.commit()  # nosemgrep

        return {
            "purchase_invoice": pi.name,
            "message": f"Purchase Invoice {pi.name} created successfully as Draft"
        }
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "create_purchase_invoice_from_fta")
        return {
            "error": True,
            "message": str(e)
        }


@frappe.whitelist()
def get_self_billed_incoming_invoices():
    """Received self-billed documents (389 / 261) waiting to become Sales Invoices."""
    frappe.has_permission("Sales Invoice", "create", throw=True)
    return frappe.db.get_all(
        "E-Invoice Incoming Invoice",
        filters={"status": "Self-Billed (Sales)"},
        fields=["name", "document_id", "incoming_invoice_file", "submit_response"],
    )


@frappe.whitelist()
def create_sales_invoice_from_self_billed(docname: str, naming_series: str | None = None, item_code: str | None = None):
    """A customer self-billed us (389 / 261): create a draft Sales Invoice
    (return for 261). Never sent to FTA again - the customer already reported it."""
    frappe.has_permission("Sales Invoice", "create", throw=True)
    try:
        incoming = frappe.get_doc("E-Invoice Incoming Invoice", docname)
        if incoming.status != "Self-Billed (Sales)":
            frappe.throw(_("{0} is not a self-billed document waiting for a Sales Invoice.").format(docname))
        if not incoming.incoming_invoice_file:
            frappe.throw(_("No invoice file attached to this record"))

        content = frappe.get_doc("File", {"file_url": incoming.incoming_invoice_file}).get_content()
        if isinstance(content, bytes):
            content = content.decode("utf-8")
        invoice_json = json.loads(content)

        company = _company_from_invoice(invoice_json)
        # The buyer who self-billed us is in issuing_party; the parser returns it as "supplier_*"
        parsed = _parse_with_adapter(company, invoice_json)
        customer_name, vat_number = parsed.get("supplier_name"), parsed.get("vat_number")

        customer = None
        if vat_number:
            matches = frappe.get_all("Customer", filters={"tax_id": vat_number}, pluck="name")
            if len(matches) == 1:
                customer = matches[0]
        if not customer and customer_name:
            customer = frappe.db.get_value("Customer", {"customer_name": customer_name}, "name")
        if not customer:
            frappe.throw(_("Customer not found: {0} (VAT: {1}). Please create the customer first.").format(
                customer_name, vat_number))

        is_return = str(invoice_json.get("document_type")) == "261"

        si = frappe.new_doc("Sales Invoice")
        si.company = company
        si.customer = customer
        si.posting_date = parsed.get("posting_date")
        si.set_posting_time = 1
        si.due_date = parsed.get("due_date") or parsed.get("posting_date")
        si.currency = parsed.get("currency") or "AED"
        if parsed.get("conversion_rate"):
            si.conversion_rate = parsed.get("conversion_rate")
        si.is_return = 1 if is_return else 0
        
        si.custom_submit_to_fta = 0          # already reported by the customer - never resend
        si.custom_document_id = incoming.document_id

        if is_return:
            ref = (invoice_json.get("document_references") or [{}])[0]
            original = ref.get("document_identifier") or ref.get("id")
            if original:
                si.return_against = frappe.db.get_value(
                    "Sales Invoice", {"docstatus": 1, "is_return": 0, "name": original}, "name"
                ) or frappe.db.get_value(
                    "Sales Invoice", {"docstatus": 1, "is_return": 0, "custom_document_id": original}, "name"
                )
        if is_return:
            series = (si.meta.get_field("naming_series").options or "").split("\n")
            ret_series = next((s for s in series if "RET" in s.upper()), None)
            if ret_series:
                si.naming_series = ret_series
        if naming_series:
            si.naming_series = naming_series
        default_item = item_code
        for line in parsed.get("lines") or []:
            row_item = default_item or _item_for_line(line)
            qty = abs(line.get("qty") or 1)
            si.append("items", {
                "item_code": row_item,
                "item_name": line.get("name"),
                "description": line.get("description"),
                "qty": -qty if is_return else qty,
                "uom": line.get("uom") or "Nos",
                "rate": line.get("rate") or 0,
            })

        if is_return and si.return_against:
            by_item = {}
            for r in frappe.get_all("Sales Invoice Item", filters={"parent": si.return_against},
                                    fields=["name", "item_code"], order_by="idx"):
                by_item.setdefault(r.item_code, r.name)
            if all(row.item_code in by_item for row in si.items):
                for row in si.items:
                    row.sales_invoice_item = by_item[row.item_code]
            else:
                si.return_against = None
        # Company's default Sales Taxes and Charges Template, if any line has VAT
        if any((l.get("vat_rate") or 0) > 0 for l in parsed.get("lines") or []):
            from erpnext.controllers.accounts_controller import get_default_taxes_and_charges
            default_tax = get_default_taxes_and_charges("Sales Taxes and Charges Template", company=company) or {}
            if default_tax.get("taxes_and_charges"):
                si.taxes_and_charges = default_tax["taxes_and_charges"]
                for row in default_tax.get("taxes") or []:
                    si.append("taxes", row)

        pm_option = _payment_means_option(parsed.get("payment_means_code"))
        if pm_option and si.meta.get_field("custom_payment_means_codes"):
            si.custom_payment_means_codes = pm_option

        si.flags.ignore_permissions = True
        si.flags.ignore_mandatory = True
        si.insert()

        frappe.db.set_value("E-Invoice Incoming Invoice", docname, "status", "Submitted")
        frappe.db.commit()  # nosemgrep
        return {"sales_invoice": si.name, "message": _("Sales Invoice {0} created as Draft").format(si.name)}
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "create_sales_invoice_from_self_billed")
        return {"error": True, "message": str(e)}

def _company_from_invoice(invoice_json):
    """Our company = receiving_party. Peppol ID 0235:<first 10 digits of TRN>, else exact VAT."""
    party = invoice_json.get("receiving_party") or {}

    peppol_id = (party.get("peppol_id") or "").split(":")[-1].strip()
    if peppol_id:
        company = frappe.db.get_value("Company", {"tax_id": ["like", f"{peppol_id}%"]}, "name")
        if company:
            return company

    vat = ((party.get("identifiers") or {}).get("AE:VAT") or {}).get("value") or party.get("vat_number")
    if vat:
        company = frappe.db.get_value("Company", {"tax_id": vat}, "name")
        if company:
            return company

    frappe.throw(_("No Company found for receiver {0} (Peppol ID: {1}, VAT: {2}).").format(
        party.get("legal_name"), party.get("peppol_id"), vat))


def _item_for_line(line):
    """Find the Item by name/description; if missing, create it from the invoice line."""
    name = (line.get("name") or line.get("description") or "").strip()[:140]
    if not name:
        frappe.throw(_("Invoice line has no item name."))

    item_code = (frappe.db.get_value("Item", {"item_name": name}, "name")
                 or frappe.db.get_value("Item", {"item_code": name}, "name"))
    if item_code:
        return item_code

    item = frappe.get_doc({
        "doctype": "Item",
        "item_code": name,
        "item_name": name,
        "description": line.get("description") or name,
        "stock_uom": line.get("uom") or "Nos",
        "item_group": frappe.db.get_single_value("Stock Settings", "item_group")
                      or frappe.db.get_value("Item Group", {"is_group": 0}, "name"),
        "is_stock_item": 0,
        "is_purchase_item": 1,
        "is_sales_item": 1,
    })
    item.insert(ignore_permissions=True)
    return item.name

def reset_incoming_on_delete(doc, method=None):
    """Purchase Invoice deleted -> its Incoming Invoice can be imported again."""
    if doc.get("custom_document_id"):
        name = frappe.db.get_value("E-Invoice Incoming Invoice", {"document_id": doc.custom_document_id}, "name")
        if name:
            frappe.db.set_value("E-Invoice Incoming Invoice", name, "status", "Not Submitted")

def reset_self_billed_on_delete(doc, method=None):
    """Sales Invoice from a self-billed document deleted -> it can be imported again."""
    if doc.get("custom_document_id"):
        name = frappe.db.get_value("E-Invoice Incoming Invoice", {"document_id": doc.custom_document_id}, "name")
        if name:
            frappe.db.set_value("E-Invoice Incoming Invoice", name, "status", "Self-Billed (Sales)")



def _original_purchase_invoice(original, supplier):
    """Original PI for a credit note: first by the original invoice's document_identifier
    (the incoming document it was imported from), then by Supplier + Bill No."""
    name = frappe.db.get_value(
        "Purchase Invoice",
        {"custom_document_id": original, "supplier": supplier, "docstatus": 1, "is_return": 0},
        "name",
    )
    if name:
        return name
    incoming_ids = frappe.get_all(
        "E-Invoice Incoming Invoice",
        filters={"submit_response": ["like", f'%"document_identifier": "{original}"%']},
        pluck="document_id",
    )
    if incoming_ids:
        name = frappe.db.get_value(
            "Purchase Invoice",
            {"custom_document_id": ["in", incoming_ids], "supplier": supplier, "docstatus": 1, "is_return": 0},
            "name",
        )
        if name:
            return name

    return frappe.db.get_value(
        "Purchase Invoice",
        {"supplier": supplier, "bill_no": original, "docstatus": 1, "is_return": 0},
        "name",
    )


@frappe.whitelist()
def link_incoming_to_existing_invoice(docname, invoice_doctype, invoice_name):
    """Link an Incoming e-invoice to a Purchase/Sales Invoice that was entered manually."""
    if invoice_doctype not in ("Purchase Invoice", "Sales Invoice"):
        frappe.throw(_("Invalid invoice type"))

    incoming = frappe.get_doc("E-Invoice Incoming Invoice", docname)
    if incoming.status == "Submitted":
        frappe.throw(_("This e-invoice is already linked or imported."))

    # read the attached JSON
    file_doc = frappe.get_doc("File", {"file_url": incoming.incoming_invoice_file})
    data = json.loads(file_doc.get_content())
    data = data.get("data", {}).get("document") or data.get("document") or data

    inv = frappe.get_doc(invoice_doctype, invoice_name)

    # 1. already linked to another e-invoice?
    existing_id = inv.get("custom_document_id")
    if existing_id and existing_id not in ("Not Submitted", incoming.document_id):
        frappe.throw(_("{0} is already linked to e-invoice {1}").format(invoice_name, existing_id))

    # 2. supplier VAT must match (purchase only)
    if invoice_doctype == "Purchase Invoice":
        json_vat = (((data.get("issuing_party") or {}).get("identifiers") or {})
                    .get("AE:VAT") or {}).get("value")
        sup_vat = frappe.db.get_value("Supplier", inv.supplier, "tax_id")
        if json_vat and sup_vat and json_vat != sup_vat:
            frappe.throw(_("Supplier VAT does not match. E-invoice: {0}, Supplier: {1}")
                         .format(json_vat, sup_vat))

    # 3. grand total must match (allow 1 AED rounding)
    json_total = flt((data.get("invoice_totals") or {}).get("payable_amount"))
    if abs(abs(flt(inv.grand_total)) - abs(json_total)) > 1:
        frappe.throw(_("Total does not match. E-invoice: {0}, Invoice: {1}")
                     .format(json_total, inv.grand_total))
    # 4. VAT amount must match (allow 1 AED rounding)
    json_tax = flt((data.get("invoice_totals") or {}).get("tax_amount"))
    if abs(abs(flt(inv.total_taxes_and_charges)) - abs(json_tax)) > 1:
        frappe.throw(_("VAT amount does not match. E-invoice: {0}, Invoice: {1}")
                     .format(json_tax, inv.total_taxes_and_charges))
    # link (db_set works on submitted invoices too)
    inv.db_set("custom_document_id", incoming.document_id or incoming.name)
    if invoice_doctype == "Purchase Invoice" and not inv.bill_no:
        inv.db_set("bill_no", data.get("document_identifier"))

    incoming.db_set("status", "Submitted")
    frappe.db.commit()

    return _("E-invoice {0} linked to {1}").format(incoming.name, invoice_name)

@frappe.whitelist()
def link_sales_invoice_to_einvoice(invoice_name, document_id, doctype="Sales Invoice"):
    """Link a Sales Invoice / self-billed Purchase Invoice to an e-invoice sent from the ASP dashboard."""
    import requests
    if doctype not in ("Sales Invoice", "Purchase Invoice"):
        frappe.throw(_("Invalid invoice type"))
    document_id = (document_id or "").strip()
    if not document_id:
        frappe.throw(_("Enter the Document ID from the dashboard"))

    si = frappe.get_doc(doctype, invoice_name)
    if si.docstatus != 1:
        frappe.throw(_("Submit the invoice first (with Submit to Tax Authority unticked), then link it."))

    if si.get("custom_document_id") not in (None, "", "Not Submitted"):
        frappe.throw(_("{0} is already linked to e-invoice {1}").format(si.name, si.custom_document_id))

    other = frappe.db.get_value(doctype,
        {"custom_document_id": document_id, "docstatus": ["<", 2], "name": ["!=", si.name]}, "name")
    if other:
        frappe.throw(_("This e-invoice is already linked to {0}").format(other))

    # fetch the document from the ASP
    adapter = get_adapter(get_active_provider_settings(si.company))
    response = requests.get(
        adapter._participant_url(f"/documents/{document_id}"),
        headers=adapter.get_auth_headers(),
        timeout=60,
    )
    if response.status_code != 200:
        frappe.throw(_("Could not fetch the e-invoice from the dashboard: {0}").format(response.text[:300]))

    data = (response.json() or {}).get("data") or {}
    if data.get("direction") and data.get("direction") != "outgoing":
        frappe.throw(_("This is a received e-invoice, not one sent by you. Use Incoming Invoices for it."))
    doc = data.get("document") or {}

    # 1. customer / supplier VAT must match
    json_vat = (((doc.get("receiving_party") or {}).get("identifiers") or {}).get("AE:VAT") or {}).get("value")
    party_dt, party = ("Customer", si.customer) if doctype == "Sales Invoice" else ("Supplier", si.supplier)
    party_vat = frappe.db.get_value(party_dt, party, "tax_id")
    if json_vat and party_vat and json_vat != party_vat:
        frappe.throw(_("{0} VAT does not match. E-invoice: {1}, {0}: {2}").format(party_dt, json_vat, party_vat))

    # 2. grand total and VAT must match (allow 1 AED rounding)
    totals = doc.get("invoice_totals") or {}
    if abs(abs(flt(si.grand_total)) - abs(flt(totals.get("payable_amount")))) > 1:
        frappe.throw(_("Total does not match. E-invoice: {0}, Invoice: {1}")
                     .format(totals.get("payable_amount"), si.grand_total))
    if abs(abs(flt(si.total_taxes_and_charges)) - abs(flt(totals.get("tax_amount")))) > 1:
        frappe.throw(_("VAT amount does not match. E-invoice: {0}, Invoice: {1}")
                     .format(totals.get("tax_amount"), si.total_taxes_and_charges))

    # link
    reporting = (data.get("reporting") or {}).get("status") or data.get("reporting_status")
    si.db_set("custom_document_id", document_id)
    si.db_set("custom_submit_response", json.dumps({"data": {
        "document_id": document_id,
        "document_identifier": data.get("document_identifier"),
    }}))
    si.db_set("custom_einvoice_status", "Success")
    if reporting:
        si.db_set("custom_reporting_status", str(reporting).title())
    frappe.db.commit()

    return _("{0} linked to e-invoice {1}").format(si.name, data.get("document_identifier") or document_id)