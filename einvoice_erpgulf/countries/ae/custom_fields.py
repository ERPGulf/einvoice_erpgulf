"""UAE fields on Sales / Purchase Invoice, Item Tax Template, Customer and
Supplier, defined in code.

Installed by core/setup.py sync_country_fields() only when a Company is in
the United Arab Emirates. On the invoices they sit in column 2 of the
E-Invoice section, hanging off the shared column break (core/custom_fields.py).
"""

from einvoice_erpgulf.core.custom_fields import INVOICE_COLUMN, LEGAL_REGISTRATION_TYPES

TRANSACTION_TYPES = (
	"\n1XXXXXX : Free trade zone transaction\nX1XXXXX : Deemed supply transaction"
	"\nXX1XXXX : Margin scheme transaction\nXXX1XXX : Summary tax invoice"
	"\nXXXX1XX : Continuous / repeated supply\nXXXXX1X : Disclosed agent billing"
	"\nXXXXXX1 : E-commerce supply\nXXXXXXX1 : Export transaction"
)
EXEMPTION_REASONS = (
	"DL8.46.1 - Certain financial services\nDL8.46.2 - Supply of residential units (lease or sale)"
	"\nDL8.46.3 - Bare land\nDL8.46.4 - Local passenger transport"
)
RCM_NATURES = (
	"DL8.48.8.2 - Electronic Devices\nDL8.48.8.1 - Gold and Diamonds\nDL8.48.3.1 - Crude or refined oil"
	"\nDL8.48.3.2 - Unprocessed or processed natural gas\nDL8.48.3.3 - Pure hydrocarbons"
)
CREDIT_NOTE_REASONS = (
	"DL8.61.1.A-Cancellation\nDL8.61.1.B-Amendment\nDL8.61.1.C-Supplier\nDL8.61.1.D-Buyer\nDL8.61.1.E-Amounts\nVD-Void"
)
FREQUENCIES = "DLY\nWKY\nQ15\nMTH\nQ45\nQ60\nQTR\nHYR\nYRL\nOTH"


def invoice_fields(doctype):
	sales = doctype == "Sales Invoice"
	code = {"fieldtype": "Select", "length": 64, "translatable": 0}

	def uae_only(condition=None):
		"""On Sales Invoice, also hide the field on an Oman Company's invoice: a
		site with UAE and Oman Companies has both countries' fields installed."""
		if not sales:
			return condition and f"eval:{condition}"
		not_oman = "doc.e_inv_company_country!='Oman'"
		return f"eval:{condition} && {not_oman}" if condition else f"eval:{not_oman}"

	return [
		{
			**code,
			"fieldname": "e_inv_transaction_type",
			"label": "Invoice Transaction Type Code",
			"options": TRANSACTION_TYPES,
			"insert_after": INVOICE_COLUMN,
			"depends_on": uae_only(),
			"no_copy": int(sales),
		},
		{
			**code,
			"fieldname": "e_inv_vat_exemption_reason",
			"label": "VAT Exemption Reason Code",
			"options": EXEMPTION_REASONS,
			"insert_after": "e_inv_transaction_type",
			"depends_on": uae_only('doc.e_inv_vat_category=="E - Exempt from tax"'),
			"no_copy": 1,
		},
		{
			**code,
			"fieldname": "e_inv_rcm_nature",
			"label": "RCM Nature Code",
			"options": RCM_NATURES,
			"insert_after": "e_inv_vat_exemption_reason",
			"depends_on": uae_only('doc.e_inv_vat_category=="AE - VAT Reverse Charge"'),
			"no_copy": int(sales),
		},
		{
			**code,
			"fieldname": "e_inv_credit_note_reason",
			"label": "Credit Note Reason Code",
			"options": CREDIT_NOTE_REASONS,
			"insert_after": "e_inv_rcm_nature",
			"depends_on": uae_only("doc.is_return==1"),
		},
		{
			**code,
			"fieldname": "e_inv_billing_frequency",
			"label": "Frequency Billing Code List",
			"options": FREQUENCIES,
			"insert_after": "e_inv_credit_note_reason",
			"description": "Invoice period frequency: how often this supply is billed. Choose OTH and fill Invoice Note for any other frequency.",
		},
	]


def party_fields():
	"""The E-Invoicing section on Customer and Supplier, after the Details tab's
	first section: how the party is registered (Trade License, Emirates ID, and
	so on) and its free zone beneficiary ID."""
	trade_license = 'eval:doc.e_inv_legal_registration_identifier_type == "Commercial/Trade license"'
	return [
		{
			"fieldname": "e_inv_section",
			"label": "E-Invoicing",
			"fieldtype": "Section Break",
			"insert_after": "image",
		},
		{
			"fieldname": "e_inv_legal_registration_identifier_type",
			"label": "Legal Registration Identifier Type",
			"fieldtype": "Select",
			"options": LEGAL_REGISTRATION_TYPES,
			"insert_after": "e_inv_section",
		},
		{
			"fieldname": "e_inv_legal_registration_authority",
			"label": "Legal Registration Authority",
			"fieldtype": "Data",
			"insert_after": "e_inv_legal_registration_identifier_type",
			"depends_on": trade_license,
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_column",
			"fieldtype": "Column Break",
			"insert_after": "e_inv_legal_registration_authority",
		},
		{
			"fieldname": "e_inv_fz_beneficiary_id",
			"label": "FZ Beneficiary ID",
			"fieldtype": "Data",
			"insert_after": "e_inv_column",
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_trade_license_number",
			"label": "Trade License Number",
			"fieldtype": "Data",
			"insert_after": "e_inv_fz_beneficiary_id",
			"depends_on": trade_license,
			"translatable": 0,
		},
	]


CUSTOM_FIELDS = {
	"Customer": party_fields(),
	"Supplier": party_fields(),
	"Sales Invoice": invoice_fields("Sales Invoice"),
	"Purchase Invoice": invoice_fields("Purchase Invoice"),
	# Used for rows with this template; the invoice's own code is the fallback.
	"Item Tax Template": [
		{
			"fieldname": "e_inv_vat_exemption_reason",
			"label": "VAT Exemption Reason Code",
			"fieldtype": "Select",
			"length": 64,
			"options": EXEMPTION_REASONS,
			"insert_after": "e_inv_vat_category",
			"depends_on": 'eval:doc.e_inv_vat_category=="E - Exempt from tax"',
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_rcm_nature",
			"label": "RCM Nature Code",
			"fieldtype": "Select",
			"length": 64,
			"options": RCM_NATURES,
			"insert_after": "e_inv_vat_exemption_reason",
			"depends_on": 'eval:doc.e_inv_vat_category=="AE - VAT Reverse Charge"',
			"translatable": 0,
		},
	],
}
