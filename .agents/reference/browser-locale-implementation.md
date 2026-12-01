# Browser locale formatting

The public behavior is documented in [`docs/features/browser-locale.md`](../../docs/features/browser-locale.md). This note records the implementation boundary for maintainers.

`app/web/locale_format.py` emits UTC `<time data-ts>` elements and numeric `<span data-number>` elements. Their text is a readable fallback. `app/static/js/locale-format.js` formats them with the browser's time zone and locale through `Intl.DateTimeFormat` and `Intl.NumberFormat`; it processes the initial document and HTMX swap, settle, and load events. Invalid values keep the fallback text.

Chart axes and tooltips use the shared date and number formatters from `app/static/js/dashboard-charts.js`. The quota chart uses `Intl.NumberFormat` directly for numbers and binary byte units, while its server-rendered table remains the text alternative.

The implementation is covered by `tests/js/locale-format.test.mjs` and `tests/layout/browser/locale.spec.mjs`. Those tests cover UTC parsing, invalid-value fallback, locale-specific output, HTMX updates, and chart labels.
