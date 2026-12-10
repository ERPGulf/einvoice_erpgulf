import frappe


def _count_field():
    """v16 wants the dict form for SQL functions; v15 only takes the string form."""
    if int(frappe.__version__.split(".")[0]) >= 16:
        return {"COUNT": "*", "as": "count"}
    return "count(name) as count"


@frappe.whitelist()
def get_not_submitted_sales_invoices(filters: str | dict | None = None):
    """Count submitted Sales Invoices not yet sent for e-invoicing.

    custom_einvoice_status defaults to "Not Submitted" on every invoice, so a plain
    count would include every company on the site. Count only companies that have
    e-invoicing enabled, which is the same check submission uses.
    """
    companies = frappe.get_all("Company", filters={"custom_einvoice_enabled": 1}, pluck="name")
    route_filters = {
        "docstatus": 1,
        "custom_einvoice_status": "Not Submitted",
        "company": ["in", companies],
    }

    value = 0
    if companies:
        value = frappe.get_list(
            "Sales Invoice",
            filters=route_filters,
            fields=[_count_field()],
        )[0].count

    return {
        "value": value,
        "fieldtype": "Int",
        "route": ["List", "Sales Invoice"],
        "route_options": route_filters,
    }