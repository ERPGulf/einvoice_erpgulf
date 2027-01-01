"""Wafeq FZ-LLC, UAE Accredited Service Provider.

Base URL: https://api.wafeq.com/ae/v1 (Sandbox and Live; the API key decides)
Docs:     https://docs.wafeq.com/uae-einvoicing
OpenAPI:  https://api.wafeq.com/ae/v1/openapi.json

payload.py builds the request, webhook.py receives events, incoming.py imports
supplier invoices, checks.py asks Wafeq before submit, reconcile.py runs hourly.
"""

import hashlib
import json
import time

import frappe
import requests
from frappe import _
from frappe.utils import add_days, now_datetime, nowdate
from lxml import etree

from einvoice_erpgulf.core.base import BaseAdapter
from einvoice_erpgulf.countries.ae.providers.wafeq import payload

PROVIDER = "Wafeq FZ-LLC"
DEFAULT_BASE_URL = "https://api.wafeq.com/ae/v1"
ALLOWED_HOST = "https://api.wafeq.com/"
TIMEOUT = 40
LISTS = ("/invoices", "/credit-notes", "/self-billing/invoices", "/self-billing/credit-notes")
SCOPES = ("invoices:write", "invoices:read", "inbound:read")

# Wafeq tdd_status (the report to the FTA) -> custom_reporting_status
REPORTING = {"reporting": "pending"}  # every other value is stored as it is
ACCEPTED = ("queued", "reporting_only", "delivered")
# Wafeq took the report back, so the same number may be sent again, corrected
RECOVERABLE = ("withdrawn", "original_rejected")
DELIVERY_PROBLEMS = ("rejected", "failed", "attention_required")


class WafeqError(frappe.ValidationError):
	"""Wafeq answered, and the answer is no."""


class WafeqUnavailable(frappe.ValidationError):
	"""No usable answer: network trouble, rate limit or an outage at Wafeq."""


def _json(r):
	try:
		return r.json()
	except ValueError:
		return {"error": (r.text or "")[:500]}


def unwrap(content):
	"""The e-invoice itself. Delivered documents can come inside the Peppol
	message envelope (StandardBusinessDocument)."""
	parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
	try:
		root = etree.fromstring(content, parser)
	except etree.XMLSyntaxError:
		raise WafeqError(_("Wafeq returned something that is not an e-invoice.")) from None
	if etree.QName(root).localname == "StandardBusinessDocument":
		inner = [
			n
			for n in root
			if isinstance(n.tag, str) and etree.QName(n).localname in ("Invoice", "CreditNote")
		]
		if not inner:
			raise WafeqError(_("The Peppol message has no invoice inside."))
		root = inner[0]
	return etree.tostring(root, encoding="unicode")


def explain(body):
	"""One readable text out of any of Wafeq's five error shapes."""
	if not isinstance(body, dict):
		return str(body)[:500]
	detail = body.get("detail")
	if isinstance(detail, dict):
		return detail.get("message") or detail.get("code") or json.dumps(detail)[:500]
	if isinstance(detail, list):
		return "; ".join(
			f"{'.'.join(str(p) for p in d.get('loc', [])[1:])}: {d.get('msg')}"
			for d in detail
			if isinstance(d, dict)
		)
	if detail:
		return str(detail)
	problems = body.get("errors") or body.get("validation_errors") or []
	if problems:
		return "; ".join(
			str(p.get("message") or p.get("code")) if isinstance(p, dict) else str(p) for p in problems
		)
	return str(body.get("error") or body.get("status") or _("No reason given"))


def error_code(body):
	if not isinstance(body, dict):
		return None
	detail = body.get("detail")
	return detail.get("code") if isinstance(detail, dict) else body.get("status")


def document_id_of(doc):
	"""The field's default text is 'Not Submitted', which is not an ID."""
	value = doc.get("custom_document_id") or ""
	return value if value.startswith("inv_") else None


class WafeqAdapter(BaseAdapter):
	AUTO_FETCH_DOCUMENTS_ON_SUBMIT = False  # sent in the background; fetched once reported
	FINAL_REPORTING_STATUSES = ("reported", "rejected", "failed", "withdrawn")

	# ---------------------------------------------------------- connection
	def get_base_url(self):
		url = super().get_base_url() or DEFAULT_BASE_URL
		if not f"{url}/".startswith(ALLOWED_HOST):
			frappe.throw(_("The Wafeq Base URL must be {0}").format(DEFAULT_BASE_URL))
		return url

	def _api_key(self):
		key = (self.settings.get_password("api_key", raise_exception=False) or "").strip()
		if not key:
			frappe.throw(_("Enter the Wafeq API Key on E-Invoice Provider Settings."))
		environment = self.settings.get("custom_environment")
		if environment == "Production" and not key.startswith("pk_live_"):
			frappe.throw(_("The environment is Production, but this is not a Live Wafeq key."))
		if environment != "Production" and key.startswith("pk_live_"):
			frappe.throw(
				_("This is a Live Wafeq key. Set the environment to Production, or use the Sandbox key.")
			)
		return key

	def _tin(self):
		raw = (self.settings.get("participant_id") or self.settings.get("trn") or "").split(":")[-1]
		tin = "".join(c for c in raw if c.isdigit())[:10]
		if len(tin) != 10:
			frappe.throw(
				_("Enter the Participant ID on E-Invoice Provider Settings: 0235: and the 10-digit TIN.")
			)
		return tin

	def _http(self, method, path, headers=None, **kwargs):
		base = {"Authorization": f"Api-Key {self._api_key()}", "Accept": "application/json"}
		try:
			return requests.request(
				method,
				f"{self.get_base_url()}{path}",
				headers={**base, **(headers or {})},
				timeout=TIMEOUT,
				allow_redirects=False,
				**kwargs,
			)
		except requests.RequestException as e:
			raise WafeqUnavailable(_("Wafeq did not answer ({0}).").format(type(e).__name__)) from None

	def _grant(self, refresh=False):
		"""Wafeq's own IDs for our company, looked up by TIN and remembered."""
		tin = self._tin()
		key_hash = hashlib.sha256(self._api_key().encode()).hexdigest()[:12]
		cache_key = f"wafeq_grant:{self.settings.name}:{tin}:{key_hash}"
		grant = None if refresh else frappe.cache.get_value(cache_key)
		if grant:
			return grant
		r = self._http("GET", "/grants")
		body = _json(r)
		if r.status_code == 401:
			raise WafeqError(_("Wafeq did not accept the API Key."))
		if r.status_code >= 500 or r.status_code == 429:
			raise WafeqUnavailable(explain(body))
		if not r.ok or not isinstance(body, list):
			raise WafeqError(explain(body))
		mine = [g for g in body if g.get("tin") == tin and not g.get("revoked_at")]
		mine.sort(key=lambda g: len(set(SCOPES) & set(g.get("scopes") or [])), reverse=True)
		if not mine:
			raise WafeqError(_("TIN {0} is not connected to this Wafeq account.").format(tin))
		grant = {
			k: mine[0].get(k)
			for k in ("grant_id", "taxpayer_id", "taxpayer_name", "taxpayer_status", "scopes")
		}
		frappe.cache.set_value(cache_key, grant, expires_in_sec=6 * 3600)
		return grant

	def get_auth_headers(self, extra=None):
		grant = self._grant()
		return {
			"Authorization": f"Api-Key {self._api_key()}",
			"x-ae-taxpayer-id": grant["taxpayer_id"],
			"x-ae-grant-id": grant["grant_id"],
			**(extra or {}),
		}

	def request(self, method, path, headers=None, **kwargs):
		r = self._http(method, path, headers=self.get_auth_headers(headers), **kwargs)
		if r.status_code in (403, 404) and path.count("/") == 1:  # reconnected at Wafeq: new IDs
			self._grant(refresh=True)
			r = self._http(method, path, headers=self.get_auth_headers(headers), **kwargs)
		return r

	def get_json(self, path, **kwargs):
		r = self.request("GET", path, **kwargs)
		body = _json(r)
		if r.status_code >= 500 or r.status_code == 429:
			raise WafeqUnavailable(explain(body))
		if not r.ok:
			raise WafeqError(explain(body))
		return body

	# ---------------------------------------------------------- settings buttons
	def verify_auth(self):
		response = None
		try:
			grant = self._grant(refresh=True)
			missing = [s for s in SCOPES if s not in (grant.get("scopes") or [])]
			response = self.get_json("/settings/profile")
			profile = response.get("profile") or {}
			ok = not missing and (grant.get("taxpayer_status") or "active") == "active"
			message = _("Connected to Wafeq {0} as {1}, TRN {2}.").format(
				response.get("environment"), profile.get("legal_name"), profile.get("vat_number")
			)
			if missing:
				message += " " + _("Missing permission: {0}. Connect the company to Wafeq again.").format(
					", ".join(missing)
				)
			elif not ok:
				message += " " + _("The connection is {0}, not active.").format(grant.get("taxpayer_status"))
		except frappe.ValidationError as e:
			ok, message = False, str(e)
		self.settings.db_set("last_test_status", "Passed" if ok else "Failed")
		self.settings.db_set("last_test_on", now_datetime())
		return {"status": "success" if ok else "error", "message": message, "response": response}

	def get_participant_details(self):
		return {"response": self.get_json("/settings/profile")}

	def lookup_peppol_id(self, peppol_id):
		return self.get_json(f"/recipients/{requests.utils.quote(peppol_id, safe=':')}/reachability")

	# ---------------------------------------------------------- check
	def check(self, doc):
		"""Wafeq's own check. Keeps nothing and reports nothing."""
		path, body = payload.build(doc, self.profile)
		r = self.request("POST", f"{path}/validate", json=body)
		answer = _json(r)
		if r.status_code >= 500 or r.status_code == 429:
			raise WafeqUnavailable(explain(answer))
		if not r.ok or not answer.get("valid"):
			raise WafeqError(explain(answer))
		return answer

	# ---------------------------------------------------------- send
	def _idempotency_key(self, doc, body):
		"""Same document -> same key, so a retry can never send it twice.
		Wafeq also replays a stored refusal for the same key; once we have
		read a refusal, the key moves on so a new attempt is really made."""
		last = {}
		try:
			last = json.loads(doc.get("custom_submit_response") or "{}")
		except ValueError:
			pass
		attempt = last.get("_refused_key", "") if isinstance(last, dict) else ""
		raw = "|".join(
			[frappe.local.site, doc.doctype, doc.name, attempt, json.dumps(body, sort_keys=True, default=str)]
		)
		return "erpnext-" + hashlib.sha256(raw.encode()).hexdigest()[:48]

	def find_sent(self, doc):
		"""Look for this invoice in Wafeq's list by our own reference."""
		listing = "/self-billing" if doc.doctype == "Purchase Invoice" else ""
		listing += "/credit-notes" if doc.get("is_return") else "/invoices"
		day = str(doc.posting_date)
		found = [
			i
			for i in self._list(listing, direction="outbound", date_from=day, date_to=day)
			if i.get("source_id") == payload.source_id(doc) and i.get("invoice_number") == doc.name
		]
		return max(found, key=lambda i: i.get("created_at") or "") if found else None

	def _list(self, path, **filters):
		offset = 0
		while True:
			page = self.get_json(path, params={**filters, "limit": 200, "offset": offset})
			items = page.get("items") or []
			yield from items
			offset += len(items)
			if not items or offset >= (page.get("total") or 0):
				return

	def submit_invoice(self, doctype, doc, json_data=None):
		"""Returns 201 when Wafeq accepted the document, 422 when it refused.
		Wafeq answers 202 and 200 for these; the shared code writes a
		"submitted successfully" log for every 200, so they are translated."""
		if doctype == "Purchase Invoice" and not doc.get("custom_submit_to_authority"):
			# An ordinary supplier bill. The supplier sends the e-invoice, not us.
			if not document_id_of(doc) and doc.get("custom_document_id"):
				doc.db_set("custom_document_id", None, update_modified=False)  # stops the status poll
			return 204, {
				"skipped": True,
				"message": _("Supplier bill saved. Only self-billed invoices are sent."),
			}

		path, body = payload.build(doc, self.profile)
		previous = document_id_of(doc)
		if previous:
			detail = self.get_json(f"/invoices/{previous}")
			recovery = detail.get("reporting_recovery") or {}
			if recovery.get("state") not in RECOVERABLE:
				raise WafeqError(
					_("{0} was already sent to Wafeq and cannot be sent again.").format(doc.name)
				)
			body["corrects_document_id"] = previous

		key = self._idempotency_key(doc, body)
		# Saved and committed first: if the connection drops, the exact request can be repeated.
		self.save_outgoing_payload(doc, {"path": path, "idempotency_key": key, "body": body})

		r = self._post_document(path, body, key)
		answer = _json(r)
		code = error_code(answer)

		if code in (
			"duplicate_number",
			"document_already_submitted",
			"idempotency_unconfirmed",
			"idempotency_key_reused",
		):
			sent = self.find_sent(doc)
			if sent and sent.get("id") != previous:
				return 201, {
					"success": True,
					"status": sent.get("status"),
					"document_id": sent["id"],
					"recovered": True,
				}
			if code == "idempotency_unconfirmed":
				raise WafeqUnavailable(
					_("Wafeq is not sure it received this invoice. Do not send it again; ask Wafeq support.")
				)

		if r.status_code == 429 or r.status_code >= 500 or code == "idempotency_in_progress":
			raise WafeqUnavailable(_("Wafeq is busy: {0} Send it again later.").format(explain(answer)))

		if self._accepted(answer):
			return 201, answer
		answer = answer if isinstance(answer, dict) else {"error": str(answer)}
		answer["_refused_key"] = key
		answer["_reason"] = explain(answer)
		return (r.status_code if r.status_code >= 400 else 422), answer

	def _post_document(self, path, body, key):
		headers = {"Idempotency-Key": key, "Prefer": "respond-async"}
		for wait in (2, 4, None):
			try:
				r = self.request("POST", path, headers=headers, json=body)
			except WafeqUnavailable:
				if wait is None:
					raise WafeqUnavailable(
						_(
							"Wafeq did not answer, so it is not known if it received the invoice. Sending it again is safe."
						)
					) from None
			else:
				retry = (
					r.status_code in (429, 502, 503, 504) or error_code(_json(r)) == "idempotency_in_progress"
				)
				if not retry or wait is None:
					return r
			time.sleep(wait)

	@staticmethod
	def _accepted(answer):
		if not isinstance(answer, dict) or not answer.get("document_id"):
			return False
		# "failed" with an ID: the delivery failed, but Wafeq has it and reports it
		return answer.get("status") in (*ACCEPTED, "failed") or bool(answer.get("recovered"))

	def parse_submit_response(self, status_code, response_data):
		body = response_data if isinstance(response_data, dict) else {}
		if body.get("skipped"):
			return {"document_id": None, "reporting_status": None, "exchange_status": None, "success": False}
		ok = status_code == 201 and bool(body.get("document_id"))
		return {
			"document_id": body.get("document_id") if ok else None,
			"reporting_status": "pending" if ok else "failed",
			"exchange_status": body.get("status"),
			"success": ok,
		}

	# ---------------------------------------------------------- track
	def get_document_status(self, doctype, doc):
		document_id = document_id_of(doc)
		if not document_id:
			return {
				"http_status": None,
				"response": {"message": _("Not sent to Wafeq.")},
				"reporting_status": None,
			}
		body = self.get_json(f"/invoices/{document_id}")
		self._note_outcome(doctype, doc, body)
		return {"http_status": 200, "response": body}

	def get_status_from_document_status(self, body):
		if not isinstance(body, dict) or body.get("direction") == "inbound":
			return None
		raw = (body.get("tdd_status") or "").lower()
		recovery = body.get("reporting_recovery") or {}
		if raw == "withdrawn" and recovery and recovery.get("state") not in RECOVERABLE:
			return "withdrawing"  # Wafeq is still finishing; not final, so the poll looks again
		return REPORTING.get(raw, raw) or None

	def _note_outcome(self, doctype, doc, body):
		"""Problems after sending are easy to miss, so they go on the invoice."""
		if body.get("direction") == "inbound":
			return
		delivery, report = body.get("delivery_status"), body.get("tdd_status")
		recovery = (body.get("reporting_recovery") or {}).get("state")
		if recovery in RECOVERABLE and doc.get("custom_einvoice_status") != "Not Submitted":
			doc.db_set(
				"custom_einvoice_status", "Not Submitted", update_modified=False
			)  # brings back the send button
		if delivery not in DELIVERY_PROBLEMS and report not in ("rejected", "withdrawn", "unresolved"):
			return
		reason = body.get("delivery_reason_text") or body.get("delivery_reason_code") or "-"
		marker = f"Wafeq {body.get('id')}: delivery {delivery}, FTA report {report}"
		if frappe.db.exists(
			"Comment",
			{"reference_doctype": doctype, "reference_name": doc.name, "content": ["like", f"%{marker}%"]},
		):
			return
		note = f"{marker}. Reason: {frappe.utils.escape_html(str(reason))}."
		if recovery in RECOVERABLE:
			note += " The report was taken back. Correct the cause and send this invoice again."
		doc.add_comment("Comment", note)

	def download_xml(self, document_id):
		r = self.request("GET", f"/invoices/{document_id}/xml", headers={"Accept": "application/xml"})
		if r.status_code in (301, 302, 303, 307):
			# A short-lived storage link. Fetched on its own, without our key.
			location = r.headers.get("Location") or ""
			if not location.startswith("https://"):
				raise WafeqError(_("Wafeq returned an unusable download link."))
			try:
				r = requests.get(location, timeout=TIMEOUT)
			except requests.RequestException as e:
				raise WafeqUnavailable(
					_("The XML could not be downloaded ({0}).").format(type(e).__name__)
				) from None
		if not r.ok:
			raise WafeqError(explain(_json(r)))
		return unwrap(r.content)

	def get_document_xml(self, doctype, doc):
		document_id = document_id_of(doc)
		if not document_id:
			frappe.throw(_("{0} has not been sent to Wafeq.").format(doc.name))
		return self.download_xml(document_id)

	def get_document_pdf(self, doctype, doc):
		"""Wafeq has no PDF: the XML is the e-invoice. The readable copy is
		this site's own print of the invoice."""
		return frappe.get_print(doctype, doc.name, as_pdf=True)

	# ---------------------------------------------------------- webhooks
	def get_webhook_listener_url(self):
		return frappe.utils.get_url(
			"/api/method/einvoice_erpgulf.countries.ae.providers.wafeq.webhook.listener"
		)

	def register_webhook(self):
		return {
			"message": _(
				"Add this address in Wafeq under Developer > Webhooks with all document events, then paste its signing secret into Webhook Secret: {0}"
			).format(self.get_webhook_listener_url())
		}

	def get_subscription(self):
		return {"message": _("Webhooks are managed in Wafeq under Developer > Webhooks.")}

	def delete_webhook(self, uuid=None):
		return self.get_subscription()

	def get_webhook_deliveries(self):
		return {
			"message": _(
				"Received events are in E-Invoice Webhook Log. Wafeq shows its side under Developer > Events."
			)
		}

	# ---------------------------------------------------------- lists, for reconcile.py
	def recent(self, direction, days=7):
		# Each kind of document has its own list; /invoices holds only 380 and 480.
		for path in LISTS:
			yield from self._list(path, direction=direction, date_from=str(add_days(nowdate(), -days)))

	# ---------------------------------------------------------- incoming
	def parse_incoming_invoice(self, invoice_json):
		from einvoice_erpgulf.countries.ae.providers.wafeq.incoming import parse

		return parse(invoice_json)
