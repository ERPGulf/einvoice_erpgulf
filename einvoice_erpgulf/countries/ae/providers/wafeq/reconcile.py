"""Hourly comparison with Wafeq's own list, covering the last seven days.

Catches three things the webhooks and the five-minute poll can miss:
an invoice Wafeq accepted while its answer got lost, a report that changed
after it was final, and a supplier invoice whose event never arrived."""

import frappe

from einvoice_erpgulf.core.registry import get_adapter
from einvoice_erpgulf.countries.ae.providers.wafeq.adapter import PROVIDER
from einvoice_erpgulf.countries.ae.providers.wafeq.incoming import DOCTYPE, store
from einvoice_erpgulf.countries.ae.providers.wafeq.webhook import SETTINGS, refresh

KINDS = {"SI": "Sales Invoice", "PI": "Purchase Invoice"}


def reconcile_all():
	for row in frappe.get_all(
		SETTINGS, filters={"provider": PROVIDER, "enabled": 1}, fields=["name", "company"]
	):
		if frappe.db.get_value("Company", row.company, "custom_einvoice_enabled") != 1:
			continue
		if frappe.db.get_value("Company", row.company, "custom_einvoice_provider") != PROVIDER:
			continue
		for step in (outgoing, incoming):
			try:
				step(get_adapter(frappe.get_doc(SETTINGS, row.name)))
			except Exception:
				frappe.db.rollback()
				frappe.log_error(frappe.get_traceback(), f"Wafeq reconcile {step.__name__} - {row.company}")


def _owner(adapter, item):
	kind, _sep, name = (item.get("source_id") or "").partition(":")
	doctype = KINDS.get(kind)
	if not doctype or item.get("invoice_number") != name:
		return None
	doc = frappe.db.get_value(
		doctype,
		{"name": name, "docstatus": 1, "company": adapter.settings.company},
		["name", "custom_document_id", "custom_reporting_status"],
		as_dict=True,
	)
	if doc:
		doc.doctype = doctype
	return doc


def outgoing(adapter):
	newest = {}
	for item in adapter.recent("outbound"):
		key = item.get("source_id")
		if key and (item.get("created_at") or "") >= (newest.get(key, {}).get("created_at") or ""):
			newest[key] = item
	for item in newest.values():
		doc = _owner(adapter, item)
		if not doc:
			continue
		if doc.custom_document_id != item["id"]:
			frappe.db.set_value(
				doc.doctype,
				doc.name,
				{
					"custom_document_id": item["id"],
					"custom_einvoice_status": "Success",
					"custom_reporting_status": "pending",
				},
				update_modified=False,
			)
			refresh(item["id"])
		elif adapter.get_status_from_document_status(item) != (doc.custom_reporting_status or "").lower():
			refresh(item["id"])


def incoming(adapter):
	for item in adapter.recent("inbound"):
		if frappe.db.exists(DOCTYPE, {"document_id": item["id"]}):
			continue
		try:
			store(
				adapter,
				item["id"],
				{k: item.get(k) for k in ("id", "invoice_number", "seller_id", "currency")},
			)
		except Exception:
			# One unreadable document must not hold back the others
			frappe.db.rollback()
			frappe.log_error(frappe.get_traceback(), f"Wafeq incoming {item['id']}")
