# TimeBackProxy — Agent and developer guide

*Turn back time. Browse the past.*

This document describes the current `timebackproxy.py` implementation and establishes guidelines for agents modifying it. Read the source before editing; this guide is not a substitute for the implementation. `README.md` is the user-facing documentation.

## Versioning

Current version: `1.1.20`. The current source uses literal version strings in the startup banner, `--version`, HTTP Server and upstream User-Agent headers. Keep these synchronized when releasing. Do not increment the version for diagnostic-only changes. Use semantic versioning for future releases and synchronize the README and this guide when releasing. Do not change HTTP protocol version when bumping the application version.

## 1. Purpose and constraints

TimeBackProxy is an archive-only HTTP proxy for vintage computers and browsers. Clients request original website URLs; the proxy retrieves archived content over HTTPS and returns ordinary HTTP/1.0 responses. The client does not need modern TLS, archive-specific URLs or JavaScript.

Preserve Python 3.8+ compatibility, standard-library-only dependencies for ordinary proxy use (Pillow is optional for image conversion and glyph tests), a standalone script, and command-line configuration. Do not introduce a live-web fallback, mandatory configuration file, database or browser engine. Prefer simple, small changes compatible with low-memory retro clients.

## 2. Architecture

```text
Retro browser -> HTTP/1.0 -> TimeBackProxy -> HTTPS -> Wayback / OoCities
                  ^             |
                  |             v
                  +--- rewritten response
```

With VICE, an optional wifitcpser modem bridge sits between the browser and TimeBackProxy. It handles modem commands, IP232 signals and serial timing; TimeBackProxy handles HTTP only. Do not implement modem timing in the proxy.

`main()` parses options and starts `ThreadingHTTPServer`, attaching `options` and one shared `SnapshotCache` to the server. `Proxy` subclasses `BaseHTTPRequestHandler`. Defaults: host `127.0.0.1`, port `8888`, date `1999`, source `auto`, timeout 30 seconds. `--info`, `--textmode` and `--petscii` are opt-in. `--petscii` requires `--textmode`; otherwise argparse rejects the command.

## 3. Function map

| Symbol | Responsibility |
|---|---|
| `domain` | Exact domain or dot-delimited subdomain match |
| `HTMLBoundary`, `strip_oocities_footer` | Remove trailing OoCities content after the first actual closing HTML tag |
| `original` | Strip recognized Wayback replay wrapper and downgrade HTTPS to HTTP |
| `archive_url` | Select archive backend and construct upstream URL |
| `allowed` | Restrict upstream fetch destinations |
| `NoRedirect`, `fetch` | Explicit upstream redirect processing |
| `nearest_snapshot` | Wayback availability API lookup after missing replay |
| `SnapshotCache` | Shared date selection, per-host captures and last page |
| `parse_date` | Validate compact date/time input |
| `rewrite` | Byte-level replay URL and HTTPS rewriting |
| `terminal_text` | Normalize visible text using ASCII or PETSCII-compatible glyph mappings |
| `terminal_attribute` | Preserve attribute semantics and percent-encode non-ASCII URL characters |
| `TextHTML`, `textmode_html` | Decode and simplify HTML |
| `snapshot_date`, `prepend_snapshot_info` | Display actual capture time |
| `Proxy.redirect_to` | Emit client-facing empty HTTP 302 |
| `Proxy.serve_archive` | Coordinate request, fetch, transformation and response |

## 4. Request lifecycle

1. `do_GET` and `do_HEAD` call `serve_archive`. CONNECT is rejected with 501; other methods are not implemented.
2. Accept absolute URLs or origin-form paths with a Host header. Origin-form is reconstructed with `http://`. Require HTTP/HTTPS, a hostname and no credentials. Default empty path to `/`, preserve query, remove fragment.
3. Intercept hostname `snapshot` before any upstream request.
4. Obtain effective date and generation using `SnapshotCache.begin`.
5. Construct upstream URL using `archive_url`; log it and call `fetch`.
6. On a non-redirect Wayback 404, attempt one availability lookup and retry a distinct valid capture if found.
7. Remember the capture from an exposed replay redirect or a successful 200 replay response.
8. For an exposed redirect, normalize its destination and return 302 immediately.
9. Otherwise read the body (GET only), enforce size and encoding limits, rewrite eligible content, optionally simplify HTML and insert capture information.
10. Record successful HTML/XHTML GET as the last page, then emit the response and close the HTTP connection.

The body is buffered, not streamed. The upstream resource limit is 16 MiB, checked before transformations. HEAD does not read or transform a body and omits Content-Length on ordinary responses. The server sends upstream status and Content-Type, not arbitrary upstream headers. Ordinary GET length is calculated from final bytes. Unexpected non-identity Content-Encoding is rejected. Upstream requests ask for identity encoding.

## 5. Archive routing and safety

Wayback replay format:

```text
https://web.archive.org/web/<date>id_/<original-url>
```

The `id_` modifier requests raw replay. `REPLAY` recognizes absolute HTTP(S) Wayback URLs with a numeric timestamp and optional alphabetic replay modifier ending in `_`, followed by an absolute original HTTP(S) URL.

- `auto`: GeoCities hosts map to `https://www.oocities.org` with path/query preserved; other ordinary sites use Wayback.
- `wayback`: GeoCities uses Wayback; explicit OoCities hosts still map to OoCities.
- `oocities`: only GeoCities/OoCities hosts are accepted.
- OoCities aliases (`oocities.org`, `oocities.com` and subdomains) map to `www.oocities.org`.

`allowed()` permits HTTPS only, no credentials, default port or 443, and exact `web.archive.org` or OoCities domains/subdomains. `fetch()` checks this on every internal hop. Both urllib openers disable environment proxies and automatic redirects. The OoCities opener pins TLS to 1.2 with certificate verification enabled; the default opener handles Wayback. Select the opener on every redirect hop. No automatic fallback to Wayback occurs on OoCities connection failure. Never fetch an arbitrary original website directly, including when an archive redirects outside its domain. Exposing a Location to the client is different from fetching that destination on the proxy.

## 6. Redirect logic

`fetch()` handles 301, 302, 303, 307 and 308 with Location. Resolve relative Location against the current upstream URL with `urljoin`. Keep a visited URL set and a maximum of ten upstream attempts per fetch.

- Two replay URLs with different normalized original URLs: return the response and target to the client-facing layer.
- Same original URL, different archive timestamp: follow internally.
- A direct original HTTPS redirect equivalent to the current replay's original URL: rebuild the replay URL with the existing prefix and follow internally.
- Known OoCities alias redirects: normalize to canonical HTTPS host.
- Other allowed archive targets: follow internally; disallowed targets: return as client redirects, never fetch them directly.

`original()` removes recognized replay wrappers and changes the leading HTTPS scheme to HTTP. `Proxy.redirect_to()` always emits 302 regardless of upstream redirect code, with this deliberate header order:

```http
HTTP/1.0 302 Found
Location: http://www.example.org/
Server: TimeBackProxy/1.1.20
Date: <current HTTP date>
Content-Length: 0

```

Actual wire line endings are CRLF. No body is sent. Location comes first for retro compatibility experiments. Do not assume changing this order fixes client bugs. A previous LMB issue also occurred with ordinary non-proxy 301 responses containing HTML; modem transmission logs alone do not prove client reception. Keep HTTP and serial debugging separate.

## 7. Missing capture fallback

On replay 404 only, `nearest_snapshot()` requests `/wayback/available?url=...&timestamp=...` on Wayback. It reads at most 65536 bytes of JSON and examines `archived_snapshots.closest`.

Accept only `available == True`, status 200, a 14-digit timestamp, a recognized replay URL and an original URL matching the requested URL after normalization. Rebuild the replay with `id_`. Skip identical retry URLs. There is only one fallback attempt in `serve_archive`, not recursive fallback. Failed lookups return None and are logged when appropriate.

## 8. Snapshot state and control URL

`SnapshotCache` uses a lock to protect process-local shared state:

- `dates`: exact hostname -> actual 14-digit capture timestamp.
- `selected`: runtime date override, initially None.
- `last_url`: most recent successful HTML/XHTML GET recorded by the current generation.
- `generation`: incremented on every date selection.

Effective date precedence in `begin()` is per-host capture, then selected override, then CLI date. `get()` is a simpler helper that does not apply the selected override; use `begin()` for request processing. `remember()` extracts timestamp and hostname from replay URLs. `loaded()` and `remember()` reject stale-generation updates when supplied with the request generation.

`http://snapshot/1995` or `http://snapshot/19961017235908` selects a new date. Supported lengths are 4, 6, 8, 10, 12 and 14 digits (YYYY through YYYYMMDDHHMMSS). `parse_date()` requires ASCII digits and uses `datetime.strptime` for calendar validation. No query or explicit port is accepted. Invalid selection returns 400. Path edge slashes are stripped.

`select()` clears all remembered dates, sets the override, increments generation and returns last_url. If present, redirect there; otherwise return a small ASCII confirmation page. The control route currently also changes state on HEAD. It is not sent to Wayback. State is shared across clients, not per session; it is lost on restart. OoCities does not use dates. Last URL is recorded before the response is written, so it is not proof of client receipt. In-flight requests can still finish using an older date, but cannot overwrite new-generation state.

## 9. Content rewriting and parser

### Default mode

`rewrite()` works on bytes to avoid decoding legacy pages. It strips recognized replay prefixes (including relative `/web/.../` wrappers) before original HTTP(S) URLs and globally changes `https://` to `http://`. It runs for HTML, XHTML and CSS only. Other content is returned unchanged, subject to encoding and size checks. This is a broad regex rewrite, not a URL-aware DOM transformation; it can also change text or scripts containing HTTPS strings.

### Text mode pipeline

For OoCities HTML/XHTML GET in text mode, `strip_oocities_footer()` uses `HTMLBoundary` parser events to locate the first actual closing HTML tag. Latin-1 decoding preserves byte offsets; trailing bytes are removed before URL rewriting.

```text
upstream bytes -> optional OoCities footer removal -> rewrite -> charset decoding -> TextHTML callbacks
               -> ASCII HTML -> optional snapshot info -> CRLF normalization -> final length
```

`textmode_html()` obtains charset from Content-Type, otherwise searches the first 8192 bytes for a meta charset. Default decoding is UTF-8 with BOM support. On decoding/codec failure it uses replacement decoding for explicitly declared UTF-8 or Windows-1252 fallback otherwise. `HTMLParser(convert_charrefs=True)` decodes character references. The parser collects output fragments in `parts` and tracks suppressed elements in `skip`, preformatted nesting in `pre_depth`, frameset nesting in `frameset_depth`, and table row state in `rows`.

`handle_starttag`:

- Suppress script, style, iframe fallback, object, svg, noscript and noframes contents using the skip stack.
- Replace images with bracketed ALT text (strip repeated surrounding brackets), or decoded URL basename without extension. Prefix numeric-only labels with `img` (preserve leading zeros); fall back to `[IMAGE]`. Convert and escape the label only.
- Flatten framesets into a single `+-- frameset --+` heading and frame name/source lines; validate source URLs like iframe URLs.
- Replace hr with `<p>--------</p>`. Flatten tables into div rows, separating cells with ` | `; track nested tables and omitted row/cell ends.
- Replace an iframe with `[IFRAME]`, linked to its src if nonempty, free of control characters below 32, parseable and using a relative URL or HTTP(S). Percent-encode non-ASCII URL characters and escape the link. Do not fetch iframe content automatically.
- Retain only tags in `TEXT_TAGS`: document structure, headings, paragraphs, links, lists, basic formatting and forms.
- Retain only attributes in `TEXT_ATTRS`: link href/name, form action/method, selected input/select/option/textarea attributes and table cell spans (table cells are flattened before attribute handling). Drop styling, colors, alignment, event handlers and meta tags. Skip href/action values beginning with javascript:, data: or vbscript: (case-insensitive, optional leading whitespace).
- Preserve allowed boolean attributes; escape attribute values with quotes.

`handle_endtag` pops matching suppressed tags; otherwise emits allowed closing tags except br/hr/input. `handle_startendtag` calls both handlers. `handle_data` ignores suppressed content, normalizes text and escapes HTML syntax. Comments and declarations are not emitted. Unknown ordinary tags are removed but their text is retained.

`terminal_text()` maps smart quotes, dashes, ellipsis, NBSP and common copyright/trademark symbols; applies NFKD normalization; removes combining marks; preserves ASCII 32–126; maps other whitespace to spaces and unsupported characters to `?`. Escape after normalization so decoded entities cannot accidentally become markup. Output is simplified HTML, not plain text. Text mode sets `Content-Type: text/html; charset=us-ascii`; `preserve_lines=True` retains CR/LF inside pre and textarea; other whitespace becomes spaces. After optional snapshot info, normalize retained line endings to CRLF without doubling existing pairs.

### ASCII and PETSCII-compatible text modes

`--textmode` selects ASCII by default. `--textmode --petscii` selects PETSCII-compatible display substitutions. Neither mode performs full PETSCII encoding: HTTP framing, HTML syntax and output encoding remain ASCII. The client must display the corresponding C64 glyphs.

`main()` validates the flag, `Proxy.serve_archive()` passes it to `textmode_html(data, headers, petscii=False)`, which constructs `TextHTML(petscii)`. `handle_data()` and generated image/frame labels pass this flag to `terminal_text(value, petscii=False, preserve_lines=False)`.

| Input | ASCII | PETSCII-compatible |
|---|---|---|
| `· • ● – — −` | `-` | `-` |
| `€` | `E` | `E` |
| `£` | `GBP` | byte `$5C` |
| Backslash | Backslash | `/` |
| `_` | `_` | `$64` (byte 0x64) |
| `{` / `}` | `{` / `}` | `(` / `)` |
| `^` | `^` | `$5E` (up arrow) |
| `↑` | `^` | byte `$5E` |
| `←` | `<-` | byte `$5F` |
| `→` | `->` | `->` |
| `~` | `~` | `''` |
| `×` / `÷` | `x` / `/` | `x` / `/` |

`ASCII_MAP` contains common substitutions; `PETSCII_MAP` inherits it and overrides glyph-specific entries. The precomputed translation tables are applied exactly once, before NFKD and filtering. Never apply the backslash substitution after converting the pound sign. Map underscore to byte 0x64 (ASCII d); map braces to parentheses and tilde to two apostrophes.

Use `terminal_attribute()` separately: href/action and iframe src use percent encoding for characters outside printable ASCII; other attributes are preserved and escaped, with non-ASCII characters serialized as numeric references. Do not apply display mappings to URLs or form attributes. Text mode applies only to HTML/XHTML GET responses; binary data and normal mode retain their existing handling except for optional image conversion.

Example (illustrative):

```html
<p style="color:red">Caf&eacute; &amp; tea<img src="a.gif"></p>
<script>alert(1)</script><iframe src="/menu.html"></iframe>
```

becomes:

```html
<p>Cafe &amp; tea[a]</p> <a href="/menu.html">[IFRAME]</a>
```

The parser is intentionally lightweight, not a browser or a security-grade HTML sanitizer. Malformed nesting can affect skip behavior. It does not repair arbitrary HTML, execute JavaScript, or guarantee that all preserved links/forms work. POST forms can be retained in markup but the proxy does not implement POST. URL attributes are percent-encoded using UTF-8 for non-ASCII characters; this is not a guarantee of lossless handling of legacy encodings or internationalized hostnames. Other non-ASCII attribute characters are emitted as numeric HTML references.

## Image-to-text conversion and glyph testing

`--img-to-text [WIDTH]` enables on-demand GIF, JPEG and PNG conversion. The default width is 39 characters for LMB; specify 80 for an 80-column browser (accepted range: 1–256). Normal use requires `--textmode --petscii` and Pillow. Height is proportional, with no 20-row crop; oversized images are rejected by safety limits. Only the first frame is used. Output is escaped ASCII HTML in a `pre` element with CRLF line endings; glyphs are below $7F. Actual display depends on the client font and character mapping.

```sh
python3 -m pip install Pillow
python3 timebackproxy.py --textmode --petscii --img-to-text
python3 timebackproxy.py --textmode --petscii --img-to-text 80
```

Images are not downloaded while parsing pages. Image labels have source links, followed by the original surrounding link when present. Opening the source requests conversion. Image requests advertise supported image MIME types and use a remembered parent page as Referer when missing; OoCities uses the archive-side HTTPS parent URL, with the image directory as fallback. Path case is preserved.

Photographs use a density ramp, percentile normalization, gamma 0.85 and smoothing. Graphics use bitmap/edge/density matching, automatic bright-background inversion and contrast stretching. Classification is heuristic. The C64 glyph palette is designed for LMB; other browsers may render differently.

Keep `--glyph-test [IMAGE]` available for future tests. Every request returns the local converted sample, without contacting archives. Without a filename it uses built-in geometric shapes. The width is selected by `--img-to-text`; the normal textmode/petscii flags are not required in test mode.

```sh
python3 timebackproxy.py --glyph-test
python3 timebackproxy.py --glyph-test scan02.jpg
python3 timebackproxy.py --glyph-test now9.gif --img-to-text 80
```

Reference images: `scan02.jpg` (photograph) and `now9.gif` (Netscape logo). Remove `--glyph-test` for ordinary browsing. Test changes alone do not increment the production version.

## 10. Snapshot information

`--info` displays a banner only for successful Wayback HTML GET responses with a valid capture timestamp (XHTML only if text mode converts it to HTML). `snapshot_date()` extracts the actual 14-digit replay timestamp from `response.geturl()` and formats it in UTC as YYYY-MM-DD HH:MM; otherwise returns `Unknown`. Never substitute the requested date for an unknown actual capture.

`prepend_snapshot_info()` returns the original bytes unchanged if `snapshot_date()` returns `Unknown` (including OoCities). Otherwise it inserts `TimeBackProxy snapshot: <date><br>` after the opening body tag, or after closing head, opening html, doctype, or at the beginning (after UTF-8 BOM if present). It runs after text-mode conversion. The final length must include this insertion.

## 11. Error handling and logging

Invalid ordinary URLs, archive routing failures, redirect loops, network errors, unsupported compression and oversized bodies are handled as 502 through the existing exception path. Invalid snapshot selection is 400. Client disconnects (BrokenPipeError, ConnectionResetError) are tolerated. Logs cover incoming client requests before upstream operations, OoCities TLS policy, archive requests, redirects, remembered dates, fallback attempts and selection changes. The timeout is passed to urllib operations, not a guaranteed total request deadline.

## 12. Instructions for future agents

1. Read the current source and identify the smallest relevant function before editing. Preserve existing CLI names and defaults unless the user requests changes.
2. Keep archive destination checks, redirect limits, fallback bounds and generation checks intact. Never introduce unrestricted upstream fetching.
3. Preserve original URLs, relative navigation and queries where possible. Do not expose archive replay URLs to retro clients unnecessarily.
4. Keep default byte rewriting separate from optional HTML parsing. Preserve printable ASCII output in text mode, escape text/attributes and calculate Content-Length after all transformations.
5. Do not change HTTP response framing, modem signals or timing as an unrelated side effect. Keep HEAD body-free.
6. Use standard-library tests with mocked upstream responses and local HTTP requests; avoid depending on live archive availability for deterministic tests.
7. Update README.md for user-visible changes and this guide for architecture changes. Report changed functions, tests actually run and remaining limitations. Never claim a live test that was not performed.

## 13. Regression checklist

- Image conversion: test 39 and 80 columns, proportional height, ASCII glyph range, both reference images, optional Pillow compatibility, image Referer and Accept headers, and local glyph-test GET/HEAD responses. Verify invalid widths are rejected.

When modifying the relevant subsystem, test:

- Absolute/origin-form GET and HEAD; missing Host, invalid scheme, CONNECT rejection.
- Wayback and OoCities source modes, alias mapping, path/query preservation.
- Internal timestamp/scheme redirects, external original redirects, relative Location, loops and disallowed upstream destinations.
- 404 fallback success, missing/malformed availability response and no repeated retry.
- Per-host date reuse, snapshot selection with/without last page, invalid calendar values, stale-generation updates.
- Legacy encoded HTML, CSS rewriting, untouched binary data, compression rejection and size limit.
- Text mode: entities, accented characters, escaping, suppressed elements, image ALT/filename/numeric labels, iframe and frameset links, flattened tables, horizontal rules, forms, pre/textarea CRLF, ASCII range, final length. Test OoCities footer removal with closing tags inside scripts/comments and verify TLS opener selection on redirects.
- ASCII/PETSCII: verify every mapping above, raw pound byte 0x5C, underscore to byte 0x64, braces to parentheses, literal backslash to slash, tilde to two apostrophes, one-pass translation, URL/attribute preservation, numeric references, and CLI rejection of --petscii alone. Verify no display conversion without --textmode. Test actual C64 glyph rendering separately.
- Actual capture info, no banner for unknown/invalid captures or OoCities, empty redirect body, Location-first ordering, HEAD and disconnected clients.

Suggested syntax check:

```sh
python3 -m py_compile timebackproxy.py
```

`test_proxy.py` in the supplied project tests wifitcpser proxy integration, not the TimeBackProxy parser or snapshot state. Add focused TimeBackProxy tests when changing those areas. Live archive and VICE/LMB checks are separate integration tests.
