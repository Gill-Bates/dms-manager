//
// tests/js/spec-titles.test.mjs
// Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
//

// DMS-MEAS-003: a browser spec title names an emulated run for what it configures; "iPhone", "iOS" and "Safari" belong to simulator or device records.
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("../layout/browser", import.meta.url));
const TITLE = /\b(?:isolatedTest|test)(?:\.describe)?(?:\.only)?\(\s*(["'`])((?:\\.|(?!\1).)*)\1/g;
const DEVICE_WORDS = /\b(?:iphone|ios|safari)\b/i;
// A title may state that a run is not iOS Safari; it may not claim one.
const NEGATED = /\bnot (?:real )?iOS Safari\b/gi;

function specFiles(directory) {
	return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
		const path = join(directory, entry.name);
		if (entry.isDirectory()) return entry.name === "node_modules" ? [] : specFiles(path);
		return entry.name.endsWith(".spec.mjs") ? [path] : [];
	});
}

test("no browser spec title claims an iPhone, iOS or Safari environment", () => {
	const files = specFiles(ROOT);
	assert.ok(files.length > 10);
	const claims = [];
	for (const file of files) {
		for (const [, , title] of readFileSync(file, "utf8").matchAll(TITLE)) {
			if (DEVICE_WORDS.test(title.replace(NEGATED, ""))) claims.push(`${file.slice(ROOT.length + 1)}: ${title}`);
		}
	}
	assert.deepEqual(claims, []);
});
