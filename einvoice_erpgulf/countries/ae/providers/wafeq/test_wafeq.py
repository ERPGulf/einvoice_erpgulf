"""bench --site <site> run-tests --module einvoice_erpgulf.countries.ae.providers.wafeq.test_wafeq
Needs ERPNext with a UAE company named in WAFEQ_TEST_COMPANY. Use a test site:
the shared app commits while it sends, so test invoices stay behind.
Without that company, the tests that need it are skipped."""

import base64
import io
import os
import random
import time
import unittest
from decimal import Decimal
from importlib.util import find_spec
from unittest.mock import patch

import frappe
import requests
from frappe.utils import add_days, nowdate
from pypdf import PdfWriter

from einvoice_erpgulf.countries.ae.profile import AeProfile
from einvoice_erpgulf.countries.ae.providers.wafeq import adapter as adapter_module
from einvoice_erpgulf.countries.ae.providers.wafeq import incoming, payload, reconcile, webhook
from einvoice_erpgulf.countries.ae.providers.wafeq.adapter import PROVIDER, WafeqError, unwrap
from einvoice_erpgulf.countries.ae.providers.wafeq.fake_wafeq import TIN, FakeWafeq, totals

COMPANY = os.environ.get("WAFEQ_TEST_COMPANY")
LIBRARIES = all(find_spec(name) for name in ("jsonschema", "standardwebhooks"))
SECRET = "whsec_" + base64.b64encode(b"a-test-secret-of-32-bytes-length").decode()


def ensure(doctype, name, **values):
	if not frappe.db.exists(doctype, name):
		frappe.get_doc({"doctype": doctype, **values}).insert(ignore_permissions=True)
	return name


def address(title, party_type, party, **values):
	name = f"{title}-Billing"
	if not frappe.db.exists("Address", name):
		frappe.get_doc(
			{
				"doctype": "Address",
				"address_title": title,
				"address_type": "Billing",
				"links": [{"link_doctype": party_type, "link_name": party}],
				**values,
			}
		).insert()
	return name


@unittest.skipUnless(COMPANY and LIBRARIES, "needs WAFEQ_TEST_COMPANY, jsonschema and standardwebhooks")
class Base(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		cls.abbr = frappe.db.get_value("Company", COMPANY, "abbr")
		cls.vat = f"VAT 5% - {cls.abbr}"
		row = "Wafeq Sandbox Test"
		ensure(
			"E-Invoice Provider Settings",
			row,
			provider_name=row,
			company=COMPANY,
			provider=PROVIDER,
			enabled=1,
			custom_environment="Sandbox",
			auth_type="api_key",
			api_key="pk_test_abc",
			participant_id=f"0235:{TIN}",
			base_url="https://api.wafeq.com/ae/v1",
			webhook_secret=SECRET,
		)
		cls.row = row
		frappe.db.set_single_value(
			"Accounts Settings", "allow_multi_currency_invoices_against_single_party_account", 1
		)
		frappe.db.set_value(
			"Company", COMPANY, {"custom_einvoice_enabled": 1, "custom_einvoice_provider": PROVIDER}
		)
		frappe.clear_cache()
		for item in ("Consulting", "Software Licence"):
			ensure("Item", item, item_code=item, item_group="Services", stock_uom="Nos", is_stock_item=0)
		ensure(
			"Item",
			"Hourly Work",
			item_code="Hourly Work",
			item_group="Services",
			stock_uom="Hour",
			is_stock_item=0,
		)
		ensure(
			"Item",
			"Phone",
			item_code="Phone",
			item_group="Products",
			stock_uom="Nos",
			is_stock_item=0,
			barcodes=[{"barcode": "9520123456788"}],
		)
		uae = dict(country="United Arab Emirates", emirate="Dubai", city="Dubai")
		ensure(
			"Customer",
			"Local LLC",
			customer_name="Local LLC",
			tax_id="199920010000003",
			custom_trade_license_number="CN-1",
			custom_legal_registration_authority="DET",
		)
		cls.local = address("Local LLC", "Customer", "Local LLC", address_line1="Al Quoz 3", **uae)
		ensure("Customer", "London Ltd", customer_name="London Ltd")
		cls.london = address(
			"London Ltd",
			"Customer",
			"London Ltd",
			address_line1="1 King St",
			city="London",
			state="Greater London",
			country="United Kingdom",
			pincode="SW1 1AA",
		)
		ensure("Customer", "Nobody LLC", customer_name="Nobody LLC")
		cls.nobody = address("Nobody LLC", "Customer", "Nobody LLC", address_line1="Deira", **uae)
		ensure("Supplier", "Supplier LLC", supplier_name="Supplier LLC", tax_id="100000000100003")
		cls.supplier = address("Supplier LLC", "Supplier", "Supplier LLC", address_line1="Deira", **uae)
		frappe.db.commit()  # keep the setup when a submit rolls back  # nosemgrep

	def setUp(self):
		self.wafeq = FakeWafeq() if not hasattr(Base, "spec") else None
		if self.wafeq is None:
			with patch(
				"einvoice_erpgulf.countries.ae.providers.wafeq.fake_wafeq.load_spec", lambda: Base.spec
			):
				self.wafeq = FakeWafeq()
		Base.spec = self.wafeq.spec
		frappe.cache.delete_keys("wafeq_grant")
		for p in (
			patch.object(adapter_module.requests, "request", self.wafeq.request),
			patch.object(adapter_module.requests, "get", self.wafeq.get),
			patch.object(adapter_module.time, "sleep", lambda s: None),
		):
			p.start()
			self.addCleanup(p.stop)
		frappe.local.message_log = []

	def invoice(self, items=None, vat=True, customer="Local LLC", inclusive=0, save=True, **values):
		doc = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"company": COMPANY,
				"customer": customer,
				"customer_address": {
					"Local LLC": self.local,
					"London Ltd": self.london,
					"Nobody LLC": self.nobody,
				}[customer],
				"posting_date": nowdate(),
				"due_date": add_days(nowdate(), 30),
				"set_posting_time": 1,
				"custom_vat_category": "S - Standard rated",
				**values,
			}
		)
		for i in items or [{"item_code": "Consulting", "qty": 10, "rate": 450}]:
			doc.append("items", i)
		if vat:
			doc.append(
				"taxes",
				{
					"charge_type": "On Net Total",
					"account_head": self.vat,
					"rate": 5,
					"description": "VAT 5%",
					"included_in_print_rate": inclusive,
				},
			)
		return doc.insert() if save else doc

	def sent(self, doc):
		doc.reload()
		return self.wafeq.docs[doc.custom_document_id]["_body"]

	def assert_books_match(self, doc, body=None):
		_net, vat, due = totals(body or self.sent(doc))
		self.assertEqual(
			due, abs(Decimal(str(doc.rounded_total or doc.grand_total))).quantize(Decimal("0.01"))
		)
		self.assertLessEqual(abs(vat - abs(Decimal(str(doc.total_taxes_and_charges)))), Decimal("0.02"))


class TestSelling(Base):
	def test_local_invoice(self):
		doc = self.invoice()
		doc.submit()
		body = self.sent(doc)
		self.assertEqual((doc.custom_einvoice_status, doc.custom_reporting_status), ("Success", "pending"))
		self.assertEqual(body["customer"]["id"], "0235:1999200100")
		self.assertEqual(body["customer"]["vat_number"], "199920010000003")
		self.assertEqual(
			body["customer"]["legal_registration"], {"type": "TL", "id": "CN-1", "authority": "DET"}
		)
		self.assertEqual(body["transaction_type_code"], "00000000")
		self.assertNotIn("supplier", body)
		self.assertEqual(body["payment_means"], {"code": "1"})  # no IBAN on the company yet
		self.assert_books_match(doc)
		paths = [c[1] for c in self.wafeq.calls if c[0] == "POST"]
		self.assertEqual(paths, ["/invoices/validate", "/invoices"])

	def test_amounts(self):
		cases = {
			"line discount": dict(
				items=[
					{"item_code": "Consulting", "qty": 3, "price_list_rate": 100, "discount_percentage": 10}
				]
			),
			"awkward prices": dict(
				items=[
					{"item_code": "Hourly Work", "qty": 3.333, "rate": 1.15},
					{"item_code": "Software Licence", "qty": 7, "rate": 33.33},
					{"item_code": "Phone", "qty": 1, "rate": 0.1},
				]
			),
			"invoice discount before VAT": dict(
				additional_discount_percentage=7.5,
				apply_discount_on="Net Total",
				items=[
					{"item_code": "Consulting", "qty": 3, "rate": 99.99},
					{"item_code": "Phone", "qty": 2, "rate": 10.05},
				],
			),
			"invoice discount after VAT": dict(
				discount_amount=100,
				apply_discount_on="Grand Total",
				items=[
					{"item_code": "Consulting", "qty": 1, "rate": 1000},
					{"item_code": "Phone", "qty": 3, "rate": 77.77},
				],
			),
			"prices with VAT": dict(
				inclusive=1,
				items=[
					{"item_code": "Consulting", "qty": 1, "rate": 0.10},
					{"item_code": "Phone", "qty": 3, "rate": 105},
					{"item_code": "Phone", "qty": 7, "rate": 19.99},
				],
			),
			"prices with VAT and discounts": dict(
				inclusive=1,
				discount_amount=10.5,
				apply_discount_on="Grand Total",
				items=[
					{"item_code": "Phone", "qty": 3, "price_list_rate": 105, "discount_percentage": 12.5},
					{"item_code": "Consulting", "qty": 2, "rate": 19.99},
				],
			),
			"free item": dict(
				items=[
					{"item_code": "Consulting", "qty": 1, "rate": 500},
					{"item_code": "Phone", "qty": 1, "rate": 0},
				]
			),
			"dollars": dict(
				currency="USD",
				conversion_rate=3.6725,
				items=[{"item_code": "Consulting", "qty": 3, "rate": 333.33}],
			),
		}
		for name, case in cases.items():
			with self.subTest(name):
				doc = self.invoice(**case)
				doc.submit()
				self.assert_books_match(doc)
				if name == "dollars":
					self.assertEqual(self.sent(doc)["currency_exchange_rate"], "3.6725")
				if name == "line discount":
					self.assertEqual(self.sent(doc)["line_items"][0]["discounts"][0]["amount"], "30.00")

	def test_random_invoices(self):
		"""ERPNext's own totals against an independent sum of what we send."""
		rng = random.Random(1098)
		for n in range(400):
			items = [
				{
					"item_code": rng.choice(["Hourly Work", "Consulting"]),
					"price_list_rate": round(rng.uniform(0.05, 9000), 2),
					"discount_percentage": rng.choice([0, 0, 5, 12.5, 33.33]),
				}
				for _i in range(rng.randint(1, 8))
			]
			for i in items:
				i["qty"] = (
					round(rng.uniform(0.1, 60), 3) if i["item_code"] == "Hourly Work" else rng.randint(1, 60)
				)
			extra = rng.choice([{}, {}, {"additional_discount_percentage": rng.choice([3, 7.5, 50])}])
			values = dict(
				items=items,
				inclusive=rng.randint(0, 1),
				apply_discount_on=rng.choice(["Net Total", "Grand Total"]),
				**extra,
			)
			doc = self.invoice(save=False, **values)
			doc.set_missing_values()
			doc.run_method("calculate_taxes_and_totals")
			doc.name = f"RANDOM-{n}"
			_path, body = payload.build(doc, AeProfile())
			self.assertEqual(self.wafeq.validate("InvoiceRequest", body), [], values)
			self.assert_books_match(doc, body)

	def test_export(self):
		doc = self.invoice(
			customer="London Ltd",
			vat=False,
			custom_vat_category="Z - Zero rated",
			currency="USD",
			conversion_rate=3.6725,
		)
		doc.submit()
		body = self.sent(doc)
		self.assertEqual(body["transaction_type_code"], "00000001")
		self.assertEqual(body["delivery_address"]["country"], "GB")
		self.assertNotIn("id", body["customer"])
		self.assertEqual(body["line_items"][0]["tax_percent"], 0)
		self.assert_books_match(doc)

	def test_iban_follows_the_invoice_currency(self):
		rows = [
			frappe._dict(iban="AE07 0331", is_default=1, account="AED"),
			frappe._dict(iban="AE62 0331", is_default=0, account="USD"),
		]
		for currency, expected in (("AED", "AE07 0331"), ("USD", "AE62 0331"), ("EUR", "AE07 0331")):
			with (
				patch.object(payload.frappe, "get_all", return_value=rows),
				patch.object(payload.frappe.db, "get_value", side_effect=lambda _dt, name, _field: name),
			):
				self.assertEqual(
					payload._iban_for(frappe._dict(company=COMPANY, currency=currency)), expected
				)

	def test_free_zone_and_export_together(self):
		doc = self.invoice(
			customer="London Ltd",
			vat=False,
			custom_vat_category="Z - Zero rated",
			custom_invoice_transaction_type_code="1XXXXXX : Free trade zone transaction",
		)
		doc.submit()
		body = self.sent(doc)
		self.assertEqual(body["transaction_type_code"], "10000001")
		self.assertEqual(body["beneficiary"]["identifier"], "London Ltd")

	def test_mixed_vat_and_reverse_charge(self):
		for title, values in {
			"Exempt T": ("E - Exempt from tax", "DL8.46.1 - Certain financial services", None),
			"RCM T": ("AE - VAT Reverse Charge", None, "DL8.48.8.2 - Electronic Devices"),
		}.items():
			ensure(
				"Item Tax Template",
				f"{title} - {self.abbr}",
				title=title,
				company=COMPANY,
				custom_vat_category=values[0],
				custom_vat_exemption_reason_code=values[1],
				custom_rcm_nature_code=values[2],
				taxes=[{"tax_type": self.vat, "tax_rate": 0}],
			)
		doc = self.invoice(
			items=[
				{"item_code": "Consulting", "qty": 1, "rate": 1000},
				{
					"item_code": "Software Licence",
					"qty": 1,
					"rate": 200,
					"item_tax_template": f"Exempt T - {self.abbr}",
				},
				{"item_code": "Phone", "qty": 4, "rate": 1800, "item_tax_template": f"RCM T - {self.abbr}"},
			],
			additional_discount_percentage=5,
			apply_discount_on="Net Total",
		)
		doc.submit()
		lines = self.sent(doc)["line_items"]
		self.assertEqual([x["tax_category"] for x in lines], ["S", "E", "AE"])
		self.assertEqual(lines[1]["tax_exemption_reason_code"], "DL8.46.1")
		self.assertEqual(
			(lines[2]["reverse_charge_goods_type"], lines[2]["gtin"]), ("DL8.48.8.2", "9520123456788")
		)
		self.assert_books_match(doc)

	def test_wrong_invoices_are_stopped_before_submit(self):
		charge = self.invoice(save=False)
		charge.append(
			"taxes",
			{
				"charge_type": "Actual",
				"account_head": f"Freight and Forwarding Charges - {self.abbr}",
				"tax_amount": 50,
				"description": "Delivery",
			},
		)
		charge.insert()
		cases = (
			(self.invoice(vat=False), "VAT on this invoice"),
			(self.invoice(custom_vat_category="Z - Zero rated"), "VAT on this invoice"),
			(self.invoice(customer="Nobody LLC"), "no TRN"),
			(charge, "has no VAT on it"),
		)
		frappe.db.commit()  # keep the setup when a submit rolls back  # nosemgrep
		for doc, reason in cases:
			with self.subTest(reason), self.assertRaises(frappe.ValidationError) as e:
				doc.submit()
			self.assertIn(reason, str(e.exception))
			frappe.db.rollback()
			self.assertEqual(frappe.db.get_value("Sales Invoice", doc.name, "docstatus"), 0)
		self.assertEqual(self.wafeq.docs, {})

	def test_charges(self):
		freight = f"Freight and Forwarding Charges - {self.abbr}"
		for name, values, vat in (
			("with VAT", {}, True),
			(
				"with VAT and discount",
				dict(additional_discount_percentage=10, apply_discount_on="Net Total"),
				True,
			),
			(
				"with VAT and discount on the total",
				dict(discount_amount=100, apply_discount_on="Grand Total"),
				True,
			),
			("zero-rated", dict(custom_vat_category="Z - Zero rated"), False),
		):
			with self.subTest(name):
				doc = self.invoice(vat=False, save=False, **values)
				doc.append(
					"taxes",
					{
						"charge_type": "Actual",
						"account_head": freight,
						"tax_amount": 50.55,
						"description": "Delivery",
					},
				)
				if vat:
					doc.append(
						"taxes",
						{
							"charge_type": "On Previous Row Total",
							"row_id": 1,
							"account_head": self.vat,
							"rate": 5,
							"description": "VAT 5%",
						},
					)
				doc.insert()
				doc.submit()
				body = self.sent(doc)
				self.assertEqual(
					(body["charges"][0]["amount"], body["charges"][0]["tax_category"]),
					("50.55", "S" if vat else "Z"),
				)
				self.assertEqual(totals(body)[2], Decimal(str(doc.rounded_total or doc.grand_total)))

	def test_advances_vat_date_and_card(self):
		advance = self.invoice(items=[{"item_code": "Consulting", "qty": 1, "rate": 1000}])
		advance.submit()
		doc = self.invoice(
			items=[{"item_code": "Consulting", "qty": 1, "rate": 9000}],
			custom_wafeq_tax_point_date=add_days(nowdate(), -10),
			custom_wafeq_card_digits="4242",
			custom_wafeq_card_network="VISA",
			custom_wafeq_advances=[
				{"sales_invoice": advance.name},
				{"invoice_number": "OLD-1", "issue_date": "2026-10-01"},
			],
		)
		doc.submit()
		body = self.sent(doc)
		self.assertEqual(
			body["preceding_invoices"],
			[
				{"invoice_number": advance.name, "issue_date": nowdate()},
				{"invoice_number": "OLD-1", "issue_date": "2026-10-01"},
			],
		)
		self.assertEqual(body["tax_point_date"], add_days(nowdate(), -10))
		self.assertEqual(
			body["payment_means"],
			{"code": "48", "card": {"account_number_suffix": "4242", "network_id": "VISA"}},
		)
		self.assert_books_match(doc)
		self.assertFalse(frappe.copy_doc(doc, ignore_no_copy=False).custom_wafeq_tax_point_date)

	def test_bad_entries_are_stopped(self):
		draft = self.invoice()
		frappe.db.commit()  # keep the setup when a submit rolls back  # nosemgrep
		for values, reason in (
			(dict(custom_wafeq_advances=[{"sales_invoice": draft.name}]), "not a submitted"),
			(dict(custom_wafeq_tax_point_date=add_days(nowdate(), 1)), "cannot be after"),
			(
				dict(custom_wafeq_card_digits="4242424242424242"[:6] + "x", custom_wafeq_card_network="VISA"),
				"last 4 to 6",
			),
			(dict(custom_wafeq_agent=1, custom_wafeq_principal_trn="123"), "principal's TRN"),
			(dict(custom_wafeq_summary=1), "Period From"),
			(dict(custom_wafeq_margin=1), "margin scheme"),
			(dict(custom_wafeq_export=1), "delivery address is in the UAE"),
		):
			with self.subTest(reason):
				doc = self.invoice(save=False, **values)
				doc.name = "BAD"
				doc.run_method("calculate_taxes_and_totals")
				with self.assertRaises(frappe.ValidationError) as e:
					payload.build(doc, AeProfile())
				self.assertIn(reason, str(e.exception))

	def test_every_scenario(self):
		period = dict(custom_wafeq_period_start="2026-11-01", custom_wafeq_period_end="2026-11-30")
		for values, flags in (
			(dict(custom_wafeq_free_zone=1, custom_wafeq_continuous=1, **period), "10001000"),
			(dict(custom_wafeq_deemed=1), "01000000"),
			(dict(custom_wafeq_margin=1, custom_vat_category="N - Margin scheme", vat=False), "00100000"),
			(dict(custom_wafeq_summary=1, **period), "00010000"),
			(dict(custom_wafeq_agent=1, custom_wafeq_principal_trn="100111111100003"), "00000100"),
			(dict(custom_wafeq_ecommerce=1), "00000010"),
			(
				dict(
					custom_wafeq_free_zone=1,
					custom_wafeq_ecommerce=1,
					customer="London Ltd",
					vat=False,
					custom_vat_category="Z - Zero rated",
				),
				"10000011",
			),
			(
				dict(
					custom_wafeq_free_zone=1,
					custom_invoice_transaction_type_code="XXXX1XX : Continuous / repeated supply",
				),
				"10001000",
			),
		):
			with self.subTest(flags):
				doc = self.invoice(**values)
				doc.submit()
				self.assertEqual(self.sent(doc)["transaction_type_code"], flags)
				self.assert_books_match(doc)

	def test_point_of_sale(self):
		cash = frappe.db.get_value("Account", {"company": COMPANY, "account_type": "Cash", "is_group": 0})
		ensure(
			"Mode of Payment",
			"Card T",
			mode_of_payment="Card T",
			type="Bank",
			custom_payment_means_codes="54 - Credit card",
			accounts=[{"company": COMPANY, "default_account": cash}],
		)
		doc = self.invoice(
			is_pos=1,
			custom_wafeq_card_digits="1234",
			custom_wafeq_card_network="Mastercard",
			payments=[{"mode_of_payment": "Card T", "amount": 4725, "account": cash}],
		)
		doc.submit()
		self.assertEqual(doc.outstanding_amount, 0)
		self.assertEqual(self.sent(doc)["payment_means"]["code"], "54")

	def test_unticked_invoice_is_not_sent(self):
		doc = self.invoice(custom_submit_to_fta=0)
		doc.submit()
		self.assertEqual(self.wafeq.calls, [])

	def test_credit_note(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		doc = self.invoice()
		doc.submit()
		doc.reload()
		credit = make_sales_return(doc.name)
		credit.items[0].qty = -2
		credit.custom_credit_note_reason_code = "DL8.61.1.D-Buyer"
		credit.insert()
		self.assertNotEqual(credit.custom_document_id, doc.custom_document_id)
		credit.submit()
		body = self.sent(credit)
		self.assertEqual(body["previous_document_id"], doc.custom_document_id)
		self.assertEqual(body["credit_note_reason_code"], "DL8.61.1.D")
		self.assertEqual(body["line_items"][0]["quantity"], 2)
		self.assert_books_match(credit)

	def test_credit_note_for_invoice_from_before_wafeq(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		doc = self.invoice(custom_submit_to_fta=0)
		doc.submit()
		credit = make_sales_return(doc.name)
		credit.custom_submit_to_fta = 1
		credit.insert()
		credit.submit()
		body = self.sent(credit)
		self.assertEqual(
			(body["previous_invoice_source"], body["previous_invoice_number"]), ("external", doc.name)
		)


class TestTrouble(Base):
	def send_again(self, doc):
		from einvoice_erpgulf.core.submit_sales import send_einvoice

		send_einvoice(doc.name)
		doc.reload()

	def test_check_unavailable_does_not_block(self):
		self.wafeq.check_down = True
		doc = self.invoice()
		doc.submit()
		self.sent(doc)

	def test_lost_answer_never_sends_twice(self):
		self.wafeq.lose_answer = True
		doc = self.invoice()
		doc.submit()
		doc.reload()
		self.assertEqual((doc.docstatus, doc.custom_einvoice_status), (1, "Not Submitted"))
		self.assertEqual(len(self.wafeq.docs), 1)
		self.wafeq.lose_answer = False
		self.send_again(doc)
		self.assertEqual(len(self.wafeq.docs), 1)
		self.assertEqual(doc.custom_einvoice_status, "Success")
		self.assertEqual(
			len(
				{c[2]["Idempotency-Key"] for c in self.wafeq.calls if c[1] == "/invoices" and c[0] == "POST"}
			),
			1,
		)

	def test_lost_answer_is_found_by_the_hourly_job(self):
		self.wafeq.lose_answer = True
		doc = self.invoice()
		doc.submit()
		self.wafeq.lose_answer = False
		self.wafeq.docs["inv_00000000000000000000"]["tdd_status"] = "reported"
		self.wafeq.xml["inv_00000000000000000000"] = "<Invoice/>"
		pdf = io.BytesIO()
		writer = PdfWriter()
		writer.add_blank_page(100, 100)
		writer.write(pdf)
		with patch("frappe.get_print", return_value=pdf.getvalue()):
			reconcile.reconcile_all()
		doc.reload()
		self.assertEqual((doc.custom_einvoice_status, doc.custom_reporting_status), ("Success", "reported"))
		self.assertTrue(doc.custom_document_xml and doc.custom_document_pdf)

	def test_lost_answer_then_changed_customer(self):
		self.wafeq.lose_answer = True
		doc = self.invoice(po_no="A")
		doc.submit()
		self.wafeq.lose_answer = False
		frappe.db.set_value("Sales Invoice", doc.name, "po_no", "B")  # a different body, so a different key
		self.send_again(doc)
		self.assertEqual((len(self.wafeq.docs), doc.custom_einvoice_status), (1, "Success"))

	def test_refusal_is_not_logged_as_success_and_can_be_retried(self):
		self.wafeq.script = [
			(402, {"detail": {"code": "wallet_insufficient_funds", "message": "No credits"}})
		]
		doc = self.invoice()
		doc.submit()
		doc.reload()
		self.assertEqual(
			(doc.custom_einvoice_status, doc.custom_reporting_status), ("Not Submitted", "failed")
		)
		self.assertFalse(frappe.db.exists("E-Invoice Success Log", {"invoice_number": doc.name}))
		first = self.wafeq.calls[-1][2]["Idempotency-Key"]
		self.send_again(doc)
		self.assertNotEqual(first, self.wafeq.calls[-1][2]["Idempotency-Key"])
		self.assertEqual(doc.custom_einvoice_status, "Success")

	def test_short_outage_is_retried(self):
		self.wafeq.script = [requests.ConnectionError(), (503, {"detail": {"code": "smp_unavailable"}})]
		doc = self.invoice()
		doc.submit()
		self.sent(doc)
		self.assertEqual(len(self.wafeq.docs), 1)

	def test_sent_invoice_is_not_sent_again(self):
		doc = self.invoice()
		doc.submit()
		self.send_again(doc)
		self.assertEqual(len(self.wafeq.docs), 1)
		self.assertEqual(doc.custom_einvoice_status, "Success")

	def test_buyer_rejection_then_correction(self):
		doc = self.invoice()
		doc.submit()
		doc.reload()
		old = doc.custom_document_id
		self.wafeq.docs[old].update(
			delivery_status="rejected",
			delivery_reason_code="BV",
			tdd_status="withdrawn",
			reporting_recovery={"state": "withdrawn"},
		)
		self.wafeq.docs[old]["reporting_recovery"] = {"state": "withdrawal_queued"}
		webhook.refresh(old)
		doc.reload()
		self.assertEqual(
			(doc.custom_einvoice_status, doc.custom_reporting_status), ("Success", "withdrawing")
		)
		self.assertNotIn("withdrawing", adapter_module.WafeqAdapter.FINAL_REPORTING_STATUSES)
		self.wafeq.docs[old]["reporting_recovery"] = {"state": "withdrawn"}
		webhook.refresh(old)
		webhook.refresh(old)
		doc.reload()
		self.assertEqual(
			(doc.custom_einvoice_status, doc.custom_reporting_status), ("Not Submitted", "withdrawn")
		)
		self.assertEqual(
			frappe.db.count("Comment", {"reference_name": doc.name, "content": ["like", "%rejected%"]}), 1
		)
		self.send_again(doc)
		self.assertEqual(self.sent(doc)["corrects_document_id"], old)

	def test_key_must_match_environment(self):
		a = adapter_module.WafeqAdapter(frappe.get_doc("E-Invoice Provider Settings", self.row))
		a.settings.custom_environment = "Production"
		self.assertRaises(frappe.ValidationError, a._api_key)

	def test_verify_button(self):
		from einvoice_erpgulf.core.verify_token import verify_auth

		self.assertEqual(verify_auth(provider_settings=self.row)["status"], "success")


class TestBuying(Base):
	def bill(self, **values):
		doc = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"company": COMPANY,
				"supplier": "Supplier LLC",
				"supplier_address": self.supplier,
				"posting_date": nowdate(),
				"due_date": nowdate(),
				"bill_no": frappe.generate_hash(length=8),
				"custom_vat_category": "S - Standard rated",
				"items": [{"item_code": "Consulting", "qty": 1, "rate": 100}],
				"taxes": [
					{
						"charge_type": "On Net Total",
						"account_head": self.vat,
						"rate": 5,
						"description": "VAT 5%",
					}
				],
				**values,
			}
		)
		return doc.insert()

	def test_supplier_bill_is_not_sent_or_polled(self):
		doc = self.bill()
		doc.submit()
		doc.reload()
		self.assertEqual((doc.docstatus, doc.custom_document_id or None), (1, None))
		self.assertEqual(self.wafeq.calls, [])
		polled = frappe.get_all("Purchase Invoice", {"name": doc.name, "custom_document_id": ["is", "set"]})
		self.assertEqual(polled, [])

	def test_self_billed(self):
		doc = self.bill(custom_submit_to_authority=1)
		doc.submit()
		self.assertEqual(self.wafeq.calls[-1][1], "/self-billing/invoices")
		self.assertEqual(self.sent(doc)["supplier"]["id"], "0235:1000000001")

	UBL = """<{root} xmlns="urn:oasis:names:specification:ubl:schema:xsd:{root}-2"
		xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
		xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2">
		<cbc:ID>{number}</cbc:ID><cbc:IssueDate>2026-12-20</cbc:IssueDate><cbc:{root}TypeCode>{code}</cbc:{root}TypeCode>
		<cbc:DocumentCurrencyCode>AED</cbc:DocumentCurrencyCode>{extra}
		<cac:AccountingSupplierParty><cac:Party><cac:PartyTaxScheme><cbc:CompanyID>100000000100003</cbc:CompanyID></cac:PartyTaxScheme>
		<cac:PartyLegalEntity><cbc:RegistrationName>Supplier LLC</cbc:RegistrationName></cac:PartyLegalEntity></cac:Party></cac:AccountingSupplierParty>
		<cac:{root}Line><cbc:ID>1</cbc:ID><cbc:{verb}Quantity unitCode="H87">4</cbc:{verb}Quantity>
		<cbc:LineExtensionAmount currencyID="AED">90.00</cbc:LineExtensionAmount><cac:Item><cbc:Name>Consulting</cbc:Name>
		<cac:ClassifiedTaxCategory><cbc:ID>S</cbc:ID><cbc:Percent>5</cbc:Percent></cac:ClassifiedTaxCategory></cac:Item>
		<cac:Price><cbc:PriceAmount currencyID="AED">25</cbc:PriceAmount></cac:Price></cac:{root}Line></{root}>"""

	def receive(self, root="Invoice", code="380", wrap=False, number="S-77", extra=""):
		doc_id = f"inv_{frappe.generate_hash(length=20)}"
		xml = self.UBL.format(
			root=root,
			code=code,
			number=number,
			extra=extra,
			verb="Credited" if root == "CreditNote" else "Invoiced",
		)
		if wrap:
			xml = f'<StandardBusinessDocument xmlns="http://x"><Header/>{xml}</StandardBusinessDocument>'
		self.wafeq.xml[doc_id] = xml
		self.wafeq.docs[doc_id] = {
			"id": doc_id,
			"direction": "inbound",
			"issue_date": nowdate(),
			"invoice_number": "S-77",
			"_list": "/credit-notes" if root == "CreditNote" else "/invoices",
			"created_at": "x",
		}
		return doc_id

	def test_received_bill_becomes_a_draft(self):
		from einvoice_erpgulf.core.incoming import create_purchase_invoice_from_fta

		doc_id = self.receive(wrap=True)
		reconcile.reconcile_all()
		reconcile.reconcile_all()
		names = frappe.get_all(incoming.DOCTYPE, {"document_id": doc_id}, pluck="name")
		self.assertEqual(len(names), 1)
		frappe.defaults.set_user_default("Company", COMPANY)
		result = create_purchase_invoice_from_fta(names[0])
		self.assertNotIn("error", result, result)
		draft = frappe.get_doc("Purchase Invoice", result["purchase_invoice"])
		self.assertEqual((draft.docstatus, draft.grand_total, draft.items[0].rate), (0, 94.5, 22.5))
		self.assertEqual(draft.custom_document_id, doc_id)
		draft.bill_no, draft.supplier_address = "S-77", self.supplier
		draft.save()
		draft.submit()  # our own copy of their bill: must not be sent back out
		draft.reload()
		self.assertEqual(draft.custom_document_id, doc_id)
		self.assertFalse([c for c in self.wafeq.calls if c[0] == "POST"])

	def test_self_billing_does_not_become_a_bill(self):
		from einvoice_erpgulf.core.incoming import get_fta_incoming_invoices

		for root, code, status in (("Invoice", "389", "Self-billed"), ("CreditNote", "261", "Self-billed")):
			with self.subTest(code):
				doc_id = self.receive(root, code)
				reconcile.reconcile_all()
				record = frappe.get_doc(incoming.DOCTYPE, {"document_id": doc_id})
				self.assertEqual(record.status, status)
				self.assertNotIn(record.name, [x.name for x in get_fta_incoming_invoices()])
				self.assertTrue(incoming.create_draft(record.name).get("error"))

	ALLOWANCE = """<cac:AllowanceCharge><cbc:ChargeIndicator>false</cbc:ChargeIndicator>
		<cbc:Amount currencyID="AED">10.00</cbc:Amount></cac:AllowanceCharge>
		<cac:LegalMonetaryTotal><cbc:PayableAmount currencyID="AED">84.00</cbc:PayableAmount></cac:LegalMonetaryTotal>"""

	def import_(self, doc_id):
		reconcile.reconcile_all()
		record = frappe.db.get_value(incoming.DOCTYPE, {"document_id": doc_id})
		frappe.defaults.set_user_default("Company", COMPANY)
		return incoming.create_draft(record), record

	def test_discounted_bill_then_supplier_credit_note(self):
		bill_no, credit_no = f"B-{frappe.generate_hash(length=6)}", f"C-{frappe.generate_hash(length=6)}"
		credit_id = self.receive(
			"CreditNote",
			"381",
			number=credit_no,
			extra=self.ALLOWANCE
			+ f"""<cac:BillingReference>
			<cac:InvoiceDocumentReference><cbc:ID>{bill_no}</cbc:ID></cac:InvoiceDocumentReference></cac:BillingReference>""",
		)
		early, record = self.import_(credit_id)
		self.assertIn(bill_no, early["message"])  # their invoice is not in the books yet

		result, _record = self.import_(self.receive(number=bill_no, extra=self.ALLOWANCE))
		bill = frappe.get_doc("Purchase Invoice", result["purchase_invoice"])
		self.assertEqual(
			(bill.bill_no, bill.docstatus, bill.discount_amount, bill.grand_total), (bill_no, 0, 10, 84)
		)
		self.assertFalse(
			frappe.db.exists(
				"Comment", {"reference_name": bill.name, "content": ["like", "Check this draft%"]}
			)
		)
		bill.supplier_address = self.supplier
		bill.submit()

		result = incoming.create_draft(record)
		self.assertNotIn("error", result, result)
		note = frappe.get_doc("Purchase Invoice", result["purchase_invoice"])
		self.assertEqual(
			(note.is_return, note.return_against, note.docstatus, note.grand_total, note.bill_no),
			(1, bill.name, 0, -84, credit_no),
		)
		note.submit()
		self.assertTrue(incoming.create_draft(record).get("error"))  # not twice
		self.assertFalse([c for c in self.wafeq.calls if c[0] == "POST"])

	def test_one_unreadable_document_does_not_block_the_rest(self):
		bad, good = self.receive(), self.receive()
		self.wafeq.xml[bad] = "not an invoice"
		reconcile.reconcile_all()
		self.assertFalse(frappe.db.exists(incoming.DOCTYPE, {"document_id": bad}))
		self.assertTrue(frappe.db.exists(incoming.DOCTYPE, {"document_id": good}))

	def test_button_uses_our_import(self):
		hooks = frappe.get_hooks("override_whitelisted_methods")
		self.assertEqual(
			hooks["einvoice_erpgulf.core.incoming.create_purchase_invoice_from_fta"],
			["einvoice_erpgulf.countries.ae.providers.wafeq.incoming.create_draft"],
		)


class TestWebhookAndSafety(unittest.TestCase):
	@unittest.skipUnless(LIBRARIES, "needs standardwebhooks")
	def test_signature_matches_the_official_library(self):
		from datetime import datetime, timezone

		from standardwebhooks.webhooks import Webhook

		raw, now = b'{"type":"document.reported"}', int(time.time())
		signature = Webhook(SECRET).sign("evt_1", datetime.fromtimestamp(now, timezone.utc), raw.decode())
		good = (SECRET, "evt_1", str(now), signature, raw)
		self.assertTrue(webhook.verify(*good))
		self.assertTrue(webhook.verify(*good[:3], "v1,AAAA " + signature, raw))
		for i, bad in (
			(0, "whsec_" + base64.b64encode(b"other").decode()),
			(0, None),
			(0, "not base64!"),
			(1, "evt_2"),
			(2, str(now - 900)),
			(2, "soon"),
			(3, "v1,AAAA"),
			(3, ""),
			(4, raw + b" "),
		):
			args = list(good)
			args[i] = bad
			self.assertFalse(webhook.verify(*args), (i, bad))

	def test_xml_entities_are_not_expanded(self):
		evil = b'<!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/hostname">]><Invoice>&x;</Invoice>'
		with open("/etc/hostname") as f:
			self.assertNotIn(f.read().strip(), unwrap(evil))
		self.assertRaises(WafeqError, unwrap, b"not xml")

	def test_units(self):
		self.assertEqual(
			[payload.unit_code(u) for u in ("Nos", "Hour", "Month", None)], ["H87", "HUR", "MON", "H87"]
		)
