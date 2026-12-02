"""Install / migrate hooks.

1. Shared custom fields come from fixtures/custom_field.json through the
   normal Frappe fixtures mechanism (module "E-Invoice").
2. Country fields (countries/<cc>/fixtures/custom_field.json) are installed
   here, only for countries that have at least one Company - a Belgian
   site never sees an Emirate field. Create the Company, then run
   ``bench --site <site> migrate`` (or Setup > E-Invoice > Install Country Fields).
3. Provider dropdowns are extended with every registered adapter name.
"""

import os

import frappe

from einvoice_erpgulf.core.registry import _countries, get_profile_for_country, sync_provider_options


def _country_fixture_path(profile):
	module_path = os.path.dirname(frappe.get_module(profile.__class__.__module__).__file__)
	return os.path.join(module_path, "fixtures", "custom_field.json")


def countries_in_use():
	"""Country names (as on Company.country) that have a profile and a Company."""
	known = _countries()
	rows = frappe.get_all("Company", fields=["country"], distinct=True)
	return sorted({r.country for r in rows if r.country in known})


def sync_country_fields(countries=None):
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	countries = countries or countries_in_use()
	multi = len(countries) > 1
	for country in countries:
		profile = get_profile_for_country(country)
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
		name = frappe.db.get_value("Custom Field", {"dt": "Company", "fieldname": fieldname})
		if name:
			frappe.delete_doc("Custom Field", name, force=True)

	frappe.clear_cache(doctype="Company")


# The E-Invoice Status Ribbon, an HTML field drawn inside the invoice form, is
# replaced by the status strip in the form sidebar (public/js/einvoice_common.js).
STATUS_RIBBON_FIELDS = ("custom_einvoice_status_notification", "custom_uae_einvoice_status_notification")


def remove_status_ribbon_field():
	"""Delete the status ribbon Custom Field from Sales and Purchase Invoice.

	It is an HTML field, so it has no column to drop. Safe to run more than once.
	"""
	for doctype in ("Sales Invoice", "Purchase Invoice"):
		for fieldname in STATUS_RIBBON_FIELDS:
			name = frappe.db.get_value("Custom Field", {"dt": doctype, "fieldname": fieldname})
			if name:
				frappe.delete_doc("Custom Field", name, force=True, ignore_permissions=True)
		frappe.clear_cache(doctype=doctype)


def after_migrate():
	sync_country_fields()
	sync_provider_options()


def after_install():
	# A site moved over from uae_erpgulf (migrate_from_uae_erpgulf.py) still
	# carries the old Company fields when this app is installed.
	move_company_einvoice_settings()
	remove_status_ribbon_field()
	after_migrate()
