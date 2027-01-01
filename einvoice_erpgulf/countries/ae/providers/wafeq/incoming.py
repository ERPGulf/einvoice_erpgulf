"""Supplier e-invoices that arrive through Wafeq."""

import json
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import getdate
from frappe.utils.file_manager import save_file
from frappe.utils.synchronization import filelock
from lxml import etree

NS = {
	"cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
	"cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
}
DOCTYPE = "E-Invoice Incoming Invoice"
UOM_NAMES = {
	"H87": "Nos",
	"EA": "Nos",
	"C62": "Nos",
	"HUR": "Hour",
	"DAY": "Day",
	"MON": "Month",
	"KGM": "Kg",
}


def _root(xml):
	parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
	return etree.fromstring(xml.encode("utf-8"), parser)


def _text(node, path):
	found = node.find(path, NS)
	return found.text.strip() if found is not None and found.text else None


def _number(value):
	return Decimal(value or "0")


def _type(root):
	return _text(root, "cbc:InvoiceTypeCode") or _text(root, "cbc:CreditNoteTypeCode")


def is_credit_note(root):
	return etree.QName(root).localname == "CreditNote" or _type(root) in ("381", "81", "261")


def is_self_billed(root):
	"""Issued by a customer on our behalf: our sale, not a bill to pay."""
	return _type(root) in ("389", "261")


def store(adapter, document_id, event):
	"""Fetch one received document and keep it. Fetching within two minutes
	is also what tells the sender that we have it."""
	with filelock(f"wafeq_incoming_{document_id}", timeout=60):
		if frappe.db.exists(DOCTYPE, {"document_id": document_id}):
			return None
		xml = adapter.download_xml(document_id)
		root = _root(xml)
		record = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"document_id": document_id,
				"status": "Not Submitted",
				"submit_response": json.dumps(event),
			}
		).insert(ignore_permissions=True)
		# Not named "ubl_xml" on purpose: other providers' readers in the shared
		# app look for that key and would read a credit note as a bill.
		saved = save_file(
			f"wafeq-incoming-{document_id}.json",
			json.dumps({"wafeq_document_id": document_id, "wafeq_xml": xml}, indent=1),
			DOCTYPE,
			record.name,
			is_private=1,
		)
		record.db_set("incoming_invoice_file", saved.file_url)
		notes = _notes(root)
		# The import list shows "Not Submitted" only. This must not become a bill.
		if is_self_billed(root):
			record.db_set("status", "Self-billed")
		if notes:
			record.add_comment("Comment", "<br>".join(notes))
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		return record.name


def _notes(root):
	notes = []
	if is_self_billed(root):
		notes.append(
			"A customer issued this on your behalf (self-billing). It is your sale, not a bill to pay."
		)
	elif is_credit_note(root):
		notes.append(
			"This is a credit note from the supplier. Importing it makes a draft Debit Note against their invoice."
		)
	if _adjustments(root)[1]:
		notes.append("The supplier added a charge to the whole invoice. Add it to the draft by hand.")
	return notes


def _adjustments(root):
	"""(discounts, charges) on the whole document, before VAT."""
	totals = [Decimal(0), Decimal(0)]
	for node in root.findall("cac:AllowanceCharge", NS):
		totals[(_text(node, "cbc:ChargeIndicator") or "").lower() == "true"] += _number(
			_text(node, "cbc:Amount")
		)
	return totals


def _lines(root):
	out = []
	for tag, quantity_tag in (("InvoiceLine", "InvoicedQuantity"), ("CreditNoteLine", "CreditedQuantity")):
		for line in root.findall(f"cac:{tag}", NS):
			quantity = line.find(f"cbc:{quantity_tag}", NS)
			qty = _number(quantity.text if quantity is not None else None) or Decimal(1)
			# The line total already has the line's own discounts taken off
			amount = _number(_text(line, "cbc:LineExtensionAmount"))
			unit = quantity.get("unitCode") if quantity is not None else None
			uom = UOM_NAMES.get(unit, unit)
			name = _text(line, "cac:Item/cbc:Name")
			rate = _text(line, "cac:Item/cac:ClassifiedTaxCategory/cbc:Percent")
			category = _text(line, "cac:Item/cac:ClassifiedTaxCategory/cbc:ID")
			out.append(
				{
					"name": name,
					"description": _text(line, "cac:Item/cbc:Description") or name,
					"qty": float(qty),
					"uom": uom if uom and frappe.db.exists("UOM", uom) else "Nos",
					"rate": float(amount / qty),
					"amount": float(amount),
					"vat_rate": float(rate) if rate and category == "S" else 0.0,
				}
			)
	return out


# ------------------------------------------------------------------ drafts
@frappe.whitelist(methods=["POST"])
def create_draft(docname: str):
	"""Behind the shared app's "Get Incoming Invoices" button."""
	from einvoice_erpgulf.core.incoming import create_purchase_invoice_from_fta

	frappe.has_permission("Purchase Invoice", "create", throw=True)
	root = _stored(docname)
	if root is None:
		return create_purchase_invoice_from_fta(docname)  # another provider's document
	try:
		if frappe.db.get_value(DOCTYPE, docname, "status") != "Not Submitted":
			frappe.throw(_("This document was already imported, or is not a bill."))
		if is_credit_note(root) and not is_self_billed(root):
			name = _debit_note(docname, root)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit
			return {"purchase_invoice": name, "message": _("Debit Note {0} created as Draft").format(name)}
	except frappe.ValidationError as e:
		frappe.db.rollback()
		return {"error": True, "message": str(e)}  # the shape the button expects

	result = create_purchase_invoice_from_fta(docname)
	if result.get("purchase_invoice"):
		try:
			_complete(frappe.get_doc("Purchase Invoice", result["purchase_invoice"]), root)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit
		except Exception:
			frappe.db.rollback()
			frappe.log_error(frappe.get_traceback(), "Wafeq incoming invoice")
			result["message"] += ". " + _(
				"The supplier's invoice number and discount could not be filled in. Check the draft."
			)
	return result


def _stored(docname):
	url = frappe.db.get_value(DOCTYPE, docname, "incoming_invoice_file")
	if not url:
		return None
	try:
		data = json.loads(frappe.get_doc("File", {"file_url": url}).get_content())
	except (ValueError, frappe.DoesNotExistError):
		return None
	xml = data.get("wafeq_xml") if isinstance(data, dict) else None
	return _root(xml) if xml else None


def _complete(draft, root):
	draft.bill_no = _text(root, "cbc:ID")
	draft.bill_date = _text(root, "cbc:IssueDate")
	discount = _adjustments(root)[0]
	if discount:
		draft.apply_discount_on = "Net Total"
		draft.discount_amount = float(discount)
	draft.flags.ignore_permissions = draft.flags.ignore_mandatory = True
	draft.save()
	_compare(draft, root)


def _compare(draft, root):
	"""The draft must come to what the supplier asked for."""
	theirs = _text(root, "cac:LegalMonetaryTotal/cbc:PayableAmount")
	ours = abs(Decimal(str(draft.rounded_total or draft.grand_total or 0)))
	if theirs and abs(ours - _number(theirs)) > Decimal("0.05"):
		draft.add_comment(
			"Comment",
			f"Check this draft: it comes to {ours}, but the supplier's document says {_number(theirs)}.",
		)


def _debit_note(docname, root):
	from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import make_debit_note

	trn = _text(root, "cac:AccountingSupplierParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID")
	original = _text(root, "cac:BillingReference/cac:InvoiceDocumentReference/cbc:ID")
	if not original:
		frappe.throw(
			_(
				"This credit note names no invoice, such as a volume discount. Enter it by hand as a Debit Note."
			)
		)
	suppliers = frappe.get_all("Supplier", filters={"tax_id": trn}, pluck="name") if trn else []
	bills = suppliers and frappe.get_all(
		"Purchase Invoice",
		filters={"bill_no": original, "supplier": ["in", suppliers], "docstatus": 1, "is_return": 0},
		pluck="name",
	)
	if not bills or len(bills) > 1:
		frappe.throw(
			_(
				"Submit the supplier's invoice {0} in ERPNext first, with that number as Supplier Invoice No."
			).format(original)
		)

	note = make_debit_note(bills[0])
	templates = list(note.items)
	note.set("items", [])
	for line in _lines(root):
		match = next((i for i in templates if line["name"] in (i.item_name, i.item_code)), None)
		if not match:
			frappe.throw(
				_("'{0}' on this credit note is not on bill {1}. Enter the Debit Note by hand.").format(
					line["name"], bills[0]
				)
			)
		row = match.as_dict(no_default_fields=True)
		for key in (
			"name",
			"discount_percentage",
			"discount_amount",
			"margin_rate_or_amount",
			"pricing_rules",
			"amount",
		):
			row.pop(key, None)
		row.update(
			qty=-line["qty"],
			received_qty=-line["qty"],
			rejected_qty=0,
			rate=line["rate"],
			price_list_rate=line["rate"],
		)
		note.append("items", row)
	note.set("advances", [])
	discount = _adjustments(root)[0]
	note.update(
		{
			"bill_no": _text(root, "cbc:ID"),
			"bill_date": _text(root, "cbc:IssueDate"),
			"set_posting_time": 1,
			"posting_date": max(getdate(_text(root, "cbc:IssueDate")), getdate(note.posting_date)),
			"apply_discount_on": "Net Total",
			"additional_discount_percentage": 0,
			"discount_amount": -float(discount),
			"custom_submit_to_authority": 0,
			"custom_document_id": frappe.db.get_value(DOCTYPE, docname, "document_id"),
		}
	)
	note.flags.ignore_permissions = note.flags.ignore_mandatory = True
	note.insert()
	_compare(note, root)
	frappe.db.set_value(DOCTYPE, docname, "status", "Submitted")
	return note.name


def parse(data):
	"""The shape the shared app's "Get Incoming Invoices" import expects."""
	xml = data.get("wafeq_xml") if isinstance(data, dict) else None
	if not xml:
		return {}
	root = _root(xml)
	if is_credit_note(root) or is_self_billed(root):
		return {}

	party = root.find("cac:AccountingSupplierParty/cac:Party", NS)
	currency = _text(root, "cbc:DocumentCurrencyCode") or "AED"
	rate = _text(root, "cac:TaxExchangeRate/cbc:CalculationRate")
	return {
		"supplier_name": (
			party is not None
			and (
				_text(party, "cac:PartyLegalEntity/cbc:RegistrationName")
				or _text(party, "cac:PartyName/cbc:Name")
			)
		)
		or None,
		"vat_number": (party is not None and _text(party, "cac:PartyTaxScheme/cbc:CompanyID")) or None,
		"posting_date": _text(root, "cbc:IssueDate"),
		"due_date": _text(root, "cbc:DueDate") or _text(root, "cac:PaymentMeans/cbc:PaymentDueDate"),
		"currency": currency,
		"document_id": data.get("wafeq_document_id") or _text(root, "cbc:ID"),
		"conversion_rate": float(rate) if rate and currency != "AED" else None,
		"payment_means_code": _text(root, "cac:PaymentMeans/cbc:PaymentMeansCode"),
		"lines": _lines(root),
	}
