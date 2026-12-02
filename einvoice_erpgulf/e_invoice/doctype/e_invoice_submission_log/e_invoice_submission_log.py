# Copyright (c) 2026, erpgulf.com and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class EInvoiceSubmissionLog(Document):
	"""One record per e-invoiced Sales or Purchase Invoice: the provider's
	latest replies and the e-invoice XML and PDF. Written by core/submission_log.py."""

	def before_save(self):
		self.title = f"{self.reference_doctype} {self.reference_name}" if self.reference_name else self.title
