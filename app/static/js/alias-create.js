//
// app/static/js/alias-create.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Shows the source controls that fit the selected alias type; hidden controls are disabled, so they are neither validated nor submitted.
"use strict";
(function initializeAliasCreate(root) {
	const doc = root.document;
	function setActive(controls, active) {
		for (const control of controls) {
			control.hidden = !active;
			if (control.matches("input, select, textarea")) {
				control.disabled = !active;
			}
		}
	}
	function apply(form) {
		const source = form.querySelector("[data-alias-source]");
		const kind = form.elements.kind.value;
		const regex = kind === "regex";
		source.dataset.aliasType = kind;
		setActive(source.querySelectorAll("[data-alias-local]"), kind === "address");
		source.querySelector("[data-alias-address]").hidden = regex;
		source.querySelector("[name=domain]").disabled = regex;
		const regexBox = source.querySelector("[data-alias-regex]");
		regexBox.hidden = !regex;
		regexBox.querySelector("[name=source]").disabled = !regex;
	}
	function enhance() {
		for (const form of doc.querySelectorAll("#alias-create")) {
			apply(form);
		}
	}
	doc.addEventListener("change", (event) => {
		if (event.target.matches("#alias-create [name=kind]")) {
			apply(event.target.form);
		}
	});
	doc.addEventListener("htmx:load", enhance);
	enhance();
})(window);
