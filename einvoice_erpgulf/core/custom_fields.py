"""Fields this app adds to ERPNext doctypes, defined in code.

They are created by Frappe's create_custom_fields() on install and migrate,
which marks them system-generated: they behave like standard fields and
cannot be edited or deleted from Customize Form.

The e-invoicing fields on the invoices, items, Item Tax Template, Mode of
Payment, Company, Customer and Supplier are defined here or, for one country
only, in countries/<cc>/custom_fields.py, and every field name starts with
e_inv_. Values of the older custom_* fixture fields are copied across on
migrate (core/setup.py FIELD_MOVES).

Invoice layout, the same on both invoices: the E-Invoice section sits on the
Details tab just before Accounting Dimensions. Column 1 holds the shared
fields; each country's codes hang off the shared column break, so a field
never depends on another country's field being installed.

Short values get "length": 64, the smallest column Frappe creates. A Data or
Select field is a varchar(140) by default, about 560 of the 65,535 bytes a
row may use; at 64 it takes about 260. Sales Invoice is shared with ERPNext
and every other installed app.
"""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

ITEM_TYPES = "\nG - Goods\nS - Services\nB - Both"
PAYMENT_MEANS = (
	"1 - Instrument not defined\n10 - Cash\n20 - Cheque\n30 - Credit transfer\n31 - Debit transfer"
	"\n42 - Payment to bank account\n48 - Bank card\n49 - Direct debit\n55 - Debit card\n58 - SEPA credit transfer"
)
MODE_OF_PAYMENT_MEANS = PAYMENT_MEANS.replace("\n55 ", "\n54 - Credit card\n55 ") + "\n68 - Online payment service"
# Column break of the invoice's E-Invoice section; country codes anchor on it.
INVOICE_COLUMN = "e_inv_column"
# Legal registration type of a Company, Customer or Supplier (BTAE-15/16).
LEGAL_REGISTRATION_TYPES = "Commercial/Trade license\nEmirates ID\nPassport\nCabinet decision"
VAT_CATEGORIES = "S - Standard rated\nZ - Zero rated\nE - Exempt from tax\nAE - VAT Reverse Charge\nO - Not subject to VAT\nN - Margin scheme"

GOODS = 'eval:["G - Goods", "B - Both"].includes(doc.e_inv_item_type)'
SERVICES = 'eval:["S - Services", "B - Both"].includes(doc.e_inv_item_type)'


def status_fields(insert_after):
	"""E-Invoice Status, Reporting Status and Document ID, shown under the party name."""
	return [
		{
			"fieldname": "e_inv_status",
			"label": "E-Invoice Status",
			"fieldtype": "Data",
			"length": 64,
			"insert_after": insert_after,
			"default": "Not Submitted",
			"read_only": 1,
			"in_list_view": 1,
			"allow_on_submit": 1,
			"no_copy": 1,
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_reporting_status",
			"label": "Reporting Status",
			"fieldtype": "Data",
			"length": 64,
			"insert_after": "e_inv_status",
			"read_only": 1,
			"in_list_view": 1,
			"allow_on_submit": 1,
			"no_copy": 1,
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_document_id",
			"label": "Document ID",
			"fieldtype": "Data",
			"insert_after": "e_inv_reporting_status",
			"default": "Not Submitted",
			"read_only": 1,
			"allow_on_submit": 1,
			"no_copy": 1,
			"translatable": 0,
		},
	]


def invoice_section(doctype):
	"""The E-Invoice section on the Details tab, column 1 and the column break
	that countries/<cc>/custom_fields.py anchor their codes on."""
	sales = doctype == "Sales Invoice"
	section, column_break = "e_inv_section", INVOICE_COLUMN
	fields = [
		{
			"fieldname": section,
			"label": "E-Invoice",
			"fieldtype": "Section Break",
			"insert_after": "has_subcontracted" if sales else "bill_date",
		},
		{
			"fieldname": "e_inv_vat_category",
			"label": "Default VAT Category" if sales else "VAT Category",
			"fieldtype": "Select",
			"length": 64,
			"options": VAT_CATEGORIES,
			"insert_after": section,
			"translatable": 0,
			**(
				{
					"default": "S - Standard rated",
					"description": "Used only for item rows without an Item Tax Template. Each row's own VAT Category is shown on the row.",
				}
				if sales
				else {}
			),
		},
		{
			"fieldname": "e_inv_note",
			"label": "Invoice Note",
			"fieldtype": "Small Text",
			"insert_after": "e_inv_vat_category",
			"default": "Tax Invoice" if sales else "Tax Invoice Reporting",
			"depends_on": 'eval:doc.e_inv_billing_frequency == "OTH"',
		},
	]
	if not sales:
		fields.append(
			{
				"fieldname": "e_inv_payment_means",
				"label": "Payment Means Codes",
				"fieldtype": "Select",
				"length": 64,
				"options": PAYMENT_MEANS,
				"insert_after": "e_inv_note",
				"translatable": 0,
			}
		)
	fields.append(
		{
			"fieldname": column_break,
			"fieldtype": "Column Break",
			"insert_after": fields[-1]["fieldname"],
		}
	)
	return fields


def party_fields(doctype):
	"""Peppol ID and the party's own e-invoicing setting, in column 2 of the
	Details tab's first section, under Territory (Customer) or Country
	(Supplier) and above Image."""
	sales = doctype == "Customer"
	return [
		{
			"fieldname": "e_inv_peppol_id",
			"label": "Peppol ID",
			"fieldtype": "Data",
			"insert_after": "territory" if sales else "country",
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_is_b2c_customer",
			"label": "Is B2C Customer",
			"fieldtype": "Check",
			"insert_after": "e_inv_peppol_id",
		}
		if sales
		else {
			"fieldname": "e_inv_marmin_profile_id",
			"label": "Marmin Profile ID",
			"fieldtype": "Data",
			"insert_after": "e_inv_peppol_id",
			"description": "Only when this party is also on Marmin. Leave blank otherwise.",
			"translatable": 0,
		},
	]


def item_row_fields(insert_after):
	"""Item Type, HS Code and SAC Code on an invoice row, copied from the Item."""
	return [
		{
			"fieldname": "e_inv_item_type",
			"label": "Item Type",
			"fieldtype": "Select",
			"length": 64,
			"options": ITEM_TYPES,
			"insert_after": insert_after,
			"fetch_from": "item_code.e_inv_item_type",
			"read_only": 1,
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_hs_code",
			"label": "HS Code",
			"fieldtype": "Data",
			"length": 64,
			"insert_after": "e_inv_item_type",
			"fetch_from": "item_code.e_inv_hs_code",
			"depends_on": GOODS,
			"read_only": 1,
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_sac_code",
			"label": "SAC Code",
			"fieldtype": "Data",
			"length": 64,
			"insert_after": "e_inv_hs_code",
			"fetch_from": "item_code.e_inv_sac_code",
			"depends_on": SERVICES,
			"read_only": 1,
			"translatable": 0,
		},
	]


CUSTOM_FIELDS = {
	"Item": [
		# Own section on the Details tab, so these don't mix with other apps'
		# fields that also sit under Item Group.
		{
			"fieldname": "e_inv_section",
			"label": "E-Invoicing",
			"fieldtype": "Section Break",
			"insert_after": "asset_naming_series",
		},
		{
			"fieldname": "e_inv_item_type",
			"label": "Item Type",
			"fieldtype": "Select",
			"length": 64,
			"options": ITEM_TYPES,
			"insert_after": "e_inv_section",
			"description": "Goods or Services, sent on e-invoices. Defaults from Maintain Stock on a new Item.",
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_column",
			"fieldtype": "Column Break",
			"insert_after": "e_inv_item_type",
		},
		{
			"fieldname": "e_inv_hs_code",
			"label": "HS Code",
			"fieldtype": "Data",
			"length": 64,
			"insert_after": "e_inv_column",
			"depends_on": GOODS,
			"description": "Customs tariff (HS) code for goods.",
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_sac_code",
			"label": "SAC Code",
			"fieldtype": "Data",
			"length": 64,
			"insert_after": "e_inv_hs_code",
			"depends_on": SERVICES,
			"description": "Service accounting (SAC) code for services.",
			"translatable": 0,
		},
	],
	"Item Tax Template": [
		{
			"fieldname": "e_inv_vat_category",
			"label": "VAT Category",
			"fieldtype": "Select",
			"length": 64,
			"options": VAT_CATEGORIES,
			"insert_after": "disabled",
			"description": "The tax category sent on e-invoices for rows using this template.",
			"translatable": 0,
		},
	],
	"Sales Invoice": [
		*status_fields("customer_name"),
		# The Company's country, fetched onto the invoice so a field's depends_on
		# can hide one country's codes on another country's invoices (see
		# countries/ae/custom_fields.py).
		{
			"fieldname": "e_inv_company_country",
			"label": "Company Country",
			"fieldtype": "Data",
			"length": 64,
			"insert_after": "tax_id",
			"fetch_from": "company.country",
			"hidden": 1,
			"read_only": 1,
			"allow_on_submit": 1,
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_skip_credit_note_validation",
			"label": "Skip Validation for Credit Note",
			"fieldtype": "Check",
			"insert_after": "is_return",
			"depends_on": "eval:doc.is_return == 1",
		},
		{
			"fieldname": "e_inv_return_against",
			"label": "Return Against for E-Invoice",
			"fieldtype": "Data",
			"insert_after": "return_against",
			"depends_on": "eval:doc.is_return == 1 && !doc.return_against",
			"description": "The original invoice's number, for a credit note against an invoice that is not in ERPNext.",
		},
		{
			"fieldname": "e_inv_buyer_reference",
			"label": "Buyer Reference",
			"fieldtype": "Data",
			"insert_after": "po_no",
			"description": "BT-10. Required by Peppol BIS 3.0 when no purchase order number is given",
			"translatable": 0,
		},
		*invoice_section("Sales Invoice"),
	],
	"Sales Invoice Item": [
		*item_row_fields("item_code"),
		{
			"fieldname": "e_inv_vat_category",
			"label": "VAT Category",
			"fieldtype": "Select",
			"length": 64,
			"options": VAT_CATEGORIES,
			"insert_after": "item_tax_template",
			"fetch_from": "item_tax_template.e_inv_vat_category",
			"read_only": 1,
			"description": "From the row's Item Tax Template. The tax category sent for this line.",
			"translatable": 0,
		},
	],
	"Purchase Invoice": [
		*status_fields("supplier_name"),
		{
			"fieldname": "e_inv_submit_to_authority",
			"label": "Submit to Tax Authority",
			"fieldtype": "Check",
			"insert_after": "column_break1",
			"allow_on_submit": 1,
		},
		*invoice_section("Purchase Invoice"),
	],
	"Purchase Invoice Item": item_row_fields("item_name"),
	"Mode of Payment": [
		{
			"fieldname": "e_inv_payment_means",
			"label": "Payment Means Codes",
			"fieldtype": "Select",
			"length": 64,
			"options": MODE_OF_PAYMENT_MEANS,
			"insert_after": "mode_of_payment",
			"description": "Sent on e-invoices paid with this Mode of Payment.",
			"translatable": 0,
		},
	],
	# Frappe moves a Section Break anchored on a Column Break to the end of that
	# column. Anchored on cb0 it closes Company's Details section, after Parent
	# Company (v15) or Reporting Currency (v16), before Address & Contact.
	"Company": [
		{
			"fieldname": "e_inv_section",
			"label": "E-Invoicing",
			"fieldtype": "Section Break",
			"insert_after": "cb0",
		},
		{
			"fieldname": "e_inv_legal_registration_identifier_type",
			"label": "Legal Registration Identifier Type",
			"fieldtype": "Select",
			"options": LEGAL_REGISTRATION_TYPES,
			"insert_after": "e_inv_section",
			"no_copy": 1,
		},
		{
			"fieldname": "e_inv_trade_license_number",
			"label": "Legal Registration Number",
			"fieldtype": "Data",
			"insert_after": "e_inv_legal_registration_identifier_type",
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_column",
			"fieldtype": "Column Break",
			"insert_after": "e_inv_trade_license_number",
		},
		{
			"fieldname": "e_inv_legal_registration_authority",
			"label": "Legal Registration Authority",
			"fieldtype": "Data",
			"insert_after": "e_inv_column",
			"translatable": 0,
		},
	],
	"Customer": party_fields("Customer"),
	"Supplier": party_fields("Supplier"),
}


def get_all_custom_fields():
	return CUSTOM_FIELDS


def create_fields(fields):
	create_custom_fields(fields, ignore_validate=True, update=True)


def make_custom_fields():
	create_fields(get_all_custom_fields())
