"""ClearTax adapter, without network or site:
python -m unittest einvoice_erpgulf.countries.ae.providers.cleartax.test_adapter"""
import base64
import json
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import mock

from einvoice_erpgulf.countries.ae.profile import PROFILE as AE
from einvoice_erpgulf.countries.ae.providers.cleartax import adapter as ct

NS = ('xmlns="urn:oasis:names:specification:ubl:schema:xsd:{root}-2" '
	  'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
	  'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"')

INVOICE = f"""<Invoice {NS.format(root="Invoice")}>
<cbc:CustomizationID>urn:peppol:pint:billing-1@ae-1</cbc:CustomizationID>
<cbc:ID>SINV-1</cbc:ID><cbc:UUID>u-1</cbc:UUID><cbc:IssueDate>2026-12-21</cbc:IssueDate>
<cbc:InvoiceTypeCode>380</cbc:InvoiceTypeCode><cbc:DocumentCurrencyCode>AED</cbc:DocumentCurrencyCode>
<cac:AccountingCustomerParty><cac:Party>
 <cbc:EndpointID schemeID="0235">1042128122</cbc:EndpointID>
 <cac:PartyIdentification><cbc:ID schemeID="0235">1042128122</cbc:ID></cac:PartyIdentification>
 <cac:PostalAddress><cbc:CityName>Dubai</cbc:CityName><cbc:CountrySubentity>DXB</cbc:CountrySubentity>
  <cac:Country><cbc:IdentificationCode>AE</cbc:IdentificationCode></cac:Country></cac:PostalAddress>
 <cac:PartyTaxScheme><cbc:CompanyID>104212812200003</cbc:CompanyID><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme>
 <cac:PartyLegalEntity><cbc:RegistrationName>Itsu</cbc:RegistrationName>
  <cbc:CompanyID schemeAgencyID="TL" schemeAgencyName="DET">1565881</cbc:CompanyID></cac:PartyLegalEntity>
</cac:Party></cac:AccountingCustomerParty>
<cac:PaymentMeans><cbc:PaymentMeansCode>30</cbc:PaymentMeansCode></cac:PaymentMeans>
<cac:TaxTotal><cbc:TaxAmount currencyID="AED">10.00</cbc:TaxAmount>
 <cac:TaxSubtotal><cbc:TaxableAmount currencyID="AED">200.00</cbc:TaxableAmount><cbc:TaxAmount currencyID="AED">10.00</cbc:TaxAmount>
  <cac:TaxCategory><cbc:ID>S</cbc:ID><cbc:Percent>5</cbc:Percent><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:TaxCategory>
 </cac:TaxSubtotal></cac:TaxTotal>
<cac:InvoiceLine><cbc:ID>1</cbc:ID><cbc:InvoicedQuantity unitCode="EA">2.000000</cbc:InvoicedQuantity>
 <cbc:LineExtensionAmount currencyID="AED">200.00</cbc:LineExtensionAmount>
 <cac:Item><cbc:Name>Item</cbc:Name>
  <cac:ClassifiedTaxCategory><cbc:ID>S</cbc:ID><cbc:Percent>5</cbc:Percent><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:ClassifiedTaxCategory></cac:Item>
 <cac:Price><cbc:PriceAmount currencyID="AED">100.00</cbc:PriceAmount><cbc:BaseQuantity unitCode="EA">1</cbc:BaseQuantity></cac:Price>
 <cac:ItemPriceExtension><cbc:Amount currencyID="AED">210.00</cbc:Amount>
  <cac:TaxTotal><cbc:TaxAmount currencyID="AED">10.00</cbc:TaxAmount></cac:TaxTotal></cac:ItemPriceExtension>
</cac:InvoiceLine></Invoice>""".encode()

CREDIT_NOTE = f"""<CreditNote {NS.format(root="CreditNote")}>
<cbc:ID>SINV-2</cbc:ID><cbc:CreditNoteTypeCode>381</cbc:CreditNoteTypeCode>
<cac:BillingReference><cac:InvoiceDocumentReference><cbc:ID>SINV-1</cbc:ID><cbc:IssueDate>2026-12-21</cbc:IssueDate></cac:InvoiceDocumentReference></cac:BillingReference>
<cac:CreditNoteLine><cbc:ID>1</cbc:ID><cbc:CreditedQuantity unitCode="EA">1</cbc:CreditedQuantity></cac:CreditNoteLine>
</CreditNote>""".encode()


def doc(**kw):
	d = {"name": "SINV-1", "posting_date": "2026-12-21", "posting_time": "9:05:07.123456"}
	d.update(kw)
	return SimpleNamespace(**d, get=d.get)


class TestConversion(unittest.TestCase):
	def test_invoice_has_the_shape_clearTax_accepts(self):
		j = ct.to_cleartax_document(INVOICE, doc())
		party = j["accountingCustomerParty"]["party"]
		self.assertEqual(party["endPointID"], {"value": "1042128122", "schemeID": "0235"})
		self.assertEqual(party["partyIdentification"], [{"id": {"value": "1042128122", "schemeID": "0235"}}])
		self.assertEqual(party["postalAddress"]["country"], {"identificationCode": {"countryCode": "AE"}})
		self.assertEqual(party["partyTaxScheme"], [{"companyID": "104212812200003", "taxScheme": {"id": {"value": "VAT"}}}])
		self.assertEqual(party["partyLegalEntity"]["companyID"],
						 {"value": "1565881", "schemeAgencyID": "TL", "schemeAgencyName": "DET"})
		self.assertEqual(j["invoiceTypeCode"], {"value": "380"})
		self.assertEqual(j["paymentMeans"], {"paymentMeansCode": {"value": "30"}})
		self.assertEqual(j["id"], "SINV-1")
		self.assertEqual(j["issueTime"], "09:05:07")
		# document-level taxTotal is a list; its category ID is a plain string
		sub = j["taxTotal"][0]["taxSubtotal"][0]
		self.assertEqual(sub["taxAmount"], {"value": 10.0, "currencyID": "AED"})
		self.assertEqual(sub["taxCategory"], {"id": "S", "percent": 5.0, "taxScheme": {"id": {"value": "VAT"}}})
		line = j["invoiceLine"][0]
		self.assertEqual(line["invoicedQuantity"], {"quantity": 2.0, "unitCode": "EA"})
		self.assertEqual(line["price"]["baseQuantity"], {"quantity": 1.0, "unitCode": "EA"})
		self.assertEqual(line["item"]["classifiedTaxCategory"][0]["id"], "S")
		# line-level taxTotal is a single object
		self.assertEqual(line["itemPriceExtension"]["taxTotal"], {"taxAmount": {"value": 10.0, "currencyID": "AED"}})
		self.assertNotIn("discrepancyResponse", j)

	def test_credit_note_uses_the_invoice_schema(self):
		j = ct.to_cleartax_document(CREDIT_NOTE, doc(name="SINV-2", is_return=1,
			custom_credit_note_reason_code="DL8.61.1.B-Amendment"))
		self.assertEqual(j["invoiceTypeCode"], {"value": "381"})
		self.assertEqual(j["invoiceLine"][0]["invoicedQuantity"], {"quantity": 1.0, "unitCode": "EA"})
		self.assertEqual(j["billingReference"], [{"additionalDocumentReference": {"id": "SINV-1", "issueDate": "2026-12-21"}}])
		self.assertEqual(j["discrepancyResponse"], {"responseCode": "DL8.61.1.B"})


class TestStatus(unittest.TestCase):
	def test_map_status(self):
		self.assertEqual(ct.map_status({"Status": "Failed", "ErrorDetails": []}), "failed")
		self.assertEqual(ct.map_status({"Status": "DELIVERED", "ReportingDetails": [{"Status": "ACCEPTED"}]}), "reported")
		self.assertEqual(ct.map_status({"Status": "Delivered", "ReportingDetails": [{"Status": "REJECTED"}]}), "rejected")
		self.assertEqual(ct.map_status({"Status": "Delivered"}), "delivered")
		self.assertEqual(ct.map_status({"Status": "Submitted to network"}), "pending")
		self.assertIsNone(ct.map_status({}))

	def test_delivered_is_not_final(self):
		self.assertNotIn("delivered", ct.ClearTaxAdapter.FINAL_REPORTING_STATUSES)

	def test_parse_submit_response(self):
		a = ct.ClearTaxAdapter(SimpleNamespace(company="C"), AE)
		ok = a.parse_submit_response(200, {"DocumentResponses": [{"DocumentId": "d-1", "Success": True}]})
		self.assertEqual((ok["success"], ok["document_id"], ok["reporting_status"]), (True, "d-1", "pending"))
		bad = a.parse_submit_response(200, {"DocumentResponses": [{"Success": False,
			"ErrorDetails": [{"ErrorCode": "E1", "ErrorMessage": "bad"}]}]})
		self.assertEqual((bad["success"], bad["reporting_status"], bad["exchange_status"]), (False, "failed", "E1: bad"))
		self.assertFalse(a.parse_submit_response(406, "not json")["success"])


def response(status, body=None, text=""):
	r = mock.Mock(status_code=status, text=text)
	r.json = mock.Mock(return_value=body) if body is not None else mock.Mock(side_effect=ValueError)
	return r


class TestCalls(unittest.TestCase):
	def setUp(self):
		settings = SimpleNamespace(name="S1", company="C", participant_id="0235:1009999999", trn="",
			base_url="https://api-sandbox.mea.cleartax.com", base_url_override=None,
			get_password=lambda *a, **k: "secret")
		settings.get = lambda k, d=None: getattr(settings, k, d)
		self.a = ct.ClearTaxAdapter(settings, AE)
		self.cache = {}
		patches = [
			mock.patch.object(ct, "filelock", lambda *a, **k: nullcontext()),
			mock.patch.object(ct.ClearTaxAdapter, "get_cached_token", lambda s: self.cache.get("t")),
			mock.patch.object(ct.ClearTaxAdapter, "set_cached_token", lambda s, t, ttl=0: self.cache.update(t=t)),
		]
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def test_refused_token_is_renewed_once_and_headers_carry_the_tin(self):
		self.cache["t"] = "old"
		with mock.patch.object(ct.requests, "get", return_value=response(200, {"access_token": "new"})) as get, \
				mock.patch.object(ct.requests, "request", side_effect=[response(401, {}), response(200, {"ok": 1})]) as req:
			r = self.a._request("GET", "/x")
		self.assertEqual(r.status_code, 200)
		self.assertEqual(get.call_args.kwargs["headers"], {"x-clear-client-secret": "secret"})
		first, second = (c.kwargs["headers"] for c in req.call_args_list)
		self.assertEqual((first["x-cleartax-auth-token"], second["x-cleartax-auth-token"]), ("old", "new"))
		self.assertEqual((second["x-clear-tin"], second["x-clear-country-code"]), ("1009999999", "AE"))
		self.assertNotIn("x-clear-trn", second)

	def test_already_sent_is_looked_up(self):
		self.cache["t"] = "tok"
		sent = response(200, {"DocumentResponses": [{"Success": False, "ErrorDetails": [{"ErrorCode": "300118"}]}]})
		listing = response(200, {"Documents": [{"DocumentNumber": "OTHER", "DocumentId": "x"},
											   {"DocumentNumber": "SINV-1", "DocumentId": "d-9", "Status": "Delivered"}]})
		with mock.patch.object(ct.ClearTaxAdapter, "build_payload", return_value=({}, {})), \
				mock.patch.object(ct.ClearTaxAdapter, "save_outgoing_payload"), \
				mock.patch.object(ct.requests, "request", side_effect=[sent, listing]) as req:
			status, body = self.a.submit_invoice("Sales Invoice", doc())
		self.assertEqual(req.call_args_list[1].kwargs["params"]["start-date"], "2026-12-21")
		parsed = self.a.parse_submit_response(status, body)
		self.assertEqual((parsed["success"], parsed["document_id"]), (True, "d-9"))

	def test_payload_envelope_is_base64_json(self):
		with mock.patch.object(ct.ACubeAdapter, "build_pint_ae", return_value=INVOICE):
			document, payload = self.a.build_payload(doc())
		self.assertEqual(payload["schema"], "CLEAR_UNIFIED_SCHEMA")
		sent = payload["documents"][0]
		self.assertEqual(sent["documentFormat"], "JSON")
		self.assertEqual(json.loads(base64.b64decode(sent["documentData"])), document)


if __name__ == "__main__":
	unittest.main()
