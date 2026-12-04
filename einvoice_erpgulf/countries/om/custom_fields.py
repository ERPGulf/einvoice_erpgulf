"""Oman fields on Sales / Purchase Invoice and Item Tax Template, defined in code.

Installed by core/setup.py sync_country_fields() only when a Company is in
Oman. On the invoices they sit in column 2 of the E-Invoice section, hanging
off the shared column break (core/custom_fields.py).
"""

from einvoice_erpgulf.core.custom_fields import INVOICE_COLUMN

CREDIT_NOTE_REASONS = (
	"\nCAN - Cancellation\nVAT - VAT adjustment\nVAL - Value adjustment\nQTY - Quantity adjustment\nOTH - Other"
)
EXEMPTION_REASONS = "\n" + "\n".join(f"VATEX-OM-{n:02d}" for n in range(1, 13))
ZERO_RATING_REASONS = "\n" + "\n".join(f"VATZR-OM-{n:02d}" for n in range(1, 17))


def invoice_fields(doctype):
	code = {"fieldtype": "Select", "length": 64, "translatable": 0}
	return [
		{
			"fieldname": "e_inv_om_transaction_type",
			"label": "Oman Transaction Type Code",
			"fieldtype": "Data",
			"length": 64,
			"insert_after": INVOICE_COLUMN,
			"default": "00000000000000000000",
			"description": "BTOM-001: 20 characters of 0/1. All zeros = standard domestic invoice.",
			"translatable": 0,
		},
		{
			**code,
			"fieldname": "e_inv_om_credit_note_reason",
			"label": "Oman Credit Note Reason",
			"options": CREDIT_NOTE_REASONS,
			"insert_after": "e_inv_om_transaction_type",
			"depends_on": "eval:doc.is_return",
			"mandatory_depends_on": "eval:doc.is_return",
		},
		{
			**code,
			"fieldname": "e_inv_om_vat_exemption_reason",
			"label": "Oman VAT Exemption Reason",
			"options": EXEMPTION_REASONS,
			"insert_after": "e_inv_om_credit_note_reason",
			"description": "Required when VAT Category is E (no Item Tax Template)",
		},
		{
			**code,
			"fieldname": "e_inv_om_zero_rating_reason",
			"label": "Oman Zero Rating Reason",
			"options": ZERO_RATING_REASONS,
			"insert_after": "e_inv_om_vat_exemption_reason",
			"description": "Required when VAT Category is Z (no Item Tax Template)",
		},
	]


CUSTOM_FIELDS = {
	"Sales Invoice": invoice_fields("Sales Invoice"),
	"Purchase Invoice": invoice_fields("Purchase Invoice"),
	# Used for rows with this template; the invoice's own code is the fallback.
	"Item Tax Template": [
		{
			"fieldname": "e_inv_om_vat_exemption_reason",
			"label": "Oman VAT Exemption Reason",
			"fieldtype": "Select",
			"length": 64,
			"options": EXEMPTION_REASONS,
			"insert_after": "e_inv_vat_category",
			"translatable": 0,
		},
		{
			"fieldname": "e_inv_om_zero_rating_reason",
			"label": "Oman Zero Rating Reason",
			"fieldtype": "Select",
			"length": 64,
			"options": ZERO_RATING_REASONS,
			"insert_after": "e_inv_om_vat_exemption_reason",
			"translatable": 0,
		},
	],
}
