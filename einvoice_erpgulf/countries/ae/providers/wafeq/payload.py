"""ERPNext invoice -> Wafeq request body.

Wafeq adds the seller and calculates VAT and totals itself, so neither is
sent. Because of that, this module works out the same totals Wafeq will and
refuses to continue when they differ from the ERPNext invoice: the FTA must
never receive a different amount from the one in the books.

Prices are always sent excluding VAT, also when ERPNext prices include it.
"""

import re
from collections import OrderedDict
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.utils import getdate, strip_html

from einvoice_erpgulf.core import codes
from einvoice_erpgulf.countries.ae.profile import (
	tin_from_trn,
	transaction_type_flags,
	vat_category_code,
)

TRN = re.compile(r"^1\d{12}03$")
STANDARD_RATE = Decimal(5)
# Rate Wafeq expects to see declared per category, and whether VAT is added.
DECLARED_RATE = {"S": 5, "Z": 0, "E": 0, "O": 0, "AE": 5, "N": 5}
THREE_DECIMALS = {"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"}
FOUR_DECIMALS = {"CLF", "UYW"}
# Position of each flag in transaction_type_code, and its custom_wafeq_ tick box
FREE_ZONE, DEEMED, MARGIN, SUMMARY, CONTINUOUS, AGENT, ECOMMERCE, EXPORT = range(8)
SCENARIOS = ("free_zone", "deemed", "margin", "summary", "continuous", "agent", "ecommerce", "export")
EXTRA_UOM = {"month": "MON", "year": "ANN", "week": "WEE", "minute": "MIN", "percent": "P1", "set": "SET"}
CARD_CODES = ("48", "54", "55")
MAX_NUMBER = 64


def dec(value):
	return Decimal(str(value or 0))


def places(currency):
	return 3 if currency in THREE_DECIMALS else 4 if currency in FOUR_DECIMALS else 2


def rnd(value, digits):
	return dec(value).quantize(Decimal(1).scaleb(-digits), ROUND_HALF_UP)


def text(value, limit):
	return " ".join(strip_html(str(value or "")).split())[:limit].strip()


def source_id(doc):
	"""Our own reference; Wafeq returns it in lists and webhooks."""
	return f"{'PI' if doc.doctype == 'Purchase Invoice' else 'SI'}:{doc.name}"[:MAX_NUMBER]


# ------------------------------------------------------------------ parties
def valid_trn(value):
	digits = "".join(c for c in str(value or "") if c.isdigit())
	return digits if TRN.match(digits) else None


def address_of(doc):
	if doc.doctype == "Purchase Invoice":
		party_type, party, name = "Supplier", doc.supplier, doc.get("supplier_address")
	else:
		party_type, party, name = "Customer", doc.customer, doc.get("customer_address")
	name = name or frappe.db.get_value(party_type, party, f"{party_type.lower()}_primary_address")
	if not name:
		frappe.throw(
			_("Add an address for {0} {1} and select it on the invoice.").format(_(party_type), party)
		)
	return frappe.get_doc("Address", name)


def address_json(address, profile):
	country, subdivision = profile.resolve_address_codes(address)
	street = ", ".join(
		x.strip() for x in (address.address_line1, address.get("address_line2")) if x and x.strip()
	)
	out = {
		"street": street[:256],
		"city": (address.city or "")[:128],
		"country": country,
		"country_subentity": (subdivision or "")[:128],
	}
	if (address.get("pincode") or "").strip():
		out["postal_code"] = address.pincode.strip()[:64]
	missing = [k for k in ("street", "city", "country_subentity") if not out[k]]
	if missing:
		frappe.throw(_("Address {0} is missing: {1}.").format(address.name, ", ".join(missing)))
	return out


def party_json(party, name, address, profile, needs_identifier=True):
	"""Buyer (or supplier, when self-billing)."""
	addr = address_json(address, profile)
	out = {"name": text(name, 512), "address": addr}
	trn = valid_trn(party.get("tax_id"))
	peppol = (party.get("custom_peppol_id") or "").strip().split("::")[-1]
	if peppol and ":" not in peppol:
		peppol = f"0235:{peppol}"
	if not peppol and trn:
		peppol = f"0235:{tin_from_trn(trn)}"  # a TIN is the first 10 digits of a TRN
	if peppol.startswith("0235:") and not re.match(r"^0235:\d{10}$", peppol):
		frappe.throw(_("Peppol ID of {0} must be 0235: followed by the 10-digit TIN.").format(party.name))
	if peppol:
		out["id"] = peppol
	if trn:
		out["vat_number"] = trn

	number = (party.get("custom_trade_license_number") or "").strip()
	if number:
		label = party.get("custom_legal_registration_identifier_type") or "Commercial/Trade license"
		kind = profile.legal_registration_types.get(label, "TL")
		reg = {"type": kind, "id": number[:128]}
		if (party.get("custom_legal_registration_authority") or "").strip():
			reg["authority"] = party.custom_legal_registration_authority.strip()[:256]
		if kind == "PAS":
			reg["issuing_country"] = addr["country"]
		out["legal_registration"] = reg

	if not out.get("id") and not trn:
		# Foreign buyers: their own tax number, else a registration number
		identifier = (party.get("tax_id") or "").strip() or number
		if identifier:
			out["identifier"] = identifier[:128]
		elif needs_identifier:
			frappe.throw(
				_(
					"{0} has no TRN or Peppol ID. Enter its Tax ID, or a trade licence, Emirates ID or passport number."
				).format(party.name)
			)
	return out


# ------------------------------------------------------------------ amounts
def _vat_accounts(company):
	"""Accounts listed in ERPNext's UAE VAT Settings for this company."""
	if not frappe.db.table_exists("UAE VAT Account"):
		return set()
	return set(frappe.get_all("UAE VAT Account", filters={"parent": company}, pluck="account"))


def _is_vat_row(row, accounts):
	if row.account_head in accounts:
		return True
	return bool(re.search(r"\bvat\b", f"{row.account_head} {row.description or ''}", re.I))


def read_tax_rows(doc):
	"""(item prices include VAT, charge rows). A charge is any row that is not
	VAT, such as delivery; `taxed` says whether ERPNext put VAT on it."""
	accounts = _vat_accounts(doc.company)
	vat_rows, charges, inclusive = [], [], set()
	for row in doc.get("taxes") or []:
		if not dec(row.get("tax_amount")) and not dec(row.get("rate")):
			continue
		if _is_vat_row(row, accounts):
			vat_rows.append(row)
			if row.charge_type in ("On Net Total", "On Item Quantity") or row.get("included_in_print_rate"):
				inclusive.add(bool(row.get("included_in_print_rate")))
		else:
			charges.append(row)
	if len(inclusive) > 1:
		frappe.throw(
			_("The tax table mixes VAT included in the price with VAT added on top. Use one of the two.")
		)

	out = []
	sign = -1 if doc.get("is_return") else 1
	for row in charges:
		label = text(row.description or row.account_head, 512)
		amount = (
			rnd(row.get("tax_amount_after_discount_amount") or row.tax_amount, places(doc.currency)) * sign
		)
		if amount < 0:
			frappe.throw(
				_("Row {0} of the tax table ({1}) reduces the invoice. Use a discount instead.").format(
					row.idx, label
				)
			)
		if row.get("included_in_print_rate"):
			frappe.throw(
				_("Row {0} of the tax table ({1}) cannot be included in the item price.").format(
					row.idx, label
				)
			)
		taxed = any(
			(v.charge_type == "On Previous Row Total" and int(v.row_id or 0) >= row.idx)
			or (v.charge_type == "On Previous Row Amount" and int(v.row_id or 0) == row.idx)
			for v in vat_rows
		)
		if amount:
			out.append(frappe._dict(label=label, amount=amount, taxed=taxed, idx=row.idx))
	return inclusive == {True}, out


def build_charges(charges, groups):
	"""Charges as Wafeq wants them, each with its VAT category."""
	out = []
	for row in charges:
		if row.taxed:
			category, reason = "S", None
		else:
			kinds = [k for k in groups if k[0] not in ("S", "N")]
			if len(kinds) != 1 or len(groups) != 1:
				frappe.throw(
					_(
						"Row {0} of the tax table ({1}) has no VAT on it. Put it above the VAT row, and set the VAT row to 'On Previous Row Total'."
					).format(row.idx, row.label),
					title=_("Charge without VAT"),
				)
			category, reason = kinds[0]
		entry = {
			"amount": str(row.amount),
			"reason": row.label,
			"tax_category": category,
			"tax_percent": DECLARED_RATE[category],
		}
		if reason:
			entry["tax_exemption_reason_code"] = reason
		out.append(entry)
	return out


def _strip_code(value):
	return (value or "").split(" - ")[0].strip() or None


def line_vat(doc, item):
	"""Item Tax Template first, then the invoice's VAT Category."""
	template = frappe._dict()
	if item.get("item_tax_template"):
		template = (
			frappe.db.get_value(
				"Item Tax Template",
				item.item_tax_template,
				["custom_vat_category", "custom_vat_exemption_reason_code", "custom_rcm_nature_code"],
				as_dict=True,
			)
			or template
		)
	category = vat_category_code(template.custom_vat_category or doc.get("custom_vat_category") or "S")
	reason = _strip_code(
		template.custom_vat_exemption_reason_code or doc.get("custom_vat_exemption_reason_code")
	)
	goods = _strip_code(template.custom_rcm_nature_code or doc.get("custom_rcm_nature_code"))
	return category, reason, goods


def unit_code(uom):
	extra = EXTRA_UOM.get((uom or "").strip().lower())
	code = extra or codes.uom_to_unece(uom, table=codes.uom_to_unece_table("H87"), default="H87")
	if not re.match(r"^[A-Z0-9]{2,3}$", code or ""):
		frappe.throw(_("Set the UN/ECE Common Code on UOM {0}.").format(uom))
	return code


def _gtin(item):
	if not item.get("item_code"):
		return None
	for barcode in frappe.get_all("Item Barcode", filters={"parent": item.item_code}, pluck="barcode"):
		if re.match(r"^(\d{8}|\d{12,14})$", barcode or ""):
			return barcode
	return None


def _unit_price(target, qty, preferred, digits):
	"""A price that gives exactly `target` once Wafeq multiplies and rounds."""
	if rnd(preferred * qty, digits) == target:
		return preferred
	for precision in (6, 8, 10):
		price = rnd(target / qty, precision)
		if rnd(price * qty, digits) == target:
			return price
	return target / qty


def build_lines(doc, inclusive):
	digits = places(doc.currency)
	sign = -1 if doc.get("is_return") else 1
	discounted = bool(dec(doc.get("discount_amount")))
	lines, groups = [], OrderedDict()

	for item in doc.items:
		category, reason, goods = line_vat(doc, item)
		factor = 1 + STANDARD_RATE / 100 if inclusive and category == "S" else Decimal(1)
		qty = dec(item.qty) * sign
		amount = dec(item.amount) * sign
		net = rnd(dec(item.net_amount) * sign, digits)
		if qty == 0 and doc.get("is_debit_note"):
			qty = Decimal(1)  # rate adjustment: an amount without a quantity
		if qty <= 0 or amount < 0:
			frappe.throw(
				_(
					"Row {0}: quantity and amount must be {1}. Use a discount or a separate credit note."
				).format(item.idx, _("negative on a return") if sign < 0 else _("positive"))
			)

		# Amount before the invoice-level discount. N lines can't take part
		# in a Wafeq document discount, so theirs stays inside the price.
		before = rnd(amount / factor, digits) if discounted and category != "N" else net

		listed = dec(item.get("price_list_rate")) / factor
		line = {
			"name": text(item.item_name or item.item_code or item.description, 512),
			"description": text(item.description or item.item_name, 1024) or text(item.item_name, 1024),
			"quantity": float(qty),
			"unit_code": unit_code(item.uom),
			"tax_category": category,
			"tax_percent": DECLARED_RATE[category],
		}
		listed_total = rnd(rnd(listed, 6) * qty, digits)
		if dec(item.get("discount_amount")) > 0 and listed_total > before:
			line["unit_price"] = float(rnd(listed, 6))
			line["discounts"] = [{"amount": str(listed_total - before), "reason": "Discount"}]
		else:
			line["unit_price"] = float(_unit_price(before, qty, rnd(dec(item.rate) / factor, 6), digits))

		if category == "E":
			if not reason:
				frappe.throw(_("Row {0}: choose a VAT Exemption Reason Code.").format(item.idx))
			line["tax_exemption_reason_code"] = reason
		if category == "AE":
			gtin = _gtin(item)
			if not goods or not gtin:
				frappe.throw(
					_(
						"Row {0}: reverse charge needs a Nature of Goods code and an 8, 12, 13 or 14 digit barcode on the item."
					).format(item.idx)
				)
			line["reverse_charge_goods_type"] = goods
		gtin = line.get("reverse_charge_goods_type") and _gtin(item)
		if gtin:
			line["gtin"] = gtin

		group = groups.setdefault((category, reason if category == "E" else None), [Decimal(0), Decimal(0)])
		group[0] += before
		group[1] += net
		lines.append(line)

	discounts = []
	for (category, reason), (before, net) in groups.items():
		if before < net:
			frappe.throw(_("Additional Discount must reduce the invoice. Add extra charges as an item."))
		if before > net:
			entry = {
				"amount": str(before - net),
				"reason": "Discount",
				"tax_category": category,
				"tax_percent": DECLARED_RATE[category],
			}
			if reason:
				entry["tax_exemption_reason_code"] = reason
			discounts.append(entry)
	return lines, discounts, groups


def check_totals(doc, groups, charges=()):
	"""Compare with what Wafeq will calculate. Returns the rounding to send."""
	digits = places(doc.currency)
	unit = Decimal(1).scaleb(-digits)
	net = sum((g[1] for g in groups.values()), Decimal(0))
	taxable = sum((g[1] for (category, _r), g in groups.items() if category == "S"), Decimal(0))
	taxable += sum((dec(c["amount"]) for c in charges if c["tax_category"] == "S"), Decimal(0))
	extra = sum((dec(c["amount"]) for c in charges), Decimal(0))
	vat = rnd(taxable * STANDARD_RATE / 100, digits)

	book_net = abs(rnd(doc.net_total, digits))
	book_vat = abs(rnd(doc.get("total_taxes_and_charges"), digits)) - extra
	book_total = abs(rnd(doc.grand_total, digits))
	book_due = abs(rnd(doc.get("rounded_total") or doc.grand_total, digits))

	# ERPNext may round VAT per line; Wafeq rounds it once per invoice.
	tolerance = unit * max(1, len(doc.items))
	if abs(book_vat - vat) > tolerance:
		frappe.throw(
			_(
				"VAT on this invoice is {0}, but its VAT categories give {1}. Check the tax table and the VAT Category of each line."
			).format(book_vat, vat),
			title=_("VAT does not match"),
		)
	if abs(book_net - net) > unit or abs(book_total - (net + extra + vat)) > tolerance + unit:
		frappe.throw(
			_("The invoice total is {0}, but the lines sent to Wafeq would give {1}. Not sent.").format(
				book_total, net + extra + vat
			),
			title=_("Total does not match"),
		)
	rounding = book_due - (net + extra + vat)
	if abs(rounding) > 1:
		frappe.throw(_("The rounding on this invoice is {0}; at most 1.00 is allowed.").format(rounding))
	return rounding


# ------------------------------------------------------------------ scenarios
def _delivery_address(doc):
	if doc.doctype == "Purchase Invoice":
		return None
	name = doc.get("shipping_address_name") or doc.get("customer_address")
	return frappe.get_doc("Address", name) if name else address_of(doc)


def add_scenarios(body, doc, party, party_body, lines, profile):
	flags = list(transaction_type_flags(doc))  # the ERPGulf dropdown: one at most
	for position, key in enumerate(SCENARIOS):
		if doc.get(f"custom_wafeq_{key}"):
			flags[position] = "1"
	selling = doc.doctype == "Sales Invoice"
	delivery = _delivery_address(doc) if selling else None
	place = profile.resolve_address_codes(delivery)[0] if delivery else "AE"

	if selling and place != "AE" and all(x["tax_category"] != "S" for x in lines):
		# The invoice form has room for one scenario only. A supply outside the
		# UAE is an export by definition, so it is added to whatever was chosen.
		flags[EXPORT] = "1"
	if flags[EXPORT] == "1" and place == "AE":
		frappe.throw(_("This is marked as an export, but the delivery address is in the UAE."))

	if flags[FREE_ZONE] == "1":
		beneficiary = (
			(party.get("custom_fz_beneficiary_id") or "").strip()
			or party_body.get("vat_number")
			or (party_body.get("id") or "").split(":")[-1]
			or party_body.get("identifier")
			or party_body["name"]
		)
		body["beneficiary"] = {"identifier": beneficiary[:128]}
	if flags[AGENT] == "1":
		principal = valid_trn(doc.get("custom_wafeq_principal_trn"))
		if not principal:
			frappe.throw(
				_(
					"Disclosed agent billing needs the principal's TRN: 15 digits, starting with 1 and ending in 03."
				)
			)
		if principal == valid_trn(frappe.db.get_value("Company", doc.company, "tax_id")):
			frappe.throw(_("The principal cannot be your own company. Remove Disclosed Agent Billing."))
		body["principal"] = {"vat_number": principal}
	if flags[DEEMED] == "1" and not selling:
		frappe.throw(_("A self-billed invoice cannot be a deemed supply."))
	margin = [x["tax_category"] == "N" for x in lines]
	if (flags[MARGIN] == "1" or any(margin)) and not (flags[MARGIN] == "1" and all(margin)):
		frappe.throw(
			_(
				"The margin scheme needs Margin Scheme ticked and VAT Category 'N - Margin scheme' on every line."
			)
		)
	start = doc.get("custom_wafeq_period_start") or doc.get("from_date")
	end = doc.get("custom_wafeq_period_end") or doc.get("to_date")
	if flags[SUMMARY] == "1" and not (start and end):
		frappe.throw(_("A summary invoice needs Period From and Period To."))
	if (flags[SUMMARY] == "1" or flags[CONTINUOUS] == "1") and start and end:
		if getdate(start) > getdate(end):
			frappe.throw(_("Period From is after Period To."))
		body["invoice_period"] = {"start_date": str(start), "end_date": str(end)}
	if selling and (flags[EXPORT] == "1" or flags[ECOMMERCE] == "1"):
		body["delivery_address"] = address_json(delivery, profile)

	body["transaction_type_code"] = "".join(flags)


def _iban_for(doc):
	"""The company account in the invoice's currency, else its default account."""
	accounts = frappe.get_all(
		"Bank Account",
		filters={"company": doc.company, "is_company_account": 1, "disabled": 0, "iban": ["is", "set"]},
		fields=["iban", "is_default", "account"],
		order_by="is_default desc, creation asc",
	)
	for row in accounts:
		if row.account and frappe.db.get_value("Account", row.account, "account_currency") == doc.currency:
			return row.iban
	return accounts[0].iban if accounts and accounts[0].is_default else None


def payment_means(doc):
	code = None
	for row in doc.get("payments") or []:
		if row.mode_of_payment and dec(row.amount):
			code = _strip_code(
				frappe.db.get_value("Mode of Payment", row.mode_of_payment, "custom_payment_means_codes")
			)
			break
	code = code or _strip_code(doc.get("custom_payment_means_codes")) or "30"
	out = {"code": code}
	if code == "30" and doc.doctype == "Sales Invoice":
		iban = _iban_for(doc)
		if iban:
			out["iban"] = iban.replace(" ", "")
	if code == "30" and not out.get("iban"):
		# ibr-192-ae: a credit transfer must name the account to pay into
		out = {"code": "1"}  # instrument not defined
	digits = (doc.get("custom_wafeq_card_digits") or "").strip()
	if digits:
		if not re.match(r"^\d{4,6}$", digits):
			frappe.throw(_("Enter only the last 4 to 6 digits of the card."))
		if not doc.get("custom_wafeq_card_network"):
			frappe.throw(_("Choose the card network."))
		if code not in CARD_CODES:
			if code != "30" or doc.get("payments"):
				frappe.throw(_("Card digits are filled in, but the payment is not marked as a card payment."))
			out = {"code": "48"}
		out["card"] = {"account_number_suffix": digits, "network_id": doc.custom_wafeq_card_network}
	return out


def advances(doc):
	"""Earlier advance invoices this one settles. A reference only: Wafeq does
	not deduct them, so the lines must already be the remaining amount."""
	out, seen = [], set()
	for row in doc.get("custom_wafeq_advances") or []:
		if row.sales_invoice:
			other = frappe.db.get_value(
				"Sales Invoice",
				row.sales_invoice,
				["customer", "company", "docstatus", "is_return", "posting_date"],
				as_dict=True,
			)
			if not other or other.docstatus != 1 or other.is_return or row.sales_invoice == doc.name:
				frappe.throw(_("Advance {0} is not a submitted invoice.").format(row.sales_invoice))
			if (other.customer, other.company) != (doc.customer, doc.company):
				frappe.throw(
					_("Advance {0} belongs to another customer or company.").format(row.sales_invoice)
				)
			number, issued = row.sales_invoice, other.posting_date
		else:
			number, issued = (row.invoice_number or "").strip(), row.issue_date
		if not number:
			frappe.throw(_("Row {0} of the advance invoices is empty.").format(row.idx))
		if number in seen:
			frappe.throw(_("Advance {0} is listed twice.").format(number))
		seen.add(number)
		entry = {"invoice_number": number[:MAX_NUMBER]}
		if issued:
			entry["issue_date"] = str(issued)
		out.append(entry)
	return out


def add_vat_date(body, doc, path):
	date = doc.get("custom_wafeq_tax_point_date")
	if not date or getdate(date) == getdate(doc.posting_date):
		return
	if getdate(date) > getdate(doc.posting_date):
		frappe.throw(_("The VAT Date cannot be after the invoice date."))
	if path == "/credit-notes":
		frappe.throw(_("The FTA rules do not allow a VAT Date on a credit note. Leave it empty."))
	body["tax_point_date"] = str(date)


def credit_note_fields(doc):
	reason = _strip_code(doc.get("custom_credit_note_reason_code")) or "DL8.61.1.A"
	match = re.match(r"^(DL8\.61\.1\.[A-E]|VD)", reason)
	reason = match.group(1) if match else "DL8.61.1.A"
	out = {"credit_note_reason_code": reason}
	if reason == "VD":
		return out  # volume discount: Wafeq refuses any reference with it
	original = doc.get("return_against")
	external = (doc.get("custom_return_against_for_einvoice") or "").strip()
	if original:
		values = frappe.db.get_value(
			doc.doctype, original, ["custom_document_id", "posting_date"], as_dict=True
		)
		if (values.custom_document_id or "").startswith("inv_"):
			out.update(previous_invoice_source="ap", previous_document_id=values.custom_document_id)
		else:
			out.update(
				previous_invoice_source="external",
				previous_invoice_number=original[:MAX_NUMBER],
				previous_invoice_issue_date=str(values.posting_date),
			)
	elif external:
		out.update(previous_invoice_source="external", previous_invoice_number=external[:MAX_NUMBER])
	else:
		frappe.throw(_("Choose the invoice this credit note is for (Return Against)."))
	return out


# ------------------------------------------------------------------ the body
def build(doc, profile):
	"""(Wafeq path, request body) for a Sales Invoice, or a Purchase Invoice
	that this company issues on the supplier's behalf (self-billing)."""
	if len(doc.name) > MAX_NUMBER:
		frappe.throw(_("Invoice numbers can have at most {0} characters.").format(MAX_NUMBER))
	company_currency = frappe.db.get_value("Company", doc.company, "default_currency")
	if company_currency != "AED":
		frappe.throw(_("The company currency must be AED to send UAE e-invoices."))

	self_billed = doc.doctype == "Purchase Invoice"
	party_type = "Supplier" if self_billed else "Customer"
	party = frappe.get_cached_doc(party_type, doc.supplier if self_billed else doc.customer)
	name = doc.get("supplier_name") if self_billed else doc.get("customer_name")

	inclusive, charge_rows = read_tax_rows(doc)
	lines, discounts, groups = build_lines(doc, inclusive)
	charges = build_charges(charge_rows, groups)
	rounding = check_totals(doc, groups, charges)

	address = address_of(doc)
	abroad = profile.resolve_address_codes(address)[0] != "AE"
	party_body = party_json(party, name or party.name, address, profile, needs_identifier=not abroad)

	body = {
		"issue_date": str(doc.posting_date),
		"source_id": source_id(doc),
		"currency": doc.currency,
		"tax_amount_type": "TAX_EXCLUSIVE",
		"supplier" if self_billed else "customer": party_body,
		"line_items": lines,
	}
	if self_billed and not party_body.get("id"):
		frappe.throw(
			_("Supplier {0} needs a TRN or Peppol ID before you can self-bill it.").format(party.name)
		)
	if doc.currency != "AED":
		if dec(doc.conversion_rate) <= 0:
			frappe.throw(_("Enter the exchange rate to AED."))
		body["currency_exchange_rate"] = format(rnd(doc.conversion_rate, 6).normalize(), "f")
	if discounts:
		body["discounts"] = discounts
	if charges:
		body["charges"] = charges
	if rounding:
		body["payable_rounding_amount"] = str(rounding)
	reference = text(doc.get("custom_buyer_reference") or doc.get("po_no"), 128)
	if reference:
		body["buyer_reference"] = reference
	note = text(doc.get("custom_invoice_note"), 2000)
	if note and note not in ("Tax Invoice", "Tax Invoice Reporting"):  # the form's own default text
		body["notes"] = note

	add_scenarios(body, doc, party, party_body, lines, profile)
	if (
		"identifier" not in party_body
		and not party_body.get("id")
		and body["transaction_type_code"][EXPORT] != "1"
	):
		frappe.throw(_("{0} has no TRN, Peppol ID or other registration number.").format(party.name))

	prefix = "/self-billing" if self_billed else ""
	path = prefix + ("/credit-notes" if doc.get("is_return") else "/invoices")
	add_vat_date(body, doc, path)

	if doc.get("is_return"):
		body["credit_note_number"] = doc.name
		body.update(credit_note_fields(doc))
		return path, body

	body["invoice_number"] = doc.name
	body["due_date"] = str(doc.get("due_date") or doc.posting_date)
	body["payment_means"] = payment_means(doc)
	settled = advances(doc)
	if settled:
		body["preceding_invoices"] = settled
	return path, body
