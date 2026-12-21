"""ClearTax (Defmacro Software DMCC) UAE Accredited Service Provider.

Base URL: https://api-sandbox.mea.cleartax.com (sandbox); ClearTax gives the
production one at onboarding.

ClearTax has no public UAE API reference. The calls below follow what another
Frappe app established against the ClearTax sandbox (Oct 2026); confirm them
on the first sandbox run:
- token: GET /integration/v1/authz/token with x-clear-client-secret. It does not
  expire and a new one revokes the old, so it is cached and renewed only after
  ClearTax refuses it (401, or a bare 404).
- every call: x-cleartax-auth-token, x-clear-tin, x-clear-country-code: AE, and
  x-clear-trn when TRN is filled on the settings (a wrong TRN is a bare 403).
- send: POST /einvoice/v1/documents/send?einvoice-type=SALES with the PINT-AE
  document as Base64 JSON (camelCase UBL). Rule and Peppol errors come later,
  in the status. A number can be sent once: 300118 means it was sent before.
- status: GET /einvoice/v1/documents/<id>/status; the FTA verdict is in
  ReportingDetails (ACCEPTED).

Settings: Auth Type "api_key", API Key = the ClearTax client secret,
Participant ID = 0235:<10-digit TIN>, Base URL as above.

The PINT-AE document is the one the A-Cube adapter builds (same country, same
rules); this module only converts it to ClearTax's JSON.
"""

import base64
import json

import frappe
import requests
from frappe import _
from frappe.utils import now_datetime
from frappe.utils.synchronization import filelock
from lxml import etree

from einvoice_erpgulf.core.base import BaseAdapter
from einvoice_erpgulf.countries.ae.providers.acube.adapter import ACubeAdapter

TIMEOUT = 60
TOKEN_PATH = "/integration/v1/authz/token"
SEND_PATH = "/einvoice/v1/documents/send"
QUERY_PATH = "/einvoice/v1/documents/query"
TOKEN_TTL_SEC = 30 * 24 * 3600  # the token never expires; this only bounds the cache
SCHEMA = "CLEAR_UNIFIED_SCHEMA"
ALREADY_SENT = "300118"
PAGE_SIZE = 100
# shortcut: every document is sent and queried as SALES (self-billed purchase invoices
# included); ClearTax's handling of self-billing is unconfirmed, check on the sandbox.
EINVOICE_TYPE = "SALES"

# ---------------------------------------------------------------- UBL XML -> ClearTax JSON
# ClearTax's JSON is UBL with camelCase names, but not a mechanical copy; these
# are the places where the accepted shape differs from a plain conversion.
ALIASES = {"CreditNoteLine": "InvoiceLine", "CreditedQuantity": "InvoicedQuantity",
		   "CreditNoteTypeCode": "InvoiceTypeCode"}  # one schema for invoices and credit notes
LISTS = {"TaxSubtotal", "PartyTaxScheme", "PartyIdentification", "ClassifiedTaxCategory",
		 "CommodityClassification", "InvoiceLine", "BillingReference", "Note"}
ROOT_LISTS = {"TaxTotal", "AdditionalDocumentReference"}  # a single object below the root
WRAPPED = {"InvoiceTypeCode", "PaymentMeansCode", "ItemClassificationCode", "CommodityCode", "NatureCode"}
ID_WRAPPED_UNDER = {"TaxScheme", "PartyIdentification", "PayeeFinancialAccount",
					"SellersItemIdentification", "StandardItemIdentification", "AdditionalItemIdentification"}
QUANTITIES = {"InvoicedQuantity", "BaseQuantity"}
NUMBERS = {"Percent", "CalculationRate"}


def _key(tag, parent):
	if tag == "EndpointID":
		return "endPointID"
	if tag == "InvoiceDocumentReference" and parent == "BillingReference":
		return "additionalDocumentReference"  # invoiceDocumentReference fails ibr-055-ae
	if tag == "ID":
		return "id"
	if tag == "UUID":
		return "uuid"
	return tag[0].lower() + tag[1:]


def _leaf(tag, parent, el):
	text = (el.text or "").strip()
	attrs = dict(el.attrib)
	if "currencyID" in attrs:
		return {"value": float(text), "currencyID": attrs["currencyID"]}
	if tag in QUANTITIES:
		return {"quantity": float(text), "unitCode": attrs.get("unitCode")}
	if tag in NUMBERS:
		return float(text)
	if tag == "IdentificationCode":
		return {"countryCode": text}
	if attrs or tag in WRAPPED or (tag == "ID" and parent in ID_WRAPPED_UNDER):
		return {"value": text, **attrs}
	return text


def _convert(el, parent=None, root=False):
	tag = ALIASES.get(etree.QName(el).localname, etree.QName(el).localname)
	if not len(el):
		return _leaf(tag, parent, el)
	out = {}
	for child in el:
		if not isinstance(child.tag, str):
			continue  # comments
		child_tag = ALIASES.get(etree.QName(child).localname, etree.QName(child).localname)
		key, value = _key(child_tag, tag), _convert(child, tag)
		if child_tag in LISTS or (root and child_tag in ROOT_LISTS):
			out.setdefault(key, []).append(value)
		elif key in out:
			out[key] = (out[key] if isinstance(out[key], list) else [out[key]]) + [value]
		else:
			out[key] = value
	return out


def to_cleartax_document(xml, doc):
	"""ClearTax's JSON document for the PINT-AE UBL ``xml`` built from ``doc``."""
	root = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True))
	invoice = _convert(root, root=True)
	invoice["issueTime"] = str(doc.get("posting_time") or "00:00:00").split(".")[0].zfill(8)
	reason = doc.get("custom_credit_note_reason_code")
	if doc.get("is_return") and reason:
		invoice["discrepancyResponse"] = {"responseCode": reason.split("-")[0].strip()}  # BTAE-03
	return invoice


# ---------------------------------------------------------------- helpers
def _json(r):
	try:
		return r.json()
	except ValueError:
		return {}


def _refused_token(r):
	"""A revoked token is a 401; a malformed one a 404 without a JSON body."""
	if r.status_code == 401:
		return True
	return r.status_code == 404 and not _json(r)


def _problems(items):
	return "; ".join(
		f"{e.get('ErrorCode')}: {e.get('ErrorMessage')}" + (f" ({e['Path']})" if e.get("Path") else "")
		for e in items or [] if isinstance(e, dict)
	)


def map_status(body):
	"""A ClearTax status body -> our custom_reporting_status."""
	if not isinstance(body, dict) or not body.get("Status"):
		return None
	text = body["Status"].lower()
	if text.startswith("failed"):
		return "failed"
	fta = {str(r.get("Status") or "").upper() for r in body.get("ReportingDetails") or [] if isinstance(r, dict)}
	if "REJECTED" in fta:
		return "rejected"
	if "ACCEPTED" in fta:
		return "reported"
	# delivered to the buyer but not yet accepted by the FTA, or still on its way
	return "delivered" if text.startswith("delivered") else "pending"


class ClearTaxAdapter(BaseAdapter):
	AUTO_FETCH_DOCUMENTS_ON_SUBMIT = False  # no XML / PDF download endpoint known
	# "delivered" is not final here: keep polling until the FTA accepts the report
	FINAL_REPORTING_STATUSES = ("reported", "rejected", "failed")

	# ---------------------------------------------------------- auth
	def _tin(self):
		tin = self.profile.endpoint(self.settings.participant_id)[0] or self.profile.endpoint_id_from_tax_id(
			frappe.db.get_value("Company", self.settings.company, "tax_id"))
		if not tin:
			frappe.throw(_("Set Participant ID (0235:<10-digit TIN>) on E-Invoice Provider Settings, or the Company's Tax ID."))
		return tin

	def _fetch_token(self, refused=None):
		"""Ask for a token, unless another worker replaced the refused one already:
		a new token revokes the old, so renewals are serialised."""
		with filelock(f"cleartax_token_{self.settings.name}", timeout=30):
			cached = self.get_cached_token()
			if cached and cached != refused:
				return cached
			secret = self.settings.get_password("api_key", raise_exception=False)
			if not secret:
				frappe.throw(_("Enter the ClearTax client secret as API Key on E-Invoice Provider Settings (Auth Type: api_key)."))
			r = requests.get(f"{self.get_base_url()}{TOKEN_PATH}",
							 headers={"x-clear-client-secret": secret}, timeout=TIMEOUT)
			body = _json(r)
			token = body.get("access_token") or body.get("access-token")
			if r.status_code != 200 or not token:
				frappe.throw(_("ClearTax refused the client secret ({0}): {1}").format(
					r.status_code, _problems(body.get("errors") or body.get("ErrorDetails")) or r.text[:300]))
			self.set_cached_token(token, TOKEN_TTL_SEC)
			return token

	def _headers(self, token):
		headers = {
			"x-cleartax-auth-token": token,
			"x-clear-tin": self._tin(),
			"x-clear-country-code": "AE",
			"Accept": "application/json",
		}
		if self.settings.get("trn"):
			headers["x-clear-trn"] = self.settings.trn.strip()
		return headers

	def _request(self, method, path, **kwargs):
		url = f"{self.get_base_url()}{path}"
		token = self.get_valid_token()
		r = requests.request(method, url, headers=self._headers(token), timeout=TIMEOUT, **kwargs)
		if _refused_token(r):
			token = self._fetch_token(refused=token)
			r = requests.request(method, url, headers=self._headers(token), timeout=TIMEOUT, **kwargs)
		return r

	def verify_auth(self):
		"""Get a token, then list today's documents: that also checks the TIN / TRN."""
		ok, message = False, ""
		try:
			today = frappe.utils.today()
			r = self._request("GET", QUERY_PATH, params={"start-date": today, "end-date": today,
				"einvoice-type": EINVOICE_TYPE, "page-number": 0, "page-size": 1})
			if r.status_code == 200:
				ok, message = True, f"Token OK, TIN {self._tin()} accepted."
			elif r.status_code == 403:
				message = f"Token OK, but ClearTax refused TIN {self._tin()} or the TRN on these settings (403)."
			else:
				message = f"ClearTax answered {r.status_code}: {r.text[:300]}"
		except Exception as e:
			frappe.log_error(frappe.get_traceback(), "ClearTax UAE Verify Error")
			message = str(e)
		self.settings.db_set("last_test_status", "Passed" if ok else "Failed")
		self.settings.db_set("last_test_on", now_datetime())
		return {"status": "success" if ok else "error", "message": message}

	# ---------------------------------------------------------- send
	def build_payload(self, doc):
		xml = ACubeAdapter(self.settings, self.profile).build_pint_ae(doc)
		document = to_cleartax_document(xml, doc)
		return document, {
			"documents": [{
				"documentData": base64.b64encode(json.dumps(document).encode()).decode(),
				"documentFormat": "JSON",
			}],
			"schema": SCHEMA,
		}

	def submit_invoice(self, doctype, doc, json_data=None):
		document, payload = self.build_payload(doc)
		self.save_outgoing_payload(doc, document)  # the readable document, not its Base64
		r = self._request("POST", SEND_PATH, params={"einvoice-type": EINVOICE_TYPE}, json=payload)
		body = _json(r) or r.text
		result = ((body.get("DocumentResponses") or [{}])[0]) if isinstance(body, dict) else {}
		if any(e.get("ErrorCode") == ALREADY_SENT for e in result.get("ErrorDetails") or [] if isinstance(e, dict)):
			return self._already_sent(doc)
		return r.status_code, body

	def _already_sent(self, doc):
		"""300118: ClearTax holds this number already (a retry after a lost answer,
		or a resend). Find that document among the day's invoices and carry on with it."""
		day = str(doc.posting_date)
		page = 0
		while True:
			r = self._request("GET", QUERY_PATH, params={"start-date": day, "end-date": day,
				"einvoice-type": EINVOICE_TYPE, "page-number": page, "page-size": PAGE_SIZE})
			rows = _json(r).get("Documents") if r.status_code == 200 else None
			if not isinstance(rows, list):
				frappe.throw(_("ClearTax says {0} was sent before, but its document list could not be read ({1}).").format(
					doc.name, r.status_code))
			for row in rows:
				if row.get("DocumentNumber") == doc.name and row.get("DocumentId"):
					return 200, {"DocumentResponses": [{"DocumentId": row["DocumentId"], "Success": True,
						"Status": row.get("Status")}], "note": f"{ALREADY_SENT}: already held by ClearTax"}
			if len(rows) < PAGE_SIZE:
				frappe.throw(_("ClearTax says {0} was sent before, but it is not among its invoices of {1}.").format(
					doc.name, day))
			page += 1

	def parse_submit_response(self, status_code, response_data):
		body = response_data if isinstance(response_data, dict) else {}
		result = (body.get("DocumentResponses") or [{}])[0]
		document_id = result.get("DocumentId")
		success = status_code == 200 and str(result.get("Success")).lower() == "true" and bool(document_id)
		return {
			"document_id": document_id,
			"reporting_status": "pending" if success else "failed",
			"exchange_status": result.get("Status") or _problems(result.get("ErrorDetails") or body.get("ErrorDetails")) or None,
			"success": success,
		}

	# ---------------------------------------------------------- status
	def get_document_status(self, doctype, doc):
		document_id = doc.get("custom_document_id")
		if not document_id:
			frappe.throw(_("Document ID not found on {0}. Send it to ClearTax first.").format(doc.name))
		r = self._request("GET", f"/einvoice/v1/documents/{document_id}/status",
						  params={"einvoice-type": EINVOICE_TYPE})
		return {"http_status": r.status_code, "response": _json(r) or r.text}

	def get_status_from_document_status(self, body):
		return map_status(body)
