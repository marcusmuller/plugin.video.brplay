
import email.parser
import email.policy
import hmac
import html
import json
import os
import secrets
import socket
import threading
from collections import namedtuple
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import xbmcgui

from resources.lib.core import kodi, qr
from resources.lib.globo import auth

MAX_FORM_BYTES = 2 * 1024 * 1024
# The texts of the page, how to read the cookie from a cookies.txt file and what connects the account.
# With the name of a cookie that the website lets its own pages read, the page also offers a bookmark that sends it
Page = namedtuple('Page', 'title subtitle instructions field not_found refused read_file connect cookie site')
Page.__new__.__defaults__ = ('', '')


def _globo_page():
    return Page(
        title=kodi.lang(35420),
        subtitle=kodi.lang(35421),
        instructions=kodi.lang(35422),
        field=kodi.lang(35006),
        not_found=kodi.lang(35427),
        refused=kodi.lang(35013),
        read_file=auth.extract_glbid_from_cookies_text,
        connect=lambda token: auth.validate_glbid(token)[0],
    )


def _read_form(headers, stream):
    """Return {field: text} of a multipart form; the cgi module left Python in version 3.13."""
    length = int(headers.get('Content-Length') or 0)
    if not 0 <= length <= MAX_FORM_BYTES:
        raise ValueError('invalid form size')
    head = f"Content-Type: {headers.get('Content-Type', '')}\r\n\r\n".encode('latin-1')
    message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + stream.read(length))
    return {
        part.get_param('name', '', header='content-disposition'):
            (part.get_payload(decode=True) or b'').decode('utf-8', errors='ignore')
        for part in message.iter_parts()
    }


def _get_local_ip():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(('8.8.8.8', 80))
        return sock.getsockname()[0]
    except Exception:
        return '127.0.0.1'
    finally:
        sock.close()


_HTML_PAGE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
  body {{ background:#111318; color:#f1f5f9; font-family:system-ui,-apple-system,sans-serif; margin:0; padding:24px; }}
  .card {{ max-width:460px; margin:20px auto; background:#1c212b; border-radius:16px; padding:24px;
    box-shadow:0 12px 32px rgba(0,0,0,.4); }}
  h1 {{ font-size:1.3rem; margin:0 0 8px; }}
  h2 {{ font-size:1.05rem; margin:24px 0 8px; }}
  a {{ color:#fda4af; font-weight:700; }}
  p, li {{ color:#cbd5e1; font-size:.92rem; line-height:1.45; }}
  label {{ display:block; font-weight:600; margin:16px 0 6px; font-size:.9rem; }}
  textarea, input[type=file] {{ width:100%; box-sizing:border-box; border-radius:10px; border:1px solid #334155;
    background:#0f172a; color:#f8fafc; padding:10px; font-size:.9rem; }}
  button {{ width:100%; margin-top:18px; padding:12px; border:none; border-radius:10px; background:#e11d48;
    color:#fff; font-weight:700; font-size:1rem; cursor:pointer; }}
  .msg {{ margin-top:14px; padding:10px 12px; border-radius:8px; font-size:.9rem; background:{msg_bg}; }}
</style>
</head>
<body>
  <div class="card">
    <h1>{title}</h1>
    {message_html}
    {content}
  </div>
</body>
</html>
"""

_HTML_FORM = """
    <p>{instructions}</p>
    <form method="POST" enctype="multipart/form-data" action="/?c={code}">
      <label for="glbid">{token_label}</label>
      <textarea id="glbid" name="glbid" rows="3"></textarea>
      <label for="cookies_file">{file_label}</label>
      <input id="cookies_file" name="cookies_file" type="file" accept=".txt,text/plain">
      <button type="submit">{submit}</button>
    </form>
"""

# The address of the bookmark has the cookie after the #, a part that browsers do not send and nobody logs
_HTML_BOOKMARK = """
    <h2>{heading}</h2>
    <ol>{steps}</ol>
    <textarea id="bookmark" rows="3" readonly>{bookmark}</textarea>
    <button type="button" id="copy">{copy}</button>
    <p>{drag} <a href="{bookmark}" onclick="return false">{name}</a></p>
    <h2>{other}</h2>
"""

_HTML_BOOKMARK_SCRIPT = """
    <script>
      var copy = document.getElementById('copy');
      copy.onclick = function () {
        var field = document.getElementById('bookmark');
        field.focus();
        field.setSelectionRange(0, field.value.length);
        if (document.execCommand('copy')) { copy.textContent = COPIED; }
      };
      if (location.hash.indexOf('#t=') === 0) {
        var field = document.getElementById('glbid');
        field.value = decodeURIComponent(location.hash.slice(3));
        history.replaceState(null, '', location.pathname + location.search);
        field.form.submit();
      }
    </script>
"""


def _bookmark_code(page, url):
    """The address of a bookmark that, on the website, opens this page with the cookie of the account."""
    message = json.dumps(kodi.lang(35528, page.site))
    return (
        "javascript:(function(){var m=document.cookie.match(/(?:^|; ?)" + page.cookie + "=([^;]+)/);"
        "if(m){location.href=" + json.dumps(url) + "+String.fromCharCode(35)+'t='+encodeURIComponent(m[1])}"
        "else{alert(" + message + ")}})()"
    )


def _bookmark_html(page, url):
    steps = (kodi.lang(35520), kodi.lang(35521), kodi.lang(35522, page.site), kodi.lang(35523))
    return _HTML_BOOKMARK.format(
        heading=html.escape(kodi.lang(35519)),
        steps=''.join(f'<li>{html.escape(step)}</li>' for step in steps),
        bookmark=html.escape(_bookmark_code(page, url)),
        copy=html.escape(kodi.lang(35524)),
        drag=html.escape(kodi.lang(35526, page.site)),
        name=html.escape(kodi.lang(35529)),
        other=html.escape(kodi.lang(35527)),
    )


class _QrLoginDialog(xbmcgui.WindowDialog):
    def __init__(self, qr_path, url, page):
        super().__init__()
        # Coordinates are in Kodi's 1280x720 virtual grid
        bg = xbmcgui.ControlImage(0, 0, 1280, 720, kodi.fanart_default())
        self.addControl(bg)

        title = xbmcgui.ControlLabel(
            0, 55, 1280, 50,
            f'[B]{page.title}[/B]',
            font='font14',
            textColor='0xFFFFFFFF',
            alignment=0x00000002,
        )
        self.addControl(title)

        subtitle = xbmcgui.ControlLabel(
            0, 102, 1280, 40,
            page.subtitle,
            font='font12',
            textColor='0xFFE2E8F0',
            alignment=0x00000002,
        )
        self.addControl(subtitle)

        qr_img = xbmcgui.ControlImage(465, 155, 350, 350, qr_path)
        self.addControl(qr_img)

        url_label = xbmcgui.ControlLabel(
            0, 525, 1280, 40,
            f'[B]{url}[/B]',
            font='font13',
            textColor='0xFFFFFFFF',
            alignment=0x00000002,
        )
        self.addControl(url_label)

        self.cancel_btn = xbmcgui.ControlButton(
            540, 590, 200, 50,
            kodi.lang(35310),
            alignment=0x00000002 | 0x00000004,
            textColor='0xFFFFFFFF',
            focusedColor='0xFFE11D48',
        )
        self.addControl(self.cancel_btn)
        self.setFocus(self.cancel_btn)

    def onControl(self, control):
        if control == self.cancel_btn:
            self.close()

    def onAction(self, action):
        if action.getId() in (9, 10, 92, 216):  # BACK / ESC / NAV_BACK
            self.close()


def start_qr_login(timeout_seconds=180, page=None):
    """Display a local QR Code & run a temporary HTTP form to receive the cookie of an account or cookies.txt."""
    page = page or _globo_page()
    kodi.ensure_data_dir()
    code = secrets.token_hex(3).upper()  # 6-char hex access code
    result = {'ok': False, 'done': threading.Event()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            kodi.log(f'Sign-in page: {fmt % args}')

        def _authorized(self):
            qs = parse_qs(urlparse(self.path).query)
            return hmac.compare_digest(qs.get('c', [''])[0].encode(), code.encode())

        def _send_html(self, status, message='', bg='#334155', with_form=True):
            msg_html = f'<div class="msg">{html.escape(message)}</div>' if message else ''
            content = ''
            if with_form:
                content = _HTML_FORM.format(
                    code=code,
                    instructions=html.escape(page.instructions),
                    token_label=html.escape(page.field),
                    file_label=html.escape(kodi.lang(35423)),
                    submit=html.escape(kodi.lang(35424)),
                )
                if page.cookie:
                    script = _HTML_BOOKMARK_SCRIPT.replace('COPIED', json.dumps(kodi.lang(35525)))
                    content = _bookmark_html(page, url) + content + script
            body = _HTML_PAGE.format(
                message_html=msg_html,
                msg_bg=bg,
                title=html.escape(page.title),
                content=content,
            ).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._authorized():
                self._send_html(403, kodi.lang(35425), '#7f1d1d', with_form=False)
                return
            self._send_html(200)

        def do_POST(self):
            if not self._authorized():
                self._send_html(403, kodi.lang(35425), '#7f1d1d', with_form=False)
                return
            try:
                form = _read_form(self.headers, self.rfile)
                raw_token = form.get('glbid', '').strip()
                if not raw_token and form.get('cookies_file'):
                    raw_token = page.read_file(form['cookies_file'])
            except Exception as exc:
                kodi.log_warning(f'Sign-in page: unreadable form: {type(exc).__name__}')
                self._send_html(400, kodi.lang(35426), '#7f1d1d')
                return

            if not raw_token:
                self._send_html(400, page.not_found, '#7f1d1d')
                return

            try:
                ok = page.connect(raw_token)
            except Exception as exc:
                kodi.log_warning(f'Sign-in page: account not checked: {type(exc).__name__}: {exc}')
                ok = False
            if ok:
                self._send_html(200, kodi.lang(35428), '#14532d', with_form=False)
                result['ok'] = True
                result['done'].set()
            else:
                self._send_html(401, page.refused, '#7f1d1d')

    server = ThreadingHTTPServer(('0.0.0.0', 0), Handler)
    port = server.server_address[1]
    local_ip = _get_local_ip()
    url = f'http://{local_ip}:{port}/?c={code}'

    qr_path = os.path.join(kodi.DATA_PATH, 'qr_login.png')
    qr.save_qr_png(url, qr_path, scale=10, border=4)

    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    dlg = _QrLoginDialog(qr_path, url, page)
    dlg.show()

    def _watcher():
        if result['done'].wait(timeout_seconds):
            dlg.close()

    watcher = threading.Thread(target=_watcher, daemon=True)
    watcher.start()

    try:
        dlg.doModal()
    finally:
        server.shutdown()
        server.server_close()
        kodi.delete_file(qr_path)

    return result['ok']
