import frappe

DOCTYPE = "E-Invoice Settings"
OLD = "custom_environment"


def execute():
	"""Environment was a Custom Field (custom_environment) on E-Invoice Settings.
	It is now the DocType's own field, environment: copy the values across, then
	delete the Custom Field and its column."""
	if frappe.db.has_column(DOCTYPE, OLD):
		frappe.db.sql(
			f"update `tab{DOCTYPE}` set environment = `{OLD}` "
			f"where ifnull(environment, '') = '' and ifnull(`{OLD}`, '') != ''"
		)

	name = frappe.db.get_value("Custom Field", {"dt": DOCTYPE, "fieldname": OLD})
	if name:
		frappe.delete_doc("Custom Field", name, force=True, ignore_permissions=True)

	if frappe.db.has_column(DOCTYPE, OLD):
		frappe.db.sql_ddl(f"alter table `tab{DOCTYPE}` drop column `{OLD}`")

	frappe.clear_cache(doctype=DOCTYPE)
