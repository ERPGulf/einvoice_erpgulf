"""Before an invoice is submitted: would Wafeq and the FTA rules accept it?

Asking first matters. The shared app sends on submit, and by then the invoice
is booked and can no longer be corrected in place."""

import frappe
from frappe import _

from einvoice_erpgulf.core.provider_settings import get_active_provider_settings
from einvoice_erpgulf.core.registry import get_adapter
from einvoice_erpgulf.countries.ae.providers.wafeq.adapter import PROVIDER, WafeqError, WafeqUnavailable


def will_be_sent(doc):
	company = frappe.db.get_value(
		"Company", doc.company, ["custom_einvoice_enabled", "custom_einvoice_provider"], as_dict=True
	)
	if not company or not company.custom_einvoice_enabled or company.custom_einvoice_provider != PROVIDER:
		return False
	field = "custom_submit_to_fta" if doc.doctype == "Sales Invoice" else "custom_submit_to_authority"
	return bool(doc.get(field))


def check_before_submit(doc, method=None):
	if not will_be_sent(doc):
		return
	try:
		get_adapter(get_active_provider_settings(doc.company)).check(doc)
	except WafeqError as e:
		frappe.throw(
			_("Wafeq would refuse this invoice, so it was not submitted:<br><br>{0}").format(
				frappe.utils.escape_html(str(e))
			),
			title=_("E-invoice check"),
		)
	except WafeqUnavailable as e:
		# An outage must not stop the business. Sending is retried, and can be repeated by hand.
		frappe.msgprint(
			_("The e-invoice check could not run: {0}").format(str(e)), indicator="orange", alert=True
		)
