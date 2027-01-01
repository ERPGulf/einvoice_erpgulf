"""Stands in for api.wafeq.com in tests. Every body is validated against
Wafeq's published OpenAPI schema and the totals are worked out here, from
the written VAT rules, without using any code of the connector."""

import json
import os
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import urlsplit

import requests

SPEC_URL = "https://api.wafeq.com/ae/v1/openapi.json"
TIN = "1999200000"
SCHEMAS = {
	"/invoices": "InvoiceRequest",
	"/credit-notes": "CreditNoteRequest",
	"/self-billing/invoices": "SelfBilledInvoiceRequest",
	"/self-billing/credit-notes": "SelfBilledCreditNoteRequest",
}


def load_spec():
	path = os.environ.get("WAFEQ_OPENAPI")
	if path:
		with open(path) as f:  # path set by the developer  # nosemgrep
			return json.load(f)
	return requests.get(SPEC_URL, timeout=30).json()


def D(v):
	return Decimal(str(v))


def q(v):
	return D(v).quantize(Decimal("0.01"), ROUND_HALF_UP)


def totals(body):
	assert body["tax_amount_type"] == "TAX_EXCLUSIVE"
	buckets = {}
	for x in body["line_items"]:
		net = D(x["quantity"]) * D(x["unit_price"]) - sum(
			(D(d["amount"]) for d in x.get("discounts", [])), D(0)
		)
		k = (x["tax_category"], x["tax_percent"])
		buckets[k] = buckets.get(k, D(0)) + q(net)
	for d in body.get("discounts", []):
		buckets[(d["tax_category"], d["tax_percent"])] -= D(d["amount"])
	for d in body.get("charges", []):
		k = (d["tax_category"], d["tax_percent"])
		buckets[k] = buckets.get(k, D(0)) + D(d["amount"])
	net = sum(buckets.values(), D(0))
	vat = sum((q(v * D(r) / 100) for (c, r), v in buckets.items() if c == "S"), D(0))
	return net, vat, net + vat + D(body.get("payable_rounding_amount", 0))


class Response(requests.Response):
	def __init__(self, status, body, headers=None):
		super().__init__()
		self.status_code = status
		self._content = body if isinstance(body, bytes) else json.dumps(body).encode()
		self.headers.update(headers or {})


class FakeWafeq:
	def __init__(self):
		self.spec = load_spec()
		self.docs, self.keys, self.calls, self.xml = {}, {}, [], {}
		self.script = []  # exceptions or (status, body) to answer the next submissions with
		self.lose_answer = False
		self.check_down = False

	def validate(self, name, body):
		schema = {"$ref": f"#/components/schemas/{name}", "components": self.spec["components"]}
		from jsonschema import Draft202012Validator

		problems = [
			f"{list(e.path)}: {e.message[:200]}" for e in Draft202012Validator(schema).iter_errors(body)
		]
		unknown = set(body) - set(self.spec["components"]["schemas"][name]["properties"])
		return problems + [f"unknown field {u}" for u in unknown]

	def rules(self, path, body):
		"""Rules from the written documentation that the schema can't express."""
		out, flags = [], body.get("transaction_type_code", "00000000")
		buyer = body.get("customer") or body.get("supplier")
		if flags[7] == "1" and (body.get("delivery_address") or {}).get("country") in (None, "AE"):
			out.append("export needs a delivery address abroad")
		if (flags[0] == "1") != bool(body.get("beneficiary")):
			out.append("beneficiary goes with the free zone flag")
		if not any(buyer.get(k) for k in ("id", "vat_number", "identifier")) and flags[7] != "1":
			out.append("SCH:ibr-135-ae")
		if buyer["address"]["country"] == "AE" and buyer["address"]["country_subentity"] not in (
			"AUH",
			"DXB",
			"SHJ",
			"AJM",
			"UAQ",
			"RAK",
			"FUJ",
		):
			out.append("invalid_emirate")
		if body["currency"] != "AED" and not body.get("currency_exchange_rate"):
			out.append("currency_exchange_rate is required")
		for x in body["line_items"]:
			c = x["tax_category"]
			if c in "ZEO" and x["tax_percent"] != 0:
				out.append("rate must be 0")
			if c == "E" and not x.get("tax_exemption_reason_code"):
				out.append("SCH:ibr-167-ae")
			if (c == "AE") != bool(x.get("reverse_charge_goods_type")):
				out.append("goods type goes with AE")
			if x["quantity"] <= 0 or x["unit_price"] < 0:
				out.append("negative")
		means = body.get("payment_means") or {}
		if means.get("code") == "30" and not means.get("iban"):
			out.append("SCH:ibr-192-ae")
		if (flags[5] == "1") != bool(body.get("principal")):
			out.append("principal goes with the agent flag")
		if flags[3] == "1" and not body.get("invoice_period"):
			out.append("invoice_period is required")
		if flags[6] == "1" and not body.get("delivery_address"):
			out.append("SCH:ibr-142-ae")
		if (flags[2] == "1") != all(x["tax_category"] == "N" for x in body["line_items"]):
			out.append("N goes with the margin flag")
		if any(x["tax_category"] == "N" and x["tax_percent"] != 5 for x in body["line_items"]):
			out.append("N needs 5")
		if body.get("tax_point_date") and (
			body["tax_point_date"] >= body["issue_date"] or path == "/credit-notes"
		):
			out.append("tax_point_date")
		if path.endswith("credit-notes"):
			if "due_date" in body or "payment_means" in body:
				out.append("not on a credit note")
			if body.get("previous_document_id") and body.get("previous_invoice_number"):
				out.append("one reference only")
			if body.get("previous_document_id") and body["previous_document_id"] not in self.docs:
				out.append("previous_invoice_not_found")
		return out

	def request(self, method, url, headers=None, params=None, **kw):
		path = urlsplit(url).path.removeprefix("/ae/v1")
		body = kw.get("json")
		assert url.startswith("https://api.wafeq.com/ae/v1/")
		self.calls.append((method, path, dict(headers), body))
		if headers["Authorization"] != "Api-Key pk_test_abc":
			return Response(401, {"detail": "Invalid API key"})
		if path == "/grants":
			return Response(
				200,
				[
					{
						"grant_id": "tgr_other",
						"taxpayer_id": "txpay_other",
						"tin": "1000000000",
						"scopes": [],
					},
					{
						"grant_id": "tgr_1",
						"taxpayer_id": "txpay_1",
						"tin": TIN,
						"taxpayer_status": "active",
						"scopes": ["invoices:write", "invoices:read", "inbound:read", "taxpayer:read"],
					},
				],
			)
		assert headers["x-ae-taxpayer-id"] == "txpay_1" and headers["x-ae-grant-id"] == "tgr_1"
		if path == "/settings/profile":
			return Response(
				200, {"environment": "sandbox", "profile": {"legal_name": "Test Company", "vat_number": "1"}}
			)
		if method == "POST":
			check = path.endswith("/validate")
			base = path.removesuffix("/validate")
			if check and self.check_down:
				return Response(503, {"detail": {"code": "document_validation_unavailable"}})
			problems = self.validate(SCHEMAS[base], body)
			if problems:
				return Response(422, {"detail": [{"loc": ["body"], "msg": p} for p in problems]})
			broken = self.rules(base, body)
			if check:
				return Response(
					200, {"valid": not broken, "errors": [{"code": b, "message": b} for b in broken]}
				)
			return self.submit(base, body, headers, broken)
		if path in SCHEMAS:
			items = [
				d
				for d in self.docs.values()
				if d["_list"] == path
				and d["direction"] == params["direction"]
				and d["issue_date"] >= params.get("date_from", "")
				and d["issue_date"] <= params.get("date_to", "9")
			]
			return Response(200, {"items": items[params["offset"] :][: params["limit"]], "total": len(items)})
		if path.endswith("/xml"):
			return Response(302, {}, {"Location": f"https://storage.example/{path.split('/')[2]}"})
		if path.startswith("/invoices/"):
			return Response(200, self.docs[path.split("/")[2]])
		raise AssertionError(f"unexpected {method} {path}")

	def submit(self, path, body, headers, broken):
		key = headers["Idempotency-Key"]
		assert 1 <= len(key) <= 128 and headers["Prefer"] == "respond-async"
		if self.script:
			answer = self.script.pop(0)
			if isinstance(answer, Exception):
				raise answer
			return Response(*answer)
		if key in self.keys:
			if self.lose_answer:
				raise requests.ReadTimeout("lost")
			return Response(*self.keys[key])
		number = body.get("invoice_number") or body.get("credit_note_number")
		if any(d["invoice_number"] == number for d in self.docs.values()) and not body.get(
			"corrects_document_id"
		):
			answer = (200, {"success": False, "status": "duplicate_number", "error": "already used"})
		elif broken:
			answer = (200, {"success": False, "status": "validation_failed", "error": broken[0]})
		else:
			doc_id = f"inv_{len(self.docs):020d}"
			self.docs[doc_id] = {
				"id": doc_id,
				"_list": path,
				"_body": body,
				"direction": "outbound",
				"status": "queued",
				"invoice_number": number,
				"source_id": body["source_id"],
				"issue_date": body["issue_date"],
				"tdd_status": "reporting",
				"delivery_status": "queued",
				"created_at": f"2026-12-22T10:{len(self.docs):02d}",
			}
			answer = (202, {"success": True, "status": "queued", "document_id": doc_id, "invoice_id": number})
		self.keys[key] = answer
		if self.lose_answer:
			raise requests.ReadTimeout("lost")
		return Response(*answer)

	def get(self, url, headers=None, **kw):
		assert url.startswith("https://storage.example/") and not headers, "our key must not go to storage"
		return Response(200, self.xml[url.rsplit("/", 1)[1]].encode())
