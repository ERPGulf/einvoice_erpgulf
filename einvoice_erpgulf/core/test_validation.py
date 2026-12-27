"""validate_party_endpoint: an invoice must have a Peppol ID or Tax ID to be delivered to.
No site needed: python -m unittest einvoice_erpgulf.core.test_validation"""
import unittest
from types import SimpleNamespace
from unittest import mock

from einvoice_erpgulf.core import validation
from einvoice_erpgulf.countries.ae.profile import PROFILE as AE


class Throw(Exception):
	pass


def _throw(msg, *args, **kwargs):
	raise Throw(msg)


def run(doc, party_values, profile=AE):
	"""party_values: {(doctype, fieldname-or-tuple): value} answered by frappe.db.get_value."""
	def get_value(doctype, name, field):
		return party_values.get((doctype, tuple(field) if isinstance(field, list) else field))

	with mock.patch.object(validation.frappe, "db", SimpleNamespace(get_value=get_value)), \
			mock.patch.object(validation.frappe, "throw", side_effect=_throw), \
			mock.patch.object(validation, "_", side_effect=lambda s: s):
		validation.validate_party_endpoint(doc, profile)


def sales(**kw):
	d = {"doctype": "Sales Invoice", "customer": "C1", "custom_invoice_transaction_type_code": None}
	d.update(kw)
	return SimpleNamespace(**d, get=lambda k, default=None: d.get(k, default))


FIELDS = ("custom_peppol_id", "tax_id")


class TestValidatePartyEndpoint(unittest.TestCase):
	def test_blocks_customer_without_peppol_or_trn(self):
		with self.assertRaises(Throw) as e:
			run(sales(), {("Customer", FIELDS): (None, None)})
		self.assertIn("C1", str(e.exception))

	def test_blank_strings_count_as_missing(self):
		with self.assertRaises(Throw):
			run(sales(), {("Customer", FIELDS): ("  ", "")})

	def test_peppol_id_alone_is_enough(self):
		run(sales(), {("Customer", FIELDS): ("0235:1043951951", None)})

	def test_trn_alone_is_enough(self):
		run(sales(), {("Customer", FIELDS): (None, "104212812200003")})

	def test_b2c_customer_is_skipped(self):
		run(sales(), {("Customer", "custom_is_b2c_customer"): 1, ("Customer", FIELDS): (None, None)})

	def test_deemed_supply_is_skipped(self):
		doc = sales(custom_invoice_transaction_type_code="X1XXXXX : Deemed supply transaction")
		run(doc, {("Customer", FIELDS): (None, None)})

	def test_free_zone_flag_still_needs_endpoint(self):
		doc = sales(custom_invoice_transaction_type_code="1XXXXXX : Free trade zone transaction")
		with self.assertRaises(Throw):
			run(doc, {("Customer", FIELDS): (None, None)})

	def test_purchase_checks_the_supplier(self):
		doc = SimpleNamespace(doctype="Purchase Invoice", supplier="S1", get=lambda k, d=None: None)
		with self.assertRaises(Throw) as e:
			run(doc, {("Supplier", FIELDS): (None, None)})
		self.assertIn("S1", str(e.exception))
		run(doc, {("Supplier", FIELDS): (None, "100999999900003")})


if __name__ == "__main__":
	unittest.main()
