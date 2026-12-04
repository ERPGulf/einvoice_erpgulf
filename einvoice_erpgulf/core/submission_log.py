"""E-Invoice Submission Log: one record per e-invoiced Sales or Purchase Invoice.

It holds what the invoice itself no longer stores: the provider's latest
submit and status replies, and the links to the e-invoice XML and PDF. The
invoice keeps only E-Invoice Status, Reporting Status and Document ID, and
lists its log under Connections.
"""

import json

import frappe

LOG_DOCTYPE = "E-Invoice Submission Log"


def _as_text(value):
	if value is None or isinstance(value, str):
		return value
	if isinstance(value, (dict, list)):
		return json.dumps(value, indent=4, default=str)
	return str(value)


def get_log_name(doctype, invoice_name):
	"""The invoice's log, the newest one if an older site has several."""
	return frappe.db.get_value(
		LOG_DOCTYPE,
		{"reference_doctype": doctype, "reference_name": invoice_name},
		"name",
		order_by="creation desc",
	)


def update_log(doctype, invoice_name, **values):
	"""Set fields on the invoice's log, creating it on first use. Responses
	given as dict or list are stored as JSON. Returns the log's name."""
	values = {key: _as_text(value) for key, value in values.items()}
	name = get_log_name(doctype, invoice_name)
	if name:
		log = frappe.get_doc(LOG_DOCTYPE, name)
		log.update(values)
		log.save(ignore_permissions=True)
	else:
		log = frappe.get_doc(
			{
				"doctype": LOG_DOCTYPE,
				"reference_doctype": doctype,
				"reference_name": invoice_name,
				**values,
			}
		)
		log.insert(ignore_permissions=True)
	return log.name


def get_log_values(doctype, invoice_name, fields):
	"""Values from the invoice's log as a dict; empty if it has no log yet."""
	name = get_log_name(doctype, invoice_name)
	if not name:
		return frappe._dict()
	return frappe.db.get_value(LOG_DOCTYPE, name, fields, as_dict=True) or frappe._dict()


def get_submit_response(doc):
	"""The provider's reply to the invoice's submission (text), or None."""
	return get_log_values(doc.doctype, doc.name, ["submit_response"]).get("submit_response")


def _add_log_to_connections(data, doctype):
	"""List the invoice's E-Invoice Submission Log under its Connections tab."""
	data.setdefault("non_standard_fieldnames", {})[LOG_DOCTYPE] = "reference_name"
	data.setdefault("dynamic_links", {})["reference_name"] = [doctype, "reference_doctype"]
	data.setdefault("transactions", []).append({"label": frappe._("E-Invoice"), "items": [LOG_DOCTYPE]})
	return data


# override_doctype_dashboards hooks
def sales_invoice_dashboard(data):
	return _add_log_to_connections(data, "Sales Invoice")


def purchase_invoice_dashboard(data):
	return _add_log_to_connections(data, "Purchase Invoice")
