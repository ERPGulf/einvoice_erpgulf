"""Events from Wafeq. Signed in the Standard Webhooks format."""

import base64
import binascii
import hashlib
import hmac
import json
import time

import frappe
from frappe.rate_limiter import rate_limit

from einvoice_erpgulf.core.registry import get_adapter
from einvoice_erpgulf.countries.ae.providers.wafeq.adapter import PROVIDER

SETTINGS = "E-Invoice Provider Settings"
TOLERANCE_SEC = 5 * 60
OUTGOING = ("document.sent", "document.status", "document.reported")
INCOMING = "document.received"


def verify(secret, message_id, timestamp, signatures, raw):
	"""HMAC-SHA256 over id.timestamp.body, on the bytes exactly as received."""
	if not (secret and message_id and timestamp and signatures):
		return False
	try:
		if abs(time.time() - int(timestamp)) > TOLERANCE_SEC:
			return False
		key = base64.b64decode(secret.strip().removeprefix("whsec_"), validate=True)
	except (ValueError, binascii.Error):
		return False
	signed = f"{message_id}.{timestamp}.".encode() + raw
	expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest())
	for part in signatures.split():
		version, _sep, value = part.partition(",")
		if version == "v1" and hmac.compare_digest(expected, value.encode()):
			return True
	return False


def _signed_by(raw):
	"""Which of our Wafeq rows this event belongs to; None when unsigned."""
	header = frappe.get_request_header
	for name in frappe.get_all(SETTINGS, filters={"provider": PROVIDER, "enabled": 1}, pluck="name"):
		secret = frappe.get_doc(SETTINGS, name).get_password("webhook_secret", raise_exception=False)
		if verify(
			secret, header("webhook-id"), header("webhook-timestamp"), header("webhook-signature"), raw
		):
			return name
	return None


@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: guest-whitelisted-method
@rate_limit(limit=600, seconds=60)
def listener():
	"""Check, record, answer. The work itself happens in the background."""
	raw = frappe.request.get_data()
	row = _signed_by(raw)
	if not row:
		# Not logged: anyone on the internet can reach this address.
		frappe.local.response.http_status_code = 401
		return {"acknowledged": False}
	try:
		event = json.loads(raw)
		data = event.get("data") or {}
		assert isinstance(data, dict)
	except (ValueError, AttributeError, AssertionError):
		frappe.local.response.http_status_code = 400
		return {"acknowledged": False}

	frappe.get_doc(
		{
			"doctype": "E-Invoice Webhook Log",
			"webhook_response": raw.decode("utf-8", "replace"),
			"document_id": data.get("document_id"),
			"participant_id": event.get("participant_id"),
			"event_type": event.get("type"),
			"invoice_number": data.get("invoice_number"),
			"status": "test" if event.get("test") else "accepted",
			"exchange_status": data.get("delivery_status"),
			"reporting_status": data.get("tax_authority_status"),
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit

	# Wafeq's portal can make a test bill: test is true, but the document is real.
	if data.get("document_id") and (not event.get("test") or event.get("type") == INCOMING):
		frappe.enqueue(
			"einvoice_erpgulf.countries.ae.providers.wafeq.webhook.process",
			queue="short",
			settings=row,
			event_type=event.get("type"),
			data=data,
		)
	return {"acknowledged": True}


def process(settings, event_type, data):
	"""The event only says "look again". The state is read from Wafeq, so
	events that arrive twice or in the wrong order do no harm."""
	try:
		if event_type in OUTGOING:
			refresh(data["document_id"])
		elif event_type == INCOMING:
			from einvoice_erpgulf.countries.ae.providers.wafeq.incoming import store

			store(get_adapter(frappe.get_doc(SETTINGS, settings)), data["document_id"], data)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(frappe.get_traceback(), f"Wafeq event {event_type}")


def refresh(document_id):
	from einvoice_erpgulf.core.status_sync import refresh_invoice_status

	for doctype in ("Sales Invoice", "Purchase Invoice"):
		name = frappe.db.get_value(doctype, {"custom_document_id": document_id}, "name")
		if name:
			return refresh_invoice_status(doctype, name)
