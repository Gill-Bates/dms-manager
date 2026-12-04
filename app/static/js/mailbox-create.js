//
// app/static/js/mailbox-create.js
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// Searchable domain combobox over the native select; password generator and reveal toggle for creation forms.
"use strict";
(function initializeMailboxCreate(root) {
	const doc = root.document;
	// Without look-alike characters, because the password may have to be typed by hand.
	const ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789-_.!#%+=";
	const LENGTH = 16;
	const CHARACTER_CLASSES = [/[A-Z]/, /[a-z]/, /[0-9]/, /[^A-Za-z0-9]/];
	const REQUIRED_CLASSES = 3;

	function randomPassword() {
		// Values above the last full multiple of the alphabet are rejected to avoid modulo bias.
		const limit = 256 - (256 % ALPHABET.length);
		const byte = new Uint8Array(1);
		let password = "";
		while (password.length < LENGTH) {
			root.crypto.getRandomValues(byte);
			if (byte[0] < limit) {
				password += ALPHABET[byte[0] % ALPHABET.length];
			}
		}
		return password;
	}

	// Require a digit, a special character, and the server's minimum three character classes.
	function generatePassword() {
		let password = randomPassword();
		while (
			!/[0-9]/.test(password)
			|| !/[^A-Za-z0-9]/.test(password)
			|| CHARACTER_CLASSES.filter((pattern) => pattern.test(password)).length < REQUIRED_CLASSES
		) {
			password = randomPassword();
		}
		return password;
	}

	function element(tag, attributes) {
		const node = doc.createElement(tag);
		for (const [name, value] of Object.entries(attributes)) {
			node.setAttribute(name, value);
		}
		return node;
	}

	function enhanceDomain(box) {
		const select = box.querySelector("select");
		const label = box.querySelector("label");
		const id = select.id;
		const domains = Array.from(select.options).filter((option) => option.value).map((option) => option.value);
		const trigger = element("button", {
			type: "button", class: "ui-button mailbox-domain-trigger", id: `${id}-trigger`,
			"aria-haspopup": "listbox", "aria-expanded": "false",
		});
		const text = element("span", { id: `${id}-value` });
		const arrow = element("span", { class: "material-icons", "aria-hidden": "true" });
		arrow.textContent = "arrow_drop_down";
		trigger.append(text, arrow);
		const popup = element("div", { class: "mailbox-domain-popup" });
		const search = element("input", {
			type: "text", class: "ui-input", role: "combobox", "aria-label": "Search domains", "aria-expanded": "true",
			"aria-controls": `${id}-list`, "aria-autocomplete": "list", autocomplete: "off", autocapitalize: "none",
			spellcheck: "false", enterkeyhint: "done",
		});
		const list = element("ul", { class: "mailbox-domain-list", id: `${id}-list`, role: "listbox", "aria-label": "Domains" });
		const empty = element("p", { class: "text-muted", role: "status" });
		popup.append(search, list, empty);
		popup.hidden = true;
		let matches = [];
		let active = -1;

		const showValue = () => {
			text.textContent = select.value || "Select an Option";
			trigger.setAttribute("aria-label", `Domain (required): ${select.value || "none selected"}`);
		};
		const activate = (index) => {
			active = matches.length ? Math.max(0, Math.min(index, matches.length - 1)) : -1;
			Array.from(list.children).forEach((item, position) => item.classList.toggle("is-active", position === active));
			if (active < 0) {
				search.removeAttribute("aria-activedescendant");
				return;
			}
			search.setAttribute("aria-activedescendant", list.children[active].id);
			list.children[active].scrollIntoView({ block: "nearest" });
		};
		const filter = () => {
			const needle = search.value.trim().toLowerCase();
			matches = domains.filter((domain) => domain.toLowerCase().includes(needle));
			list.replaceChildren(...matches.map((domain, index) => {
				const item = element("li", { id: `${id}-option-${index}`, role: "option", "aria-selected": String(domain === select.value) });
				item.textContent = domain;
				return item;
			}));
			empty.textContent = matches.length ? "" : "No matching domain.";
			activate(Math.max(0, matches.indexOf(select.value)));
		};
		const close = (focusTrigger) => {
			popup.hidden = true;
			trigger.setAttribute("aria-expanded", "false");
			if (focusTrigger) {
				trigger.focus();
			}
		};
		const open = () => {
			popup.hidden = false;
			trigger.setAttribute("aria-expanded", "true");
			search.value = "";
			filter();
			search.focus();
		};
		const choose = (index) => {
			if (index >= 0 && index < matches.length) {
				select.value = matches[index];
				trigger.removeAttribute("aria-invalid");
				showValue();
				close(true);
			}
		};

		trigger.addEventListener("click", () => (popup.hidden ? open() : close(true)));
		trigger.addEventListener("keydown", (event) => {
			if (event.key === "ArrowDown" || event.key === "ArrowUp") {
				event.preventDefault();
				open();
			}
		});
		search.addEventListener("input", filter);
		search.addEventListener("keydown", (event) => {
			if (event.isComposing) {
				return;
			}
			const moves = { ArrowDown: active + 1, ArrowUp: active - 1, Home: 0, End: matches.length - 1 };
			if (event.key in moves) {
				event.preventDefault();
				activate(moves[event.key]);
			} else if (event.key === "Enter") {
				event.preventDefault();
				choose(active);
			} else if (event.key === "Escape") {
				event.preventDefault();
				event.stopPropagation();
				close(true);
			}
		});
		// Keeps focus in the search field, so the popup is not closed before the click arrives.
		list.addEventListener("mousedown", (event) => event.preventDefault());
		list.addEventListener("click", (event) => {
			const item = event.target.closest("[role=option]");
			if (item) {
				choose(Array.from(list.children).indexOf(item));
			}
		});
		box.addEventListener("focusout", (event) => {
			if (!box.contains(event.relatedTarget)) {
				close(false);
			}
		});

		// A hidden required control cannot show the browser message, so the form checks the choice itself.
		select.required = false;
		select.hidden = true;
		label.htmlFor = trigger.id;
		select.form.addEventListener("submit", (event) => {
			if (!select.disabled && !select.value) {
				event.preventDefault();
				event.stopImmediatePropagation();
				trigger.setAttribute("aria-invalid", "true");
				open();
			}
		}, true);
		box.append(trigger, popup);
		showValue();
	}

	function setRevealed(form, revealed) {
		const toggle = form.querySelector("[data-password-toggle]");
		doc.getElementById(toggle.dataset.passwordToggle).type = revealed ? "text" : "password";
		toggle.setAttribute("aria-pressed", String(revealed));
	}

	function enhance() {
		for (const box of doc.querySelectorAll("[data-combobox]:not([data-enhanced])")) {
			box.dataset.enhanced = "";
			enhanceDomain(box);
		}
		for (const button of doc.querySelectorAll("[data-password-generate][hidden], [data-password-toggle][hidden]")) {
			button.hidden = false;
		}
	}

	doc.addEventListener("click", (event) => {
		const generate = event.target.closest("[data-password-generate]");
		if (generate) {
			const input = doc.getElementById(generate.dataset.passwordGenerate);
			input.value = generatePassword();
			input.dispatchEvent(new Event("input", { bubbles: true }));
			input.dispatchEvent(new Event("change", { bubbles: true }));
			input.form.querySelector("[data-password-status]").textContent = "A password was generated.";
			return;
		}
		const toggle = event.target.closest("[data-password-toggle]");
		if (toggle) {
			setRevealed(toggle.form, toggle.getAttribute("aria-pressed") !== "true");
		}
	});
	// Mask again before the request, so password managers see a password field.
	doc.addEventListener("submit", (event) => {
		if (event.target.querySelector("[data-password-toggle]")) {
			setRevealed(event.target, false);
		}
	}, true);
	doc.addEventListener("reset", (event) => {
		if (event.target.querySelector("[data-password-toggle]")) {
			setRevealed(event.target, false);
		}
	});
	doc.addEventListener("htmx:load", enhance);
	enhance();
})(window);
