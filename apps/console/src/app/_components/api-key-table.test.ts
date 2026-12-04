import assert from "node:assert/strict";
import test from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { KeyTable, SHOWN_ONCE } from "./api-key-table";
import { formatDay } from "./when";

const KEYS = [
  {
    id: "k1",
    name: "",
    key_prefix: "hx_ab12",
    created_at: "2026-12-03T10:15:00Z",
    last_used_at: null,
    revoked_at: null,
  },
  {
    id: "k2",
    name: "build server",
    key_prefix: "hx_cd34",
    created_at: "2026-11-20T08:00:00Z",
    last_used_at: "2026-12-01T09:00:00Z",
    revoked_at: "2026-12-02T09:00:00Z",
  },
];

test("key dates are drawn in the console's one style, the same text on the server and the first browser paint", () => {
  // the server snapshot (UTC) is what both sides draw first, so there is no text mismatch (React #418)
  const html = renderToStaticMarkup(createElement(KeyTable, { keys: KEYS }));
  assert.match(html, /<time dateTime="2026-12-03T10:15:00Z"[^>]*>Dec 3, 2026<\/time>/);
  assert.match(html, />Dec 1, 2026<\/time>/);
  assert.doesNotMatch(html, /\d+\/\d+\/\d{4}/, "never a locale-dependent 12/3/2026");
  assert.match(html, /<span class="cell-faint">Never<\/span>/);
});

test("a nameless key says so, and the columns say what they hold in plain words", () => {
  const html = renderToStaticMarkup(createElement(KeyTable, { keys: KEYS }));
  assert.match(html, /<td><span class="cell-faint">Unnamed<\/span><\/td>/);
  assert.match(html, /<th>Starts with<\/th>/);
  assert.doesNotMatch(html, /Prefix/);
  assert.match(html, /<span class="status status--fail">Revoked<\/span>/);
  assert.equal((html.match(/>Revoke<\/button>/g) ?? []).length, 1);
});

test("an empty list and the shown-once rule are one plain line each", () => {
  assert.match(renderToStaticMarkup(createElement(KeyTable, { keys: [] })), /No keys yet\./);
  assert.equal(SHOWN_ONCE, "You see a key once, when you create it. A lost key can't be shown again: create a new one.");
});

test("formatDay: a calendar day, fixed to one style whatever the machine's locale", () => {
  assert.equal(formatDay("2026-12-03T23:30:00Z", "UTC"), "Dec 3, 2026");
  assert.equal(formatDay("2026-12-03T23:30:00Z", "Asia/Tokyo"), "Dec 4, 2026");
  assert.equal(formatDay(null), "—");
  assert.equal(formatDay("not a date"), "—");
});
