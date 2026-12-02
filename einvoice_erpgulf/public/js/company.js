// E-invoicing for a company is configured in E-Invoice Settings, not on Company.
frappe.ui.form.on("Company", {
	refresh(frm) {
		if (frm.is_new()) return;

		frm.add_custom_button(__("E-Invoice Settings"), () => {
			frappe.set_route("List", "E-Invoice Settings", { company: frm.doc.name });
		});
	},
});
