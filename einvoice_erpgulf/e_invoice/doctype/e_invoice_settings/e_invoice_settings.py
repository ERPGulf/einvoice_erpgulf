"""Controller for E-Invoice Settings.

One doctype holds a company's whole e-invoicing setup. A company can have
several rows (one per provider + environment); the row with Use for
Submission ticked decides whether e-invoicing is on for the company and
which provider sends its invoices.
"""

import frappe
from frappe import _
from frappe.model.document import Document


class EInvoiceSettings(Document):
	def validate(self):
		self.check_provider_registered()
		self.check_duplicate()
		self.check_auth_fields()
		self.enforce_single_enabled_environment()
		self.enforce_single_submission_row()
		self.set_webhook_url()
		self.check_certificate_private()

	def enforce_single_submission_row(self):
		"""Exactly one row per company is used to send invoices. Ticking Use for
		Submission here unticks it on the company's other rows."""
		if not self.enabled:
			self.use_for_submission = 0
		if not self.use_for_submission:
			return

		others = frappe.get_all(
			"E-Invoice Settings",
			filters={"company": self.company, "use_for_submission": 1, "name": ["!=", self.name or ""]},
			pluck="name",
		)
		for name in others:
			frappe.db.set_value("E-Invoice Settings", name, "use_for_submission", 0)

		if others:
			frappe.msgprint(
				_("{0} is no longer used for submission; invoices of {1} now go through {2}.").format(
					", ".join(others), self.company, self.name or self.provider
				),
				alert=True,
			)

	def check_certificate_private(self):
		"""A certificate attached as a public file can be downloaded by anyone."""
		if not self.certificate:
			return
		is_private = frappe.db.get_value("File", {"file_url": self.certificate}, "is_private")
		if not is_private:
			frappe.throw(
				_("The certificate must be attached as a private file. Remove it and attach it again with 'Is Private' ticked.")
			)
	def check_auth_fields(self):
		if self.auth_type == "api_key" and not self.get_password("api_key", raise_exception=False):
			frappe.throw(_("Please enter the API Key for Auth Type api_key."))
		if self.auth_type == "oauth2" and not (self.client_id and self.get_password("client_secret", raise_exception=False)):
			frappe.throw(_("Please enter Client ID and Client Secret for Auth Type oauth2."))

	def check_provider_registered(self):
		"""A row can only be saved for a provider that has an adapter in
		hooks.py; otherwise every submit would fail later with a traceback."""
		if not self.provider:
			return
		from einvoice_erpgulf.core.registry import assert_provider_registered

		assert_provider_registered(self.provider, company=self.company)

	def check_duplicate(self):
		"""One row per company + provider + environment."""
		if not self.provider:
			return

		existing = frappe.db.exists(
			"E-Invoice Settings",
			{
				"company": self.company,
				"provider": self.provider,
				"custom_environment": self.custom_environment,
				"name": ["!=", self.name or ""],
			},
		)
		if existing:
			frappe.throw(
				_(
					"An E-Invoice Settings row already exists for {0} + {1} + {2} ({3})."
				).format(self.company, self.provider, self.custom_environment, existing)
			)

	def enforce_single_enabled_environment(self):
		"""Only one environment per company + provider can be enabled, so
		get_active_provider_settings always finds exactly one row."""
		if not self.enabled:
			return

		others = frappe.get_all(
			"E-Invoice Settings",
			filters={
				"company": self.company,
				"provider": self.provider,
				"enabled": 1,
				"name": ["!=", self.name or ""],
			},
			pluck="name",
		)
		for name in others:
			frappe.db.set_value("E-Invoice Settings", name, "enabled", 0)

		if others:
			frappe.msgprint(
				_("Disabled {0} so only {1} is active for {2}.").format(
					", ".join(others), self.custom_environment, self.provider
				),
				alert=True,
			)

	def set_webhook_url(self):
		"""Fills Webhook URL with whichever provider this row actually is'
		own listener endpoint - asks that adapter for it (get_webhook_
		listener_url(), providers/base.py) rather than hardcoding Flick's
		URL here unconditionally, which is what this used to do even for a
		Marmin row. An ASP with no webhook API at all (Marmin today, base
		class default) just leaves this field blank instead of showing a
		URL for a listener that doesn't exist for it."""
		from einvoice_erpgulf.core.registry import get_adapter

		try:
			url = get_adapter(self).get_webhook_listener_url()
		except Exception:
			url = None
		self.webhook_url = url or ""
