# Vendored front-end files

Served as-is from `/static/vendor/`; no build step. Pinned versions, fetched from
unpkg on 2026-12-17.

| File | Package | Version | License | Source | SHA-256 |
|---|---|---|---|---|---|
| htmx.min.js | htmx.org | 2.0.11 | 0BSD | https://unpkg.com/htmx.org@2.0.11/dist/htmx.min.js | d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717 |
| pico.min.css | @picocss/pico | 2.1.1 | MIT (notice kept in the file header) | https://unpkg.com/@picocss/pico@2.1.1/css/pico.min.css | fbc9a63fc9fc9f72d12fd7fc9806e11fa9f77ae4f9cad146b27003a1119ba3db |

The htmx SSE extension (`htmx-ext-sse`) is deliberately not vendored: its package
metadata and source repository declare no license. `../app.js` consumes the SSE
stream with the browser's native `EventSource` instead (about 30 lines).
