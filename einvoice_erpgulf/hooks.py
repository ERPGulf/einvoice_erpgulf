app_name = "einvoice_erpgulf"
app_title = "E-Invoicing for ERPNext - Multi-Country"
app_publisher = "ERPGulf.com"
app_description = "E-Invoice app for ERPNext that can be adopted for any country from ERPGulf.com"
app_email = "support@erpgulf.com"
app_license = "mit"
required_apps = ["erpnext"]


app_include_js = "/assets/einvoice_erpgulf/js/erpgulf_credits.js"

# Tile on the /desk apps screen (Desktop Settings in "Apps" mode). Sites using the
# Desktop Icon grid get their icon from desktop_icon/ instead.
add_to_apps_screen = [
    {
        "name": app_name,
        "logo": "/assets/einvoice_erpgulf/images/ERPGulf.png",
        "title": "E-Invoice",
        "route": "/desk/e-invoice",
        "has_permission": "einvoice_erpgulf.permissions.check_app_permission",
    }
]

# =====================================================================
# COUNTRIES
# =====================================================================
# One entry per country the app supports. The key is the country name
# exactly as it appears on Company > Country. The value is the profile
# class for that country: countries/<cc>/profile.py, which holds the
# national rules (Peppol identifier scheme, tax-ID rule, tax categories,
# region codes, currency decimals, customization IDs, labels for the UI).
#
# When a Company has this country, the app loads this profile and every
# provider adapter for that Company receives it as self.profile.
#
# To add a country:
#   1. write countries/<cc>/profile.py (subclass PintProfile or EN16931Profile)
#   2. add countries/<cc>/fixtures/custom_field.json for its own fields
#   3. add one line here
#   4. add an empty "<CC>": {} block under einvoice_providers below
#   5. bench --site <site> migrate   (installs the country fields for
#      every country that has a Company, and refreshes the dropdowns)
einvoice_countries = {
    "United Arab Emirates": "einvoice_erpgulf.countries.ae.profile.AeProfile",
    "Oman": "einvoice_erpgulf.countries.om.profile.OmProfile",
    "Belgium": "einvoice_erpgulf.countries.be.profile.BeProfile",
}


# =====================================================================
# PROVIDERS  (ASPs / Peppol access points / accredited platforms)
# =====================================================================
# Grouped by ISO country code. Inside each country: the provider name
# exactly as it must appear in the dropdowns (Company > E-Invoice
# Provider and E-Invoice Provider Settings > Provider) -> the adapter
# class that talks to that provider's API.
#
# A provider is selectable only if it is listed here; Company and
# Provider Settings refuse any other name. The dropdowns are extended
# automatically with every name below on bench migrate; nothing has to
# be edited in the DocType or the Custom Field.
#
# A provider accredited in more than one country gets its own folder in
# each (countries/ae/providers/flick/, countries/om/providers/flick/).
# A country folder never imports from another country.
#
# To add a provider:
#   1. write countries/<cc>/providers/<name>/adapter.py
#      (class subclassing einvoice_erpgulf.core.base.BaseAdapter)
#   2. add one line under its country here
#   3. bench --site <site> clear-cache && bench --site <site> migrate,
#      then restart the workers (hooks are cached in Redis)
einvoice_providers = {
    "AE": {
        "Flick Network L.L.C": "einvoice_erpgulf.countries.ae.providers.flick.adapter.FlickAdapter",
        "Marmin AI Software Design LLC": "einvoice_erpgulf.countries.ae.providers.marmin.adapter.MarminAdapter",
        "Suntech Business Solutions DMCC": "einvoice_erpgulf.countries.ae.providers.suntech.adapter.SuntechAdapter",
        # "Fynamics Techno Solutions FZCO": "einvoice_erpgulf.countries.ae.providers.fynamics.adapter.FynamicsAdapter",
        "A-Cube": "einvoice_erpgulf.countries.ae.providers.acube.adapter.ACubeAdapter",
        "KGRN Chartered Accountants": "einvoice_erpgulf.countries.ae.providers.kgrn.adapter.KgrnAdapter",
        "Wafeq FZ-LLC": "einvoice_erpgulf.countries.ae.providers.wafeq.adapter.WafeqAdapter",
    },
    "OM": {
        # Oman-accredited providers, each in its own Oman folder:
        "Flick Network L.L.C": "einvoice_erpgulf.countries.om.providers.flick.adapter.FlickAdapter",
    },
    "BE": {
        # Peppol access points for Belgium:
        # "Access Point Name": "einvoice_erpgulf.countries.be.providers.<name>.adapter.<Name>Adapter",
        "A-Cube": "einvoice_erpgulf.countries.be.providers.acube.adapter.ACubeAdapter",
    
    },
}


# =====================================================================
# Install / migrate
# =====================================================================
# core/setup.py installs the country fields for every country that has a
# Company and appends every registered provider name to the dropdowns.
after_install = "einvoice_erpgulf.core.setup.after_install"
after_migrate = "einvoice_erpgulf.core.setup.after_migrate"


# =====================================================================
# Client scripts
# =====================================================================
doctype_js = {
    "Sales Invoice": [
        "public/js/einvoice_common.js",
        "public/js/sales_invoice.js",
        "public/js/tooltip.js",
        "public/js/badge_sales.js",
        
    ],
    "Purchase Invoice": [
        "public/js/einvoice_common.js",
        "public/js/purchase.js",
        "public/js/tooltip_pos.js",
        "public/js/badges_purchase.js",
    ],
    "E-Invoice Provider Settings": "public/js/e_invoice_provider_settings.js",
    "Supplier": "public/js/marmin_party.js",
}
doctype_list_js = {
    "Sales Invoice": "public/js/bulk_submit.js",
    "Purchase Invoice": "public/js/bulk_submit_pur.js",
}


# =====================================================================
# Document events
# =====================================================================
doc_events = {
    "Company": {
        "validate": "einvoice_erpgulf.core.validation.validate_company_provider",
    },
    "Sales Invoice": {
        "on_submit": "einvoice_erpgulf.core.submit_sales.generate_and_send_einvoice",
        "before_submit": [
            "einvoice_erpgulf.core.validation.validate_accredited_service_provider",
            "einvoice_erpgulf.countries.ae.providers.wafeq.checks.check_before_submit",
        ],
        "before_cancel": "einvoice_erpgulf.core.validation.block_cancel_if_reported",
        "on_trash": "einvoice_erpgulf.core.incoming.reset_self_billed_on_delete",
    },
    "Purchase Invoice": {
        "on_submit": "einvoice_erpgulf.core.send_purchase.generate_and_send_einvoice",
        "before_submit": [
            "einvoice_erpgulf.core.validation.validate_accredited_service_provider",
            "einvoice_erpgulf.countries.ae.providers.wafeq.checks.check_before_submit",
        ],
        "before_cancel": "einvoice_erpgulf.core.validation.block_cancel_if_reported",
        "on_trash": "einvoice_erpgulf.core.incoming.reset_incoming_on_delete",
    },
}


# =====================================================================
# Fixtures: the shared (country-neutral) custom fields.
# Country-specific fields live in countries/<cc>/fixtures and are
# installed by core/setup.py, not by this list.
# =====================================================================
fixtures = [
    {"dt": "Custom Field", "filters": [["module", "=", "E-Invoice"]]},
]


# =====================================================================
# Incoming invoices: Wafeq documents get their discounts and credit notes
# handled; every other provider's go on to the original function.
# =====================================================================
override_whitelisted_methods = {
    "einvoice_erpgulf.core.incoming.create_purchase_invoice_from_fta": "einvoice_erpgulf.countries.ae.providers.wafeq.incoming.create_draft",
}


# =====================================================================
# Scheduler
# =====================================================================
scheduler_events = {
    "cron": {
        "* * * * *": [
            "einvoice_erpgulf.core.webhook.update_webhook_logs",
        ],
        "*/5 * * * *": [
            "einvoice_erpgulf.core.status_sync.sync_pending_invoices",
        ],
        "17 * * * *": [
            "einvoice_erpgulf.countries.ae.providers.kgrn.adapter.pull_incoming_scheduled",
        ],
        "41 * * * *": [
            "einvoice_erpgulf.countries.ae.providers.wafeq.reconcile.reconcile_all",
        ],
    }
}

import einvoice_erpgulf.core.return_validation  # noqa: E402,F401