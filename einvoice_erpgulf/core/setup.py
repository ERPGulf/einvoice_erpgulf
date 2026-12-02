"""Install / migrate hooks.

1. Shared fields come from core/custom_fields.py (Sales / Purchase Invoice,
   items, Item Tax Template, Mode of Payment, Company, Customer, Supplier).
2. Country fields (countries/<cc>/custom_fields.py, and
   countries/<cc>/fixtures/custom_field.json for a region field on Address)
   are installed
   here, only for countries that have at least one Company - a Belgian
   site never sees an Emirate field. Create the Company, then run
   ``bench --site <site> migrate`` (or Setup > E-Invoice > Install Country Fields).
3. Provider dropdowns are extended with every registered adapter name.
"""

import importlib
import os

import frappe
from frappe.query_builder.functions import IfNull

from einvoice_erpgulf.core.permissions import INVOICE_DOCTYPES
from einvoice_erpgulf.core.registry import _countries, get_profile_for_country, sync_provider_options


def _country_fixture_path(profile):
	module_path = os.path.dirname(frappe.get_module(profile.__class__.__module__).__file__)
	return os.path.join(module_path, "fixtures", "custom_field.json")


def _country_code_fields(profile):
	"""CUSTOM_FIELDS of countries/<cc>/custom_fields.py, or {} for a country without one."""
	module = profile.__class__.__module__.rsplit(".", 1)[0] + ".custom_fields"
	try:
		return importlib.import_module(module).CUSTOM_FIELDS
	except ModuleNotFoundError as e:
		if e.name != module:
			raise
		return {}


def _country_field_keys(profile):
	keys = {(dt, df["fieldname"]) for dt, dfs in _country_code_fields(profile).items() for df in dfs}
	path = _country_fixture_path(profile)
	if os.path.exists(path):
		keys.update((e["dt"], e["fieldname"]) for e in frappe.get_file_json(path))
	return keys


def countries_in_use():
	"""Country names (as on Company.country) that have a profile and a Company."""
	known = _countries()
	rows = frappe.get_all("Company", fields=["country"], distinct=True)
	return sorted({r.country for r in rows if r.country in known})


def sync_country_fields(countries=None):
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	from einvoice_erpgulf.core.custom_fields import create_fields

	countries = countries or countries_in_use()
	multi = len(countries) > 1
	for country in countries:
		profile = get_profile_for_country(country)
		code_fields = _country_code_fields(profile)
		if code_fields:
			create_fields(code_fields)
		path = _country_fixture_path(profile)
		if not os.path.exists(path):
			continue
		entries = frappe.get_file_json(path)
		fields = {}
		for entry in entries:
			# On a multi-country site the Company-level labels stay generic.
			if multi and entry.get("dt") == "Company":
				continue
			entry = dict(entry)
			for key in ("doctype", "name", "modified", "creation", "owner", "modified_by", "docstatus", "idx"):
				entry.pop(key, None)
			dt = entry.pop("dt")
			fields.setdefault(dt, []).append(entry)
		if fields:
			create_custom_fields(fields, update=True)
	frappe.clear_cache()


@frappe.whitelist()
def install_country_fields():
	"""Button / bench execute entry point: install fields for every country in use."""
	frappe.only_for("System Manager")
	countries = countries_in_use()
	sync_country_fields(countries)
	return countries


# ---------------------------------------------------------------- settings consolidation
OLD_SETTINGS_DOCTYPE = "E-Invoice Provider Settings"
SETTINGS_DOCTYPE = "E-Invoice Settings"

# Company custom fields that used to hold e-invoicing configuration. Their
# values now live on E-Invoice Settings (Use for Submission, Provider,
# Allow Credit Note without Original Invoice).
OLD_COMPANY_FIELDS = (
	"custom_tab_7",
	"custom_uae_einvoicing",
	"custom_einvoice_enabled",
	"custom_einvoice_provider",
	"custom_allow_creditnote_without_original_invoice_in_the_system",
)


def rename_settings_doctype():
	"""E-Invoice Provider Settings -> E-Invoice Settings, keeping table and rows."""
	if frappe.db.exists("DocType", OLD_SETTINGS_DOCTYPE) and not frappe.db.exists("DocType", SETTINGS_DOCTYPE):
		frappe.rename_doc("DocType", OLD_SETTINGS_DOCTYPE, SETTINGS_DOCTYPE, force=True)

	# Custom Fields are named "<doctype>-<fieldname>"; rename_doc already re-pointed their dt.
	for cf in frappe.get_all(
		"Custom Field",
		filters={"dt": ["in", [OLD_SETTINGS_DOCTYPE, SETTINGS_DOCTYPE]]},
		fields=["name", "fieldname"],
	):
		target = f"{SETTINGS_DOCTYPE}-{cf.fieldname}"
		if cf.name != target and not frappe.db.exists("Custom Field", target):
			frappe.db.set_value("Custom Field", cf.name, "dt", SETTINGS_DOCTYPE, update_modified=False)
			frappe.rename_doc("Custom Field", cf.name, target, force=True)

	frappe.db.sql(
		"update `tabProperty Setter` set doc_type=%s where doc_type=%s",
		(SETTINGS_DOCTYPE, OLD_SETTINGS_DOCTYPE),
	)


def move_company_einvoice_settings():
	"""Copy the old Company e-invoicing fields onto E-Invoice Settings, then
	remove them from Company. Safe to run more than once.

	- Company "E-Invoice Enabled" + "Accredited Service Provider" -> the
	  company's enabled row for that provider gets Use for Submission.
	- "Allow credit-note without original invoice" -> copied to every row of
	  the company.
	"""
	columns = set(frappe.db.get_table_columns("Company"))
	read = [f for f in OLD_COMPANY_FIELDS if f in columns and f not in ("custom_tab_7", "custom_uae_einvoicing")]

	if read and frappe.db.table_exists(SETTINGS_DOCTYPE):
		for company in frappe.get_all("Company", fields=["name", *read]):
			if company.get("custom_allow_creditnote_without_original_invoice_in_the_system"):
				frappe.db.set_value(
					SETTINGS_DOCTYPE,
					{"company": company.name},
					"allow_credit_note_without_original",
					1,
					update_modified=False,
				)

			if not (company.get("custom_einvoice_enabled") and company.get("custom_einvoice_provider")):
				continue
			if frappe.db.exists(SETTINGS_DOCTYPE, {"company": company.name, "use_for_submission": 1}):
				continue

			row = frappe.db.get_value(
				SETTINGS_DOCTYPE,
				{"company": company.name, "provider": company.custom_einvoice_provider, "enabled": 1},
				"name",
				order_by="modified desc",
			)
			if row:
				frappe.db.set_value(SETTINGS_DOCTYPE, row, "use_for_submission", 1, update_modified=False)
			else:
				print(
					f"E-Invoice: {company.name} had e-invoicing enabled with "
					f"{company.custom_einvoice_provider}, but no enabled E-Invoice Settings row for it. "
					"Enable a row and tick Use for Submission to keep submitting."
				)

	for fieldname in OLD_COMPANY_FIELDS:
		drop_custom_field("Company", fieldname)


def after_migrate():
	from einvoice_erpgulf.core.custom_fields import make_custom_fields

	make_custom_fields()
	sync_country_fields()
	sync_provider_options()


def after_install():
	# A site moved over from uae_erpgulf (migrate_from_uae_erpgulf.py) still
	# carries the old Company fields and invoice response fields when this app
	# is installed.
	move_company_einvoice_settings()
	move_responses_to_log()
	move_fields_to_code()
	after_migrate()


# Fields that used to be fixture custom fields (custom_*) and are now defined
# in code under an e_inv_* name. None: the field is dropped.
_ITEM_MOVES = {
	"custom_item_type_codes": "e_inv_item_type",
	"custom_hs_code_": "e_inv_hs_code",
	"custom_sac_code": "e_inv_sac_code",
}
_INVOICE_MOVES = {
	"custom_einvoice_status": "e_inv_status",
	"custom_reporting_status": "e_inv_reporting_status",
	"custom_document_id": "e_inv_document_id",
	# The status ribbon is dropped: the sidebar status strip replaces it.
	"custom_einvoice_status_notification": None,
	"custom_vat_category": "e_inv_vat_category",
	"custom_invoice_note": "e_inv_note",
	"custom_invoice_transaction_type_code": "e_inv_transaction_type",
	"custom_vat_exemption_reason_code": "e_inv_vat_exemption_reason",
	"custom_rcm_nature_code": "e_inv_rcm_nature",
	"custom_credit_note_reason_code": "e_inv_credit_note_reason",
	"custom_frequency_billing_code_list": "e_inv_billing_frequency",
	"custom_om_transaction_type_code": "e_inv_om_transaction_type",
	"custom_om_credit_note_reason_code": "e_inv_om_credit_note_reason",
	"custom_om_vat_exemption_reason_code": "e_inv_om_vat_exemption_reason",
	"custom_om_zero_rating_reason_code": "e_inv_om_zero_rating_reason",
}
_REGISTRATION_MOVES = {
	"custom_legal_registration_identifier_type": "e_inv_legal_registration_identifier_type",
	"custom_legal_registration_authority": "e_inv_legal_registration_authority",
	"custom_trade_license_number": "e_inv_trade_license_number",
}
_PARTY_MOVES = {
	"custom_peppol_id": "e_inv_peppol_id",
	"custom_fz_beneficiary_id": "e_inv_fz_beneficiary_id",
}
FIELD_MOVES = {
	"Item": _ITEM_MOVES,
	"Item Tax Template": {
		"custom_vat_category": "e_inv_vat_category",
		"custom_vat_exemption_reason_code": "e_inv_vat_exemption_reason",
		"custom_rcm_nature_code": "e_inv_rcm_nature",
		"custom_om_vat_exemption_reason_code": "e_inv_om_vat_exemption_reason",
		"custom_om_zero_rating_reason_code": "e_inv_om_zero_rating_reason",
	},
	"Mode of Payment": {"custom_payment_means_codes": "e_inv_payment_means"},
	"Company": _REGISTRATION_MOVES,
	"Customer": {
		**_REGISTRATION_MOVES,
		**_PARTY_MOVES,
		"custom_is_b2c_customer": "e_inv_is_b2c_customer",
	},
	"Supplier": {
		**_REGISTRATION_MOVES,
		**_PARTY_MOVES,
		"custom_marmin_profile_id": "e_inv_marmin_profile_id",
	},
	"Sales Invoice": {
		**_INVOICE_MOVES,
		"custom_buyer_reference": "e_inv_buyer_reference",
		"custom_skip_validation_for_credit_note": "e_inv_skip_credit_note_validation",
		"custom_return_against_for_einvoice": "e_inv_return_against",
		"custom_section_break_nx3ls": None,
		"custom_column_break_dqzae": None,
	},
	"Purchase Invoice": {
		**_INVOICE_MOVES,
		"custom_submit_to_authority": "e_inv_submit_to_authority",
		"custom_payment_means_codes": "e_inv_payment_means",
		"custom_uae_integration": None,
		"custom_column_break_b0znq": None,
	},
	"Sales Invoice Item": {**_ITEM_MOVES, "custom_vat_category": "e_inv_vat_category"},
	"Purchase Invoice Item": _ITEM_MOVES,
}


def move_fields_to_code():
	"""Create the fields defined in code, copy each old custom field's values
	into its new field, then delete the old custom field and its column.
	Safe to run again."""
	from einvoice_erpgulf.core.custom_fields import make_custom_fields

	make_custom_fields()
	sync_country_fields()

	for doctype, moves in FIELD_MOVES.items():
		columns = set(frappe.db.get_table_columns(doctype))
		meta = frappe.get_meta(doctype)
		for old, new in moves.items():
			if new and old in columns:
				if new not in columns:
					# A country no Company is in: its new field isn't installed.
					if _has_values(doctype, old):
						# Never drop a column whose values have nowhere to go.
						print(f"E-Invoice: kept {doctype}.{old}, some records have a value in it.")
						continue
				else:
					# A new column may already hold its default, "Not Submitted", or 0 (a Check).
					empty = {"", "0", "Not Submitted", meta.get_field(new).default or ""}
					frappe.db.sql(
						f"update `tab{doctype}` set `{new}` = `{old}` "
						f"where ifnull(`{old}`, '') != '' and ifnull(`{new}`, '') in %(empty)s",
						{"empty": tuple(empty)},
					)
			drop_custom_field(doctype, old)


# -------------------------------------------------- E-Invoice Submission Log
OLD_LOG_DOCTYPE = "E-Invoice Success Log"
LOG_DOCTYPE = "E-Invoice Submission Log"

# Invoice columns whose values now live on the invoice's E-Invoice Submission Log.
LOG_FIELD_MOVES = {
	"custom_submit_response": "submit_response",
	"custom_document_status_response": "status_response",
	"custom_document_xml": "document_xml",
	"custom_document_pdf": "document_pdf",
}


def rename_log_doctype():
	"""E-Invoice Success Log -> E-Invoice Submission Log, keeping table and rows."""
	if frappe.db.exists("DocType", OLD_LOG_DOCTYPE) and not frappe.db.exists("DocType", LOG_DOCTYPE):
		frappe.rename_doc("DocType", OLD_LOG_DOCTYPE, LOG_DOCTYPE, force=True)


def _link_old_logs():
	"""Logs written before E-Invoice Submission Log had Reference Type / Name only carry
	the invoice name in invoice_number. Link each to its invoice."""
	if "invoice_number" not in frappe.db.get_table_columns(LOG_DOCTYPE):
		return
	log = frappe.qb.DocType(LOG_DOCTYPE)
	rows = (
		frappe.qb.from_(log)
		.select(log.name, log.invoice_number)
		.where(IfNull(log.reference_name, "") == "")
		.where(IfNull(log.invoice_number, "") != "")
		.run(as_dict=True)
	)
	for row in rows:
		for doctype in INVOICE_DOCTYPES:
			if frappe.db.exists(doctype, row.invoice_number):
				frappe.db.set_value(
					LOG_DOCTYPE,
					row.name,
					{
						"reference_doctype": doctype,
						"reference_name": row.invoice_number,
						"title": f"{doctype} {row.invoice_number}",
					},
					update_modified=False,
				)
				break


def move_invoice_data_to_log():
	"""Copy each invoice's provider responses and XML / PDF links from its old
	columns onto its E-Invoice Submission Log (created where missing). A value already on
	the log is kept. Safe to run again."""
	_link_old_logs()
	now = frappe.utils.now()
	for doctype in INVOICE_DOCTYPES:
		columns = set(frappe.db.get_table_columns(doctype))
		moves = {old: new for old, new in LOG_FIELD_MOVES.items() if old in columns}
		if not moves:
			continue

		invoice = frappe.qb.DocType(doctype)
		has_value = None
		for old in moves:
			condition = IfNull(invoice[old], "") != ""
			has_value = condition if has_value is None else has_value | condition
		rows = (
			frappe.qb.from_(invoice)
			.select(invoice.name, *(invoice[old] for old in moves))
			.where(has_value)
			.run(as_dict=True)
		)

		# oldest first, so the newest log of an invoice wins
		logs = dict(
			frappe.get_all(
				LOG_DOCTYPE,
				filters={"reference_doctype": doctype},
				fields=["reference_name", "name"],
				order_by="creation asc",
				as_list=True,
			)
		)
		new_logs = []
		for row in rows:
			values = {new: row[old] for old, new in moves.items() if row[old]}
			if name := logs.get(row.name):
				current = frappe.db.get_value(LOG_DOCTYPE, name, list(values), as_dict=True)
				values = {key: value for key, value in values.items() if not current.get(key)}
				if values:
					frappe.db.set_value(LOG_DOCTYPE, name, values, update_modified=False)
			else:
				new_logs.append(
					(
						frappe.generate_hash(length=10),
						now,
						now,
						"Administrator",
						"Administrator",
						doctype,
						row.name,
						f"{doctype} {row.name}",
						*(values.get(new) for new in LOG_FIELD_MOVES.values()),
					)
				)
		if new_logs:
			frappe.db.bulk_insert(
				LOG_DOCTYPE,
				fields=[
					"name",
					"creation",
					"modified",
					"owner",
					"modified_by",
					"reference_doctype",
					"reference_name",
					"title",
					*LOG_FIELD_MOVES.values(),
				],
				values=new_logs,
			)


# Invoice fields that held the responses and documents, and their tab / column breaks.
RESPONSE_FIELDS = (
	"custom_integration_responses",
	"custom_submit_response",
	"custom_column_break_ear60",
	"custom_column_break_6q5x3",
	"custom_document_status_response",
	"custom_document_xml",
	"custom_document_pdf",
)


def move_responses_to_log():
	"""Move the invoices' responses and XML / PDF links onto their E-Invoice
	Submission Log, then delete those invoice fields and their columns."""
	move_invoice_data_to_log()
	for doctype in INVOICE_DOCTYPES:
		for fieldname in RESPONSE_FIELDS:
			drop_custom_field(doctype, fieldname)


# ---------------------------------------------------------------- row size
# MariaDB allows 65,535 bytes per row across all columns, and Sales Invoice
# carries fields from ERPNext and every installed app. Deleting a Custom Field
# leaves its column (and its bytes) in the table, so fields this app no longer
# needs are dropped here.

# Fields no code reads any more.
UNUSED_FIELDS = {"Sales Invoice": ("custom_company_country",)}


def drop_custom_field(doctype, fieldname):
	"""Delete this app's Custom Field and drop its column. A field that is still
	defined (a standard field, or another app's) is never dropped."""
	name = frappe.db.get_value("Custom Field", {"dt": doctype, "fieldname": fieldname})
	if name:
		frappe.delete_doc("Custom Field", name, force=True, ignore_permissions=True)
	frappe.clear_cache(doctype=doctype)

	if frappe.get_meta(doctype).has_field(fieldname):
		return
	if fieldname in frappe.db.get_table_columns(doctype):
		from frappe.model import delete_fields

		delete_fields({doctype: [fieldname]}, delete=1)


def _has_values(doctype, fieldname):
	"""True when a record holds something other than empty or the field's default."""
	if fieldname not in frappe.db.get_table_columns(doctype):
		return False
	default = frappe.db.get_value("Custom Field", {"dt": doctype, "fieldname": fieldname}, "default") or ""
	# NULL never matches "not in", so empty rows are skipped too.
	return bool(frappe.db.get_value(doctype, {fieldname: ("not in", ["", "0", default])}, "name"))


def remove_unused_country_fields():
	"""Remove the fields of countries no Company is in (Oman fields on a UAE-only
	site, for example). A field that already holds a value is kept."""
	from einvoice_erpgulf.core.custom_fields import get_all_custom_fields

	in_use = set(countries_in_use())
	keep, unused = set(), set()
	for country in _countries():
		keys = _country_field_keys(get_profile_for_country(country))
		(keep if country in in_use else unused).update(keys)

	shared = frappe.get_file_json(frappe.get_app_path("einvoice_erpgulf", "fixtures", "custom_field.json"))
	keep.update((e["dt"], e["fieldname"]) for e in shared)
	keep.update((dt, df["fieldname"]) for dt, dfs in get_all_custom_fields().items() for df in dfs)

	for doctype, fieldname in sorted(unused - keep):
		if not frappe.db.exists("Custom Field", {"dt": doctype, "fieldname": fieldname}):
			continue
		if _has_values(doctype, fieldname):
			print(f"E-Invoice: kept {doctype}.{fieldname}, some records have a value in it.")
			continue
		drop_custom_field(doctype, fieldname)


def reduce_invoice_row_size():
	"""Drop columns left behind by fields this app removed or moved, and the
	fields of countries the site does not use. Safe to run again."""
	for fieldname in OLD_COMPANY_FIELDS:
		drop_custom_field("Company", fieldname)
	move_fields_to_code()
	for doctype, fieldnames in UNUSED_FIELDS.items():
		for fieldname in fieldnames:
			drop_custom_field(doctype, fieldname)

	# Sites moved over from uae_erpgulf: rename_field copied these columns'
	# values to the new fields and left the old columns behind.
	from einvoice_erpgulf.migrate_from_uae_erpgulf import FIELD_RENAMES

	for doctype, old, _new in FIELD_RENAMES:
		drop_custom_field(doctype, old)

	remove_unused_country_fields()


def before_uninstall():
	"""Fields created in code are not removed with the app's module; delete them
	and their columns, so a later reinstall starts clean."""
	from einvoice_erpgulf.core.custom_fields import get_all_custom_fields

	fields = [(dt, df["fieldname"]) for dt, dfs in get_all_custom_fields().items() for df in dfs]
	for country in _countries():
		code_fields = _country_code_fields(get_profile_for_country(country))
		fields += [(dt, df["fieldname"]) for dt, dfs in code_fields.items() for df in dfs]
	# Country fields first: they hang off the shared fields.
	for doctype, fieldname in reversed(fields):
		drop_custom_field(doctype, fieldname)
