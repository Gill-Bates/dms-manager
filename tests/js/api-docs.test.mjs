//
// tests/js/api-docs.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../app/static/js/api-docs.js", import.meta.url), "utf8");

function interceptor() {
	let config;
	const context = vm.createContext({
		URL,
		document: { getElementById: () => ({ dataset: { specUrl: "/api/v1/openapi.json" } }), cookie: "dms_csrf=token" },
		window: {
			location: { href: "https://manager.example/api/docs", origin: "https://manager.example" },
			SwaggerUIBundle: (value) => { config = value; },
		},
	});
	vm.runInContext(SOURCE, context);
	return config.requestInterceptor;
}

test("the API docs interceptor sends CSRF only to same-origin state-changing requests", () => {
	const requestInterceptor = interceptor();
	const sameOrigin = { url: "/api/v1/change", method: "POST", headers: {} };
	requestInterceptor(sameOrigin);
	assert.equal(sameOrigin.headers["X-CSRF-Token"], "token");
	const external = { url: "https://external.example/change", method: "POST", headers: {} };
	requestInterceptor(external);
	assert.equal(external.headers["X-CSRF-Token"], undefined);
	for (const method of ["GET", "HEAD", "OPTIONS"]) {
		const safe = { url: "/api/v1/read", method, headers: {} };
		requestInterceptor(safe);
		assert.equal(safe.headers["X-CSRF-Token"], undefined);
	}
});
