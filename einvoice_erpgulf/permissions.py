import frappe

try:
    from frappe.utils.modules import get_modules_from_all_apps_for_user
except ImportError:  # Frappe v14/v15 keep it in frappe.config
    from frappe.config import get_modules_from_all_apps_for_user
from frappe.utils.user import is_website_user


def check_app_permission():
    """Show the E-Invoice tile on the apps screen only to desk users who can open one of its modules."""
    if frappe.session.user == "Administrator":
        return True

    if is_website_user():
        return False

    allowed_modules = {m["module_name"] for m in get_modules_from_all_apps_for_user()}
    app_modules = frappe.get_module_list("einvoice_erpgulf")

    return any(module in allowed_modules for module in app_modules)
