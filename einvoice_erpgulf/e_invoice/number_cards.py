import frappe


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
            fields=[{"COUNT": "*", "as": "count"}],
        )[0].count

    return {
        "value": value,
        "fieldtype": "Int",
        "route": ["List", "Sales Invoice"],
        "route_options": route_filters,
    }
