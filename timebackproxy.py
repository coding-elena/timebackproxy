#!/usr/bin/env python3
"""TimeBackProxy — Turn back time. Browse the past.

Small archive-only HTTP proxy for retro browsers (Python 3.8+).
"""
import argparse
import ssl
import datetime
import re
import html
import json
import posixpath
import unicodedata
from threading import Lock
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, urljoin, urlunsplit, urlencode, quote, unquote
from urllib.request import build_opener, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request
from urllib.error import HTTPError, URLError

# Archive endpoint, replay URL pattern and maximum buffered resource size.
WAYBACK = 'https://web.archive.org'
REPLAY = re.compile(r'^https?://web\.archive\.org/web/\d+(?:[a-z]+_)?/(https?://.*)$', re.I)
LIMIT = 16 * 1024 * 1024


# Match a domain or a real subdomain, not an arbitrary hostname suffix.
def domain(host, suffix):
    return host == suffix or host.endswith('.' + suffix)


# Locate the document boundary using parser events rather than raw tag searches.
class HTMLBoundary(HTMLParser):
    """Find the first actual closing HTML tag, not a string in a script/comment."""
    def __init__(self, text):
        super().__init__(convert_charrefs=False)
        self.text = text
        # Map parser line/column positions back to offsets in the original text.
        self.lines = [0] + [m.end() for m in re.finditer(r'\n', text)]
        self.end = None

    def handle_endtag(self, tag):
        if tag == 'html' and self.end is None:
            line, column = self.getpos()
            start = self.lines[line - 1] + column
            self.end = self.text.index('>', start) + 1


def strip_oocities_footer(data):
    # Latin-1 provides a one-to-one byte mapping, preserving legacy encodings.
    parser = HTMLBoundary(data.decode('latin-1'))
    parser.feed(parser.text)
    parser.close()
    return data[:parser.end] if parser.end is not None else data


# Recover the original browser-facing URL from an archive replay URL.
def original(url):
    match = REPLAY.match(url)
    if match:
        url = match.group(1)
    return re.sub(r'^https://', 'http://', url, flags=re.I)


# Choose the archive backend while preserving the original path and query.
def archive_url(url, date, source):
    p = urlsplit(url)
    host = p.hostname or ''
    if source != 'wayback' and domain(host, 'geocities.com'):
        return urlunsplit(('https', 'www.oocities.org', p.path or '/', p.query, ''))
    if domain(host, 'oocities.org') or domain(host, 'oocities.com'):
        return urlunsplit(('https', 'www.oocities.org', p.path or '/', p.query, ''))
    if source == 'oocities':
        raise ValueError('OoCities mode only supports GeoCities and OoCities URLs')
    return WAYBACK + '/web/' + date + 'id_/' + url


# Restrict outbound requests to approved HTTPS archive hosts and ports.
def allowed(url):
    p = urlsplit(url)
    h = p.hostname or ''
    return (p.scheme == 'https' and not p.username and not p.password
            and p.port in (None, 443) and (h == 'web.archive.org' or
            domain(h, 'oocities.org') or domain(h, 'oocities.com')))


# Disable automatic redirects so each destination can be validated explicitly.
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url, method, timeout, log=None):
    # Bypass environment-configured proxies for upstream archive requests.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    # OoCities may reject TLS 1.3 negotiation; pin its context to TLS 1.2 with certificate verification intact.
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    oocities_opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context))
    # Bound redirect traversal and detect repeated URLs.
    visited = set()
    for _ in range(10):
        if url in visited:
            raise ValueError("Archive redirect loop: " + url)
        visited.add(url)
        if not allowed(url):
            raise ValueError('Redirect outside archive servers refused')
        # Choose the TLS policy again at every redirect hop.
        host = urlsplit(url).hostname or ''
        use_tls12 = domain(host, 'oocities.org') or domain(host, 'oocities.com')
        selected_opener = oocities_opener if use_tls12 else opener
        if use_tls12 and log:
            log('Archive TLS: TLS 1.2 (OoCities)')
        try:
            # Request uncompressed content so the body can be rewritten directly.
            response = selected_opener.open(Request(url, method=method, headers={
                'User-Agent': 'TimeBackProxy/1.0.8', 'Accept-Encoding': 'identity'}), timeout=timeout)
        except HTTPError as exc:
            # Keep HTTP error responses available for normal status and redirect processing.
            response = exc
        if response.code in (301, 302, 303, 307, 308) and response.headers.get('Location'):
            target = urljoin(url, response.headers['Location'])
            if log:
                log("Archive redirect (%s): %s -> %s", response.code, url, target)
            # Follow snapshot-selection and scheme-only redirects internally.
            a, b = REPLAY.match(url), REPLAY.match(target)
            if a and b and original(a.group(1)) != original(b.group(1)):
                return response, target
            # Canonicalize alternate OoCities hostnames before following redirects.
            if urlsplit(target).hostname in ('oocities.com', 'www.oocities.com', 'oocities.org'):
                p = urlsplit(target)
                target = urlunsplit(('https', 'www.oocities.org', p.path or '/', p.query, ''))
            if a and not b and not allowed(target) and original(a.group(1)) == original(target):
                # Some archived redirects point directly to the original HTTPS URL.
                prefix = url[:a.start(1)]
                target = prefix + target
            # Expose redirects outside the archive allowlist to the client instead of fetching them.
            if not allowed(target):
                return response, target
            if log:
                log("Following archive redirect internally: %s", target)
            response.close()
            url = target
            continue
        return response, None
    raise ValueError('Too many archive redirects')


def nearest_snapshot(url, date, timeout, log=None):
    """Ask Wayback for a nearby capture after a replay 404."""
    # Query the availability API using the original URL and requested timestamp.
    endpoint = WAYBACK + '/wayback/available?' + urlencode({'url': url, 'timestamp': date})
    try:
        response, redirect = fetch(endpoint, 'GET', timeout, log)
        with response:
            if redirect or response.code != 200:
                return None
            data = json.loads(response.read(65536))
        capture = data.get('archived_snapshots', {}).get('closest', {})
        stamp = capture.get('timestamp', '')
        target = capture.get('url', '')
        match = REPLAY.match(target)
        # Accept only a successful capture of the same original resource.
        if (capture.get('available') is True and str(capture.get('status')) == '200'
                and re.fullmatch(r'[0-9]{14}', stamp) and match
                and original(match.group(1)) == original(url)):
            return WAYBACK + '/web/' + stamp + 'id_/' + match.group(1)
    except (ValueError, TypeError, AttributeError, OSError, URLError) as exc:
        if log:
            log('Snapshot lookup failed: %s', exc)
    return None


def rewrite(data):
    # Byte substitutions preserve original legacy character encodings.
    data = re.sub(rb'(?:https?://web\.archive\.org)?/web/\d+(?:[a-z]+_)?/(https?://)', rb'\1', data, flags=re.I)
    return re.sub(rb'https://', b'http://', data, flags=re.I)


# Share snapshot preferences across request threads for the lifetime of the server.
class SnapshotCache:
    """Process-local, thread-safe capture preference per exact hostname."""
    def __init__(self):
        self.dates = {}
        self.selected = None
        self.last_url = None
        self.generation = 0
        self.lock = Lock()

    def get(self, url, default):
        with self.lock:
            return self.dates.get(urlsplit(url).hostname, default)

    def begin(self, url, default):
        # Read the effective date and generation atomically.
        with self.lock:
            return self.dates.get(urlsplit(url).hostname, self.selected or default), self.generation

    def select(self, date):
        with self.lock:
            # Changing the date invalidates cached host preferences and in-flight updates.
            self.selected = date
            self.dates.clear()
            self.generation += 1
            return self.last_url

    def loaded(self, url, generation):
        with self.lock:
            # Do not let a request started before a date change replace the last page.
            if generation == self.generation:
                self.last_url = url

    def remember(self, replay, generation=None):
        match = REPLAY.match(replay)
        stamp = re.match(r'^https?://web\.archive\.org/web/(\d{14})(?:[a-z]+_)?/', replay, re.I)
        if not match or not stamp:
            return None
        host = urlsplit(match.group(1)).hostname
        if not host:
            return None
        with self.lock:
            # Reject stale capture updates from an earlier date selection.
            if generation is not None and generation != self.generation:
                return None
            previous = self.dates.get(host)
            self.dates[host] = stamp.group(1)
        return (host, stamp.group(1)) if previous != stamp.group(1) else None


def snapshot_date(response):
    """Return the actual Wayback capture time (UTC), never the requested date."""
    url = response.geturl()
    match = re.match(r'^https?://web\.archive\.org/web/(\d{14})(?:[a-z]+_)?/', url, re.I)
    if match:
        try:
            return datetime.datetime.strptime(match.group(1), '%Y%m%d%H%M%S').strftime('%Y-%m-%d %H:%M')
        except ValueError:
            pass
    return 'Unknown'


# Insert capture information at a suitable document boundary without decoding the body.
def prepend_snapshot_info(data, response):
    date = snapshot_date(response)
    if date == 'Unknown':
        return data
    info = ('TimeBackProxy snapshot: ' + date + '<br>').encode('ascii')
    match = re.search(rb'<body\b(?:[^>"\']|"[^"]*"|\'[^\']*\')*>', data, re.I)
    if not match:
        match = re.search(rb'</head\s*>', data, re.I)
    if not match:
        match = re.search(rb'<html\b[^>]*>', data, re.I)
    if not match:
        match = re.match(rb'(?:\xef\xbb\xbf)?\s*<!doctype\b[^>]*>', data, re.I)
    pos = match.end() if match else (3 if data.startswith(b'\xef\xbb\xbf') else 0)
    return data[:pos] + b'\n' + info + b'\n' + data[pos:]



# Keep structural HTML and links, but discard presentation and active content.
TEXT_TAGS = set('html head title body a p br hr div span h1 h2 h3 h4 h5 h6 ul ol li dl dt dd table tr td th caption tbody thead tfoot pre code blockquote b strong i em u s small big center form input select option textarea button label'.split())
TEXT_ATTRS = {'a': {'href', 'name'}, 'form': {'action', 'method'},
              'input': {'type', 'name', 'value', 'checked', 'size'},
              'select': {'name'}, 'option': {'value', 'selected'},
              'textarea': {'name', 'rows', 'cols'}, 'td': {'colspan', 'rowspan'},
              'th': {'colspan', 'rowspan'}}


# Map common Unicode punctuation and symbols to printable ASCII approximations.
ASCII_MAP = {
    '\u00a0': ' ', '’': "'", '‘': "'", '“': '"', '”': '"',
    '–': '-', '—': '-', '−': '-', '·': '-', '•': '-', '●': '-',
    '…': '...', '©': '(C)', '®': '(R)', '™': '(TM)',
    '€': 'E', '£': 'GBP', '×': 'x', '÷': '/',
    '↑': '^', '←': '<-', '→': '->',
}
# Override selected glyphs for PETSCII display; these are not URL substitutions.
PETSCII_MAP = {**ASCII_MAP, '£': '\x5c', '\\': '/', '↑': '\x5e',
               '←': '\x5f', '_': '\x64', '^': '\x5e', '{': '(', '}': ')', '~': "''"}
ASCII_TRANSLATION = str.maketrans(ASCII_MAP)
PETSCII_TRANSLATION = str.maketrans(PETSCII_MAP)


# Translate visible text, decompose accented characters and discard combining marks.
def terminal_text(value, petscii=False, preserve_lines=False):
    value = value.translate(PETSCII_TRANSLATION if petscii else ASCII_TRANSLATION)
    value = unicodedata.normalize('NFKD', value)
    # Preserve CR/LF only in preformatted contexts; replace other unsupported characters.
    return ''.join(c if 32 <= ord(c) <= 126 or (preserve_lines and c in '\r\n') else ' ' if c.isspace() else '?' for c in value if not unicodedata.combining(c))


def terminal_attribute(value, url=False):
    # Preserve ASCII attribute semantics; percent-encode non-ASCII URL bytes.
    if url:
        return ''.join(c if 32 <= ord(c) <= 126 else quote(c, safe='') for c in value)
    return value


# Rebuild a small HTML subset suitable for retro line-mode browsers.
class TextHTML(HTMLParser):
    def __init__(self, petscii=False):
        super().__init__(convert_charrefs=True)
        self.petscii = petscii
        self.parts = []
        # Track suppressed elements and nesting of preformatted text.
        self.skip = []
        self.pre_depth = 0
        self.frameset_depth = 0
        self.rows = []

    def handle_starttag(self, tag, attrs):
        # Replace an iframe with a navigable link when its source is acceptable.
        if tag == 'iframe' and not self.skip:
            src = (dict(attrs).get('src') or '').strip()
            try:
                valid = bool(src) and urlsplit(src).scheme.lower() in ('', 'http', 'https') and not any(ord(c) < 32 for c in src)
            except ValueError:
                valid = False
            if valid:
                src = html.escape(terminal_attribute(original(src), url=True), quote=True)
                self.parts.append('<a href="' + src + '">[IFRAME]</a>')
            else:
                self.parts.append('[IFRAME]')
            self.skip.append(tag)
            return
        # Suppress active or unsupported elements together with their contents.
        if tag in ('script', 'style', 'iframe', 'object', 'svg', 'noscript', 'noframes'):
            self.skip.append(tag)
            return
        if self.skip:
            return
        # Flatten nested framesets into one list of navigable frame sources.
        if tag == 'frameset':
            if not self.frameset_depth:
                self.parts.append('<p>+-- frameset --+</p>')
            self.frameset_depth += 1
            return
        if tag == 'frame':
            fields = dict(attrs)
            name = html.escape(terminal_text(fields.get('name') or 'frame', self.petscii), quote=False)
            src = (fields.get('src') or '').strip()
            try:
                valid = bool(src) and urlsplit(src).scheme.lower() in ('', 'http', 'https') and not any(ord(c) < 32 for c in src)
            except ValueError:
                valid = False
            link = ''
            if valid:
                href = html.escape(terminal_attribute(original(src), url=True), quote=True)
                label = html.escape(terminal_text(src, self.petscii), quote=False)
                link = ' <a href="' + href + '">' + label + '</a>'
            self.parts.append('<div>' + name + link + '</div>')
            return
        if tag == 'hr':
            self.parts.append('<p>--------</p>')
            return
        # Track each table independently, including nested tables and omitted cell ends.
        if tag == 'table':
            self.rows.append(None)
            return
        if tag in ('thead', 'tbody', 'tfoot', 'caption'):
            return
        if tag == 'tr' and self.rows:
            if self.rows[-1] is not None:
                self.parts.append('</div>')
            self.rows[-1] = 0
            self.parts.append('<div>')
            return
        if tag in ('td', 'th') and self.rows:
            if self.rows[-1] is None:
                self.rows[-1] = 0
                self.parts.append('<div>')
            if self.rows[-1]:
                self.parts.append(' | ')
            self.rows[-1] += 1
            return
        # Prefer descriptive ALT text, then the URL filename without its extension.
        if tag == 'img':
            attributes = dict(attrs)
            label = (attributes.get('alt') or '').strip()
            # Avoid double brackets on archive directory icons and similar labels.
            while label.startswith('[') and label.endswith(']'):
                label = label[1:-1].strip()
            if not label:
                try:
                    path = urlsplit(attributes.get('src') or '').path
                    label = posixpath.splitext(unquote(posixpath.basename(path)))[0]
                except ValueError:
                    label = ''
            # Prefix numeric-only labels, preserving leading zeros.
            if re.fullmatch(r'[0-9]+', label):
                label = 'img' + label
            # Convert only the visible label, and escape it as HTML text.
            self.parts.append('[' + html.escape(terminal_text(label or 'IMAGE', self.petscii), quote=False) + ']')
            return
        if tag not in TEXT_TAGS:
            return
        # Rebuild only allowlisted attributes, preserving their semantic values.
        out = []
        for key, value in attrs:
            if key not in TEXT_ATTRS.get(tag, set()):
                continue
            if value is None:
                out.append(' ' + key)
                continue
            # Reject active URI schemes in retained links and form actions.
            if key in ('href', 'action') and re.match(r'^\s*(?:javascript|data|vbscript):', value, re.I):
                continue
            out.append(' ' + key + '="' + html.escape(terminal_attribute(value, url=key in ('href', 'action')), quote=True).encode('ascii', 'xmlcharrefreplace').decode('ascii') + '"')
        self.parts.append('<' + tag + ''.join(out) + '>')
        # Preserve line breaks inside preformatted text and textareas.
        if tag in ('pre', 'textarea'):
            self.pre_depth += 1

    def handle_endtag(self, tag):
        # Resume output only when the current suppressed element closes.
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
            return
        if tag == 'frameset':
            self.frameset_depth = max(0, self.frameset_depth - 1)
            return
        if tag == 'table':
            if self.rows and self.rows.pop() is not None:
                self.parts.append('</div>')
            return
        if tag == 'tr' and self.rows:
            if self.rows[-1] is not None:
                self.parts.append('</div>')
                self.rows[-1] = None
            return
        if tag in ('td', 'th', 'thead', 'tbody', 'tfoot', 'caption'):
            return
        if tag in TEXT_TAGS and tag not in ('br', 'hr', 'input'):
            self.parts.append('</' + tag + '>')
            if tag in ('pre', 'textarea'):
                self.pre_depth = max(0, self.pre_depth - 1)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data):
        if not self.skip:
            # Escape HTML syntax only, so decoded text cannot become markup.
            self.parts.append(html.escape(terminal_text(data, self.petscii, preserve_lines=bool(self.pre_depth)), quote=False))


# Decode the archived document before feeding the textmode parser.
def textmode_html(data, headers, petscii=False):
    # Prefer the HTTP charset, then inspect an early HTML meta declaration.
    charset = headers.get_content_charset()
    if not charset:
        match = re.search(rb'<meta\b[^>]*charset\s*=\s*["\']?([a-zA-Z0-9_-]+)', data[:8192], re.I)
        charset = match.group(1).decode('ascii') if match else None
    try:
        text = data.decode(charset or 'utf-8-sig')
    except (UnicodeError, LookupError):
        text = data.decode(charset or 'cp1252', errors='replace') if charset and charset.lower() in ('utf-8', 'utf8') else data.decode('cp1252', errors='replace')
    # Serialize the retained markup and converted text as ASCII bytes.
    parser = TextHTML(petscii)
    parser.feed(text)
    parser.close()
    return ''.join(parser.parts).encode('ascii')

# Serve plain HTTP/1.0 to clients that do not support modern HTTPS.
class Proxy(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'
    server_version = 'TimeBackProxy/1.0.8'
    sys_version = ''

    def do_GET(self):
        self.serve_archive()

    def do_HEAD(self):
        self.serve_archive()

    def do_CONNECT(self):
        self.send_error(501, 'Use plain HTTP URLs')

    # Return a bodyless redirect so the retro client can reconnect to the original URL.
    def redirect_to(self, location):
        self.log_request(302)
        self.send_response_only(302)
        self.send_header('Location', location)
        self.send_header('Server', self.version_string())
        self.send_header('Date', self.date_time_string())
        self.send_header('Content-Length', '0')
        self.end_headers()

    def serve_archive(self):
        # Log the incoming request immediately, before any potentially slow upstream operation.
        self.log_message("Client request: %s", self.requestline)
        self.close_connection = True
        try:
            # Accept both absolute proxy URLs and origin-form requests with a Host header.
            url = self.path
            if url.startswith('/'):
                host = self.headers.get('Host')
                if not host:
                    raise ValueError('Absolute URL or Host header required')
                url = 'http://' + host + url
            p = urlsplit(url)
            if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password:
                raise ValueError('Invalid HTTP URL')
            url = urlunsplit((p.scheme, p.netloc, p.path or '/', p.query, ''))
            args = self.server.options
            cache = self.server.snapshots
            # Handle snapshot date commands locally without contacting an archive.
            if p.hostname == 'snapshot':
                try:
                    if p.query or p.port is not None:
                        raise argparse.ArgumentTypeError('Invalid snapshot URL')
                    date = parse_date(p.path.strip('/'))
                except argparse.ArgumentTypeError as exc:
                    self.send_error(400, str(exc))
                    return
                # Clear capture preferences and redirect to the last successfully loaded page.
                last = cache.select(date)
                self.log_message('Snapshot date changed: %s', date)
                if last:
                    self.redirect_to(last)
                else:
                    data = ('<html><body>Snapshot date: ' + date + '<br>No previous page.</body></html>').encode('ascii')
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=us-ascii')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    if self.command == 'GET':
                        self.wfile.write(data)
                return
            # Resolve the effective snapshot date and construct the upstream archive URL.
            date, generation = cache.begin(url, args.date)
            upstream = archive_url(url, date, args.source)
            if date != args.date and REPLAY.match(upstream):
                self.log_message("Using remembered snapshot: %s", date)
            self.log_message("Archive request: %s", upstream)
            response, redirect = fetch(upstream, self.command, args.timeout, self.log_message)
            # Retry a missing Wayback replay using a validated nearby capture when available.
            if not redirect and response.code == 404 and REPLAY.match(upstream):
                self.log_message('Snapshot missing; looking for nearest capture: %s', url)
                fallback = nearest_snapshot(url, date, args.timeout, self.log_message)
                if fallback and fallback not in (upstream, response.geturl()):
                    self.log_message('Retrying nearest snapshot: %s', fallback)
                    response.close()
                    response, redirect = fetch(fallback, self.command, args.timeout, self.log_message)
            with response:
                # Remember redirect targets before the browser reconnects, and
                # successful replay captures after internal redirects/fallbacks.
                capture = redirect if redirect else response.geturl() if response.code == 200 else None
                if capture and REPLAY.match(upstream):
                    remembered = cache.remember(capture, generation)
                    if remembered:
                        self.log_message('Remembered snapshot for %s: %s', *remembered)
                # Translate archive redirects back into browser-facing original URLs.
                if redirect:
                    location = original(redirect)
                    self.log_message('Client redirect: %s', location)
                    self.redirect_to(location)
                    return
                # Read upstream metadata before buffering and transforming the response body.
                status = response.code
                ctype = response.headers.get('Content-Type', 'application/octet-stream')
                encoding = response.headers.get('Content-Encoding', 'identity').lower()
                if encoding != 'identity':
                    raise ValueError('Unexpected compressed archive response')
                # Skip body reads for HEAD and enforce the resource size limit for GET.
                data = b'' if self.command == 'HEAD' else response.read(LIMIT + 1)
                if len(data) > LIMIT:
                    raise ValueError('Archive resource exceeds 16 MiB')
                # Use the final response hostname to identify OoCities after redirects.
                host = urlsplit(response.geturl()).hostname or ''
                if (getattr(args, 'textmode', False)
                        and self.command == 'GET'
                        and (domain(host, 'oocities.org') or domain(host, 'oocities.com'))
                        and ctype.split(';')[0].strip().lower() in ('text/html', 'application/xhtml+xml')):
                    # Remove the injected footer for textmode browsers without JavaScript.
                    cleaned = strip_oocities_footer(data)
                    if len(cleaned) != len(data):
                        self.log_message('OoCities footer removed: %d bytes', len(data) - len(cleaned))
                    data = cleaned
                # Rewrite archive replay links and HTTPS references in supported text resources.
                if ctype.split(';')[0].strip().lower() in ('text/html', 'text/css', 'application/xhtml+xml'):
                    data = rewrite(data)
                # Apply optional HTML simplification and display glyph conversion.
                if (getattr(args, 'textmode', False) and self.command == 'GET'
                        and ctype.split(';')[0].strip().lower() in ('text/html', 'application/xhtml+xml')):
                    data = textmode_html(data, response.headers, getattr(args, 'petscii', False))
                    ctype = 'text/html; charset=us-ascii'
                # Insert the actual capture date only on successful HTML GET responses.
                if (getattr(args, 'info', False) and self.command == 'GET'
                        and status == 200 and ctype.split(';')[0].strip().lower() == 'text/html'):
                    data = prepend_snapshot_info(data, response)
                # Normalize retained line endings to CRLF without doubling existing CRLF pairs.
                if getattr(args, 'textmode', False) and ctype == 'text/html; charset=us-ascii':
                    data = data.replace(b'\r\n', b'\n').replace(b'\r', b'\n').replace(b'\n', b'\r\n')
                # Remember successful HTML pages for the snapshot command redirect.
                if status == 200 and self.command == 'GET' and ctype.split(';')[0].strip().lower() in ('text/html', 'application/xhtml+xml'):
                    cache.loaded(url, generation)
                # Generate response headers after all body transformations so the byte count is accurate.
                self.send_response(status)
                self.send_header('Content-Type', ctype)
                if self.command != 'HEAD':
                    self.send_header('Content-Length', str(len(data)))
                self.send_header('Connection', 'close')
                self.end_headers()
                if self.command != 'HEAD':
                    self.wfile.write(data)
        # A retro client may disconnect while waiting for an upstream response.
        except (BrokenPipeError, ConnectionResetError):
            pass
        # Report upstream or processing failures as HTTP 502 when the client is still connected.
        except (ValueError, URLError, OSError) as exc:
            try:
                self.send_error(502, str(exc))
            except (BrokenPipeError, ConnectionResetError):
                self.log_message("Client disconnected while waiting for archive")


# Validate compact UTC snapshot dates using their length and calendar values.
def parse_date(value):
    formats = {4: '%Y', 6: '%Y%m', 8: '%Y%m%d', 10: '%Y%m%d%H', 12: '%Y%m%d%H%M', 14: '%Y%m%d%H%M%S'}
    try:
        if not value.isascii() or not value.isdigit():
            raise ValueError()
        datetime.datetime.strptime(value, formats[len(value)])
    except (ValueError, KeyError):
        raise argparse.ArgumentTypeError('Expected YYYY, YYYYMM, YYYYMMDD, YYYYMMDDHH, YYYYMMDDHHMM or YYYYMMDDHHMMSS')
    return value


# Parse command-line options and start the threaded HTTP server.
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', action='version', version='TimeBackProxy 1.0.8')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8888)
    parser.add_argument('--date', type=parse_date, default='1999')
    parser.add_argument('--source', choices=('auto', 'wayback', 'oocities'), default='auto')
    parser.add_argument('--timeout', type=float, default=30)
    parser.add_argument('--info', action='store_true', help='Show actual Wayback capture date and time (UTC) on HTML pages with a valid capture timestamp')
    parser.add_argument('--textmode', action='store_true', help='Simplify HTML for ASCII terminals, removing images, scripts and styling')
    parser.add_argument('--petscii', action='store_true', help='Use PETSCII-compatible display glyph substitutions (requires --textmode)')
    args = parser.parse_args()
    # PETSCII substitutions are only supported by the textmode parser.
    if args.petscii and not args.textmode:
        parser.error('--petscii requires --textmode')
    if not 1 <= args.port <= 65535 or args.timeout <= 0:
        parser.error('Invalid port or timeout')
    # Attach shared configuration and snapshot state before accepting requests.
    with ThreadingHTTPServer((args.host, args.port), Proxy) as server:
        server.options = args
        server.snapshots = SnapshotCache()
        print('Turn back time. Browse the past.', flush=True)
        print(f'TimeBackProxy 1.0.8 on {args.host}:{args.port}, date={args.date}, source={args.source}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


# Start the server only when this module is executed directly.
if __name__ == '__main__':
    main()
