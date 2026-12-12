# TimeBackProxy

*Turn back time. Browse the past.*

Current version: **1.1.20**. Check with `python3 timebackproxy.py --version`.

A small, standalone archive-only HTTP proxy for retro computers and browsers. Browse historical websites using their original addresses, without requiring the browser to support modern HTTPS.

TimeBackProxy retrieves pages from the [Wayback Machine](https://web.archive.org/) and [OoCities](https://www.oocities.org/), rewrites archived links and optionally simplifies HTML for ASCII terminals.

## Requirements

- Python 3.8 or later.
- Internet access to the archive servers.
- A browser supporting HTTP, or a modem emulator such as wifitcpser.

No third-party packages are required for ordinary proxy use. Image conversion and glyph tests require Pillow (`python3 -m pip install Pillow`). No configuration file is required.

## Quick start

```sh
python3 timebackproxy.py --date 1996
```

Configure your browser's HTTP proxy to `127.0.0.1:8888`, then visit an original address such as `http://www.yahoo.com/` or `http://www.altavista.com/`.

The archive chooses an available capture; the requested year does not guarantee that a capture exists in that year.

Test from a modern computer using curl:

```sh
curl -L -x http://127.0.0.1:8888 http://www.yahoo.com/
```

Press Ctrl+C to stop the proxy.

## Command-line options

| Option | Default | Description |
| --- | --- | --- |
| `--host HOST` | `127.0.0.1` | Listening address. |
| `--port PORT` | `8888` | Listening TCP port. |
| `--date DATE` | `1999` | Requested Wayback year or compact capture timestamp. |
| `--source SOURCE` | `auto` | Archive source: `auto`, `wayback` or `oocities`. |
| `--timeout SECONDS` | `30` | Upstream network operation timeout. |
| `--info` | Off | Show the actual Wayback capture date on HTML pages with a valid capture timestamp. |
| `--textmode` | Off | Simplify HTML for text-only browsers such as LMB and Lynx, converting visible text to ASCII. |
| `--petscii` | Off | Use PETSCII-compatible display substitutions; requires `--textmode`. |
| `--img-to-text [WIDTH]` | Off (39 when enabled) | Convert opened images to character art; optional width 1–256. |
| `--glyph-test [IMAGE]` | Off | Return a local sample image on every request. |
| `--version` | | Show the version and exit. |
| `-h`, `--help` | | Show command-line help. |

For a browser on another computer, bind to a reachable interface:

```sh
python3 timebackproxy.py --host 0.0.0.0 --port 8888 --date 1995
```

Use the proxy computer's LAN IP in the browser. Restrict access to trusted clients using your firewall: TimeBackProxy has no authentication and is not intended as a public proxy.

## Change the snapshot from your browser

Navigate to the special internal address `http://snapshot/DATE`. No external DNS lookup is needed when using the proxy correctly.

| Example URL | Requested date (UTC) |
| --- | --- |
| `http://snapshot/1996` | Year |
| `http://snapshot/199610` | Year and month |
| `http://snapshot/19961017` | Day |
| `http://snapshot/1996101723` | Hour |
| `http://snapshot/199610172359` | Minute |
| `http://snapshot/19961017235908` | Second |

The same date formats are accepted by `--date`.

Changing the date clears remembered per-host capture timestamps and returns an HTTP 302 redirect to the last successfully fetched HTML page. If no page has been fetched, a confirmation page is returned instead. Invalid date commands return HTTP 400.

For example, open `http://www.yahoo.com/`, then visit `http://snapshot/1997` to revisit Yahoo with the new date.

The selected date, last page and capture preferences are held in memory and shared by all clients. Restarting TimeBackProxy resets them. OoCities content is not date-selectable.

## Archive sources

- **auto:** GeoCities and OoCities addresses are mapped to `www.oocities.org`; other addresses use Wayback.
- **wayback:** GeoCities and other original websites use Wayback. Explicit OoCities addresses still go directly to OoCities.
- **oocities:** Only GeoCities and OoCities addresses are accepted.

```sh
python3 timebackproxy.py --source wayback --date 1998
python3 timebackproxy.py --source oocities --textmode
```

For example, `http://www.geocities.com/SiliconValley/` maps to `https://www.oocities.org/SiliconValley/` in automatic mode. Availability depends on the archive. OoCities connections use TLS 1.2 with certificate verification enabled; Wayback uses the default TLS policy. There is no automatic Wayback fallback on OoCities connection failure.

## Snapshot selection and redirects

Wayback requests use raw replay (`id_`) URLs. TimeBackProxy follows archive redirects internally when they select a capture of the same original URL. If a replay returns 404, it asks the Wayback availability API for a nearby successful capture and may retry once.

The actual 14-digit capture timestamp is remembered per hostname, helping subsequent requests stay near the same period. Redirects to a different original address are passed to the browser as HTTP/1.0 302 responses with an absolute `Location` header and an empty body.

Archived replay prefixes are removed from HTML and CSS, and HTTPS links are rewritten to HTTP for older clients. Upstream archive connections still use HTTPS. There is no live-web fallback.

## Snapshot information

```sh
python3 timebackproxy.py --date 1996 --info
```

Successful Wayback HTML pages with a valid capture timestamp show a line such as:

```text
TimeBackProxy snapshot: 1996-10-17 23:59
```

This is the actual Wayback capture time in UTC, not the requested date. If the timestamp cannot be determined, or the page comes from OoCities, no banner is inserted.

## Text mode

```sh
python3 timebackproxy.py --date 1996 --info --textmode
```

Text mode is intended for simple browsers and serial terminals, including C64 line-mode browsers. It:

- Removes scripts, styles and unsupported tags and attributes.
- Preserves basic HTML structure, hyperlinks and simple form elements; flattens table rows into lines separated by ` | `.
- Replaces images with bracketed ALT text or the filename without extension; strips surrounding brackets from ALT text, prefixes numeric-only labels with `img`, and uses `[IMAGE]` if no label is available.
- Replaces iframes with `[IFRAME]` (linked when the source is accepted), lists frameset names and linked sources under `+-- frameset --+`, and suppresses `noframes`.
- Converts horizontal rules to eight hyphens and preserves line breaks in preformatted text and textareas.
- Removes OoCities content after the first actual closing HTML tag.
- Decodes HTML entities, transliterates accented characters and replaces unsupported characters with `?`.
- Produces ASCII HTML with retained CRLF line breaks, escaping reserved markup characters as needed.

It is simplified HTML, not a plain-text renderer or a security sanitizer. Binary resources are unchanged unless optional image conversion is enabled.

### ASCII and PETSCII character conversion

```sh
# Standard ASCII terminal
python3 timebackproxy.py --textmode

# C64-compatible display glyphs
python3 timebackproxy.py --textmode --petscii
```

Without `--textmode`, character conversion is disabled (normal archive URL rewriting still applies). Using `--petscii` alone is an argument error. Conversion applies to HTML and XHTML GET responses, not standalone plain-text or binary resources except for optional image conversion.

| Original | ASCII mode | PETSCII mode |
| --- | --- | --- |
| `·` `•` `●` | `-` | `-` |
| `–` `—` `−` | `-` | `-` |
| `‘` `’` | `'` | `'` |
| `“` `”` | `"` | `"` |
| `…` | `...` | `...` |
| `©` `®` `™` | `(C)` `(R)` `(TM)` | Same |
| `€` | `E` | `E` |
| `£` | `GBP` | `$5C` (pound glyph) |
| `\` | `\` | `/` |
| `_` | `_` | `$64` (byte 0x64) |
| `{` / `}` | `{` / `}` | `(` / `)` |
| `^` | `^` | `$5E` (up arrow) |
| `↑` | `^` | `$5E` (up arrow) |
| `←` | `<-` | `$5F` (left arrow) |
| `→` | `->` | `->` |
| `~` | `~` | `''` |
| `×` `÷` | `x` `/` | Same |
| Accented letters | Unaccented letters | Same |
| Non-breaking space | Space | Space |
| Unsupported characters | `?` | `?` |

Dollar-prefixed hexadecimal values denote single transmitted bytes, not literal strings. PETSCII mode is **not full PETSCII encoding**: HTTP and HTML remain ASCII-compatible, and the response declares `charset=us-ascii`. The client must display the substituted bytes as the intended C64 glyphs. A client performing its own ASCII-to-PETSCII translation may display them differently.

### Conversion logic

1. Rewrite archived URLs using the existing proxy logic.
2. Detect the source charset from HTTP headers or HTML metadata; otherwise try UTF-8 with Windows-1252 fallback.
3. Parse HTML with `TextHTML` and decode character references (for example `&middot;`, `&euro;`, `&pound;`).
4. Convert visible text with `terminal_text(value, petscii=False)`, using `ASCII_MAP` or `PETSCII_MAP` in one translation pass, followed by NFKD normalization and printable ASCII filtering.
5. Escape reserved HTML characters. Process attributes separately: non-ASCII URL characters are percent-encoded, and PETSCII display substitutions do not modify links or form attributes.
6. Serialize ASCII HTML, optionally insert snapshot information, normalize retained line endings to CRLF and calculate the final `Content-Length`.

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

## Using wifitcpser and VICE

Start TimeBackProxy in one terminal (use `--petscii` if your C64 client displays the substituted glyph bytes directly):

```sh
python3 timebackproxy.py --date 1996 --info --textmode --petscii
```

Start a version of wifitcpser supporting `--proxy` in another terminal:

```sh
python3 wifitcpser.py --proxy 127.0.0.1:8888
```

Configure VICE's emulated serial interface to connect to wifitcpser at `127.0.0.1:25232` using IP232. Match the emulated serial speed to the modem configuration (wifitcpser defaults to 1200 baud).

```text
C64 browser <-> VICE <-> wifitcpser <-> TimeBackProxy <-> Archive
                   IP232          HTTP           HTTPS
```

The C64 browser can use original HTTP URLs without implementing an HTTP proxy itself. wifitcpser routes ordinary port 80 calls through TimeBackProxy and converts requests to proxy format. Phonebook calls and TLS calls bypass the proxy. Use `http://snapshot/1996` in the C64 browser to change the archive date.

For serial diagnostics:

```sh
python3 -u wifitcpser.py --proxy 127.0.0.1:8888 --debug-io 2>&1 | tee debug.log
```

If a redirect displays an empty page, verify that the browser supports HTTP redirects and handles modem disconnection correctly. TimeBackProxy's redirect responses intentionally have no body.

## Limitations and troubleshooting

- HTTP/1.0 responses; GET and HEAD requests are supported. HTTPS CONNECT tunnelling and POST are not supported.
- Archived pages, images and links may be missing, incomplete or captured at different dates.
- Modern JavaScript applications and interactive services may not work. Forms are not guaranteed to function against archived sites.
- Responses are buffered in memory, with a 16 MiB limit on fetched bodies. Unexpected compressed upstream responses are rejected.
- A slow archive may require a longer timeout, e.g. `--timeout 60`.
- HTTP 502 can indicate an upstream network failure, unsupported archive URL, invalid request or archive redirect loop. Inspect the terminal log for details.
- The proxy logs incoming client requests before fetching, TLS policy for OoCities, redirects, snapshot selections and fallback attempts to the terminal. It does not maintain a persistent page cache.

TimeBackProxy is designed for historical browsing, not for general-purpose Internet access or confidential traffic. The client-to-proxy connection is unencrypted.
