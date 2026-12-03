"""Local, single-user AI Pass text bridge. Python 3.10+, standard library only.

Optional Windows DPAPI session persistence is explicitly enabled by the installer.
"""
import copy
import base64
import hashlib
import os
import re
import hmac
import json
import secrets
import shlex
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError

PORT = 18789
ROOT = Path(__file__).resolve().parent
SETUP = secrets.token_urlsafe(32)
KEY = os.environ.get('AIPASS_BRIDGE_KEY') or secrets.token_urlsafe(32)
STATE = {}
LOCK = threading.Lock()
CHAT_URL = 'https://content-us-discoveryengine.googleapis.com/v1alpha/locations/us/widgetStreamAssist'
PERSIST = (ROOT / 'remember-session.enabled').exists()
VAULT_PATH = ROOT / 'data' / 'session.dpapi'
STATUS = {'state':'needs_setup', 'last_success':None}
if PERSIST:
    import vault
    saved = vault.load(VAULT_PATH)
    if saved:
        KEY = saved['api_key']
        STATE.update(saved.get('session') or {})
    else:
        vault.save(VAULT_PATH, {'version':1, 'api_key':KEY, 'session':{}})
if STATE:
    STATUS['state'] = 'ready'


def save_session():
    if PERSIST:
        # Never retain the captured user's test prompt in the saved template.
        session = copy.deepcopy(STATE)
        if session.get('chat'):
            session['chat']['body']['streamAssistRequest']['query'] = {'parts':[{'text':''}]}
        vault.save(VAULT_PATH, {'version':1, 'api_key':KEY, 'session':session})


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def parse_curl(text):
    """Parse the data, never execute the pasted shell command."""
    words = shlex.split(text.replace('\\\r\n', '').replace('\\\n', ''))
    url, headers, body = '', {}, None
    i = 0
    while i < len(words):
        w = words[i]
        if w in ('--url', '-H', '--header', '-b', '--cookie', '--data-raw', '--data', '--data-binary', '-d'):
            i += 1
            if i >= len(words):
                raise ValueError('Incomplete cURL option')
            val = words[i]
            if w == '--url':
                url = val
            elif w in ('-H', '--header'):
                k, v = val.split(':', 1)
                headers[k.lower()] = v.strip()
            elif w in ('-b', '--cookie'):
                headers['cookie'] = val
            else:
                body = json.loads(val)
        elif w.startswith('https://'):
            url = w
        i += 1
    # Only forward required headers, with no redirects to another origin.
    keep = {'authorization', 'cookie', 'user-agent', 'origin', 'referer', 'content-type', 'x-goog-api-client'}
    return {'url': url, 'headers': {k:v for k,v in headers.items() if k in keep}, 'body': body}


def configure(chat_text, refresh_text=''):
    if not chat_text.strip() and refresh_text.strip():
        refresh = parse_curl(refresh_text)
        validate_refresh(refresh)
        with LOCK:
            if not STATE:
                raise ValueError('Connect the chat request first')
            STATE['refresh'] = refresh
            save_session()
            STATUS['state'] = 'ready'
            return STATE['model']
    chat = parse_curl(chat_text)
    if chat['url'] != CHAT_URL:
        raise ValueError('Use the widgetStreamAssist POST request from your own AI Pass page')
    body = chat['body']
    if not isinstance(body, dict) or not body.get('configId') or 'streamAssistRequest' not in body:
        raise ValueError('Missing chat request payload')
    if not chat['headers'].get('authorization', '').startswith('Bearer '):
        raise ValueError('Missing Authorization header; select the fetch request, not preflight')
    refresh = parse_curl(refresh_text) if refresh_text.strip() else None
    if refresh:
        validate_refresh(refresh)
    model = body['streamAssistRequest'].get('assistGenerationConfig', {}).get('modelId') or 'auto'
    with LOCK:
        STATE.clear()
        STATE.update(chat=chat, refresh=refresh, model=model)
        save_session()
        STATUS['state'] = 'ready'
    return model


def validate_refresh(refresh):
    u = urlsplit(refresh['url'])
    if u.scheme != 'https' or u.netloc != 'vertexaisearch.cloud.google' or u.path != '/auth/getoxsrf':
        raise ValueError('Refresh request must be the AI Pass getoxsrf request')
    if not refresh['headers'].get('cookie') or refresh['body'] is not None:
        raise ValueError('The getoxsrf GET request must include your session cookie')


def renew(refresh, authorization):
    raw = fetch(refresh)
    tokens = re.findall(r'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', raw)
    if tokens:
        return 'Bearer ' + max(tokens, key=len)
    # Google issues an XSRF signing key rather than a complete bearer token.
    # Preserve the claims of this user's captured request, and renew only times.
    data = json.loads(raw[raw.index('{'):])
    secret, kid = data.get('xsrfToken'), data.get('keyId')
    if not isinstance(secret, str) or not isinstance(kid, str):
        raise RuntimeError('Session refresh returned an unsupported response')
    old = authorization.removeprefix('Bearer ').split('.')
    decode = lambda s: base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))
    encode = lambda x: base64.urlsafe_b64encode(x).decode().rstrip('=')
    header = json.loads(decode(old[0]))
    payload = json.loads(decode(old[1]))
    if header.get('alg') != 'HS256':
        raise RuntimeError('Unsupported Google session signing algorithm')
    candidates = [decode(secret), secret.encode()]
    signing_key = candidates[0]
    if header.get('kid') == kid:
        for candidate in candidates:
            if hmac.compare_digest(encode(hmac.new(candidate, (old[0]+'.'+old[1]).encode(), hashlib.sha256).digest()), old[2]):
                signing_key = candidate
                break
        else:
            raise RuntimeError('Cannot verify session signing key against captured request')
    header['kid'] = kid
    now = int(time.time())
    payload.update(iat=now, exp=now+300)
    if 'nbf' in payload:
        payload['nbf'] = now
    pack = lambda x: encode(json.dumps(x, separators=(',',':'),ensure_ascii=False).encode())
    unsigned = pack(header) + '.' + pack(payload)
    return 'Bearer ' + unsigned + '.' + encode(hmac.new(signing_key, unsigned.encode(), hashlib.sha256).digest())


def fetch(req):
    data = None if req['body'] is None else json.dumps(req['body'], ensure_ascii=False).encode('utf-8')
    headers = dict(req['headers'])
    headers['accept-encoding'] = 'identity'
    if data is not None:
        headers['content-type'] = 'application/json'
    try:
        with build_opener(NoRedirect()).open(Request(req['url'], data=data, headers=headers), timeout=180) as r:
            return r.read(20_000_000).decode('utf-8')
    except HTTPError as e:
        # Do not expose upstream response bodies, which can contain account data.
        raise RuntimeError('AI Pass HTTP %s. Refresh the session in the setup page.' % e.code) from None


def extract_answer(raw):
    obj = json.loads(raw)
    chunks = obj if isinstance(obj, list) else [obj]
    texts = []
    for c in chunks:
        if 'error' in c:
            raise RuntimeError('AI Pass returned an upstream error')
        answer = c.get('streamAssistResponse', c).get('answer', {})
        for reply in answer.get('replies', []):
            content = reply.get('groundedContent', {}).get('content', {})
            if content.get('thought'):
                continue
            if isinstance(content.get('text'), str):
                texts.append(content['text'])
            for p in content.get('parts', []):
                if not p.get('thought') and isinstance(p.get('text'), str):
                    texts.append(p['text'])
    result = ''.join(texts).strip()
    if not result:
        raise RuntimeError('AI Pass returned no supported text answer')
    return result


def complete(data):
    choice = data.get('tool_choice', data.get('function_call', 'auto'))
    if choice not in (None, 'auto', 'none'):
        raise ValueError('Forced tool calls are not supported by this text-only bridge')
    messages = data.get('messages')
    if not isinstance(messages, list) or not messages:
        raise ValueError('messages must be a non-empty array')
    history = ['system: This connection supports text responses only. Do not call tools or claim to have used tools. Answer the user directly in text.']
    for m in messages:
        content = m.get('content', '')
        if isinstance(content, list):
            if any(p.get('type') != 'text' for p in content):
                raise ValueError('Images and attachments are not implemented')
            content = '\n'.join(p.get('text', '') for p in content)
        if not isinstance(content, str):
            raise ValueError('Unsupported message content')
        history.append(m.get('role', 'user') + ': ' + content)
    with LOCK:
        if not STATE:
            raise ValueError('Connect your AI Pass session in setup first')
        req = copy.deepcopy(STATE['chat'])
        refresh = copy.deepcopy(STATE.get('refresh'))
        model = STATE['model']
    if refresh:
        req['headers']['authorization'] = renew(refresh, req['headers']['authorization'])
    if data.get('model') not in (None, model, 'aipass'):
        raise ValueError('Unknown model; use GET /v1/models')
    payload = req['body']['streamAssistRequest']
    # Use a fresh conversation for each full history to avoid crossing chats.
    session = payload.get('session', '')
    if '/sessions/' in session:
        payload['session'] = session.rsplit('/sessions/', 1)[0] + '/sessions/-'
    payload['query'] = {'parts': [{'text': '\n\n'.join(history)}]}
    payload['fileIds'] = []
    answer = extract_answer(fetch(req))
    STATUS.update(state='ready', last_success=int(time.time()))
    return answer, model


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def valid_host(self):
        return self.headers.get('Host') in ('127.0.0.1:%d' % PORT, 'localhost:%d' % PORT)

    def respond(self, code, obj, kind='application/json; charset=utf-8'):
        out = obj.encode('utf-8') if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(out)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        if not self.valid_host():
            return self.respond(403, {'error': 'Invalid host'})
        if self.path == '/health':
            return self.respond(200, {'running': True, 'configured': bool(STATE), 'mode': 'text-only', 'remember_session':PERSIST, **STATUS})
        if self.path == '/setup/' + SETUP + '/status':
            return self.respond(200, {'configured':bool(STATE), 'remember_session':PERSIST, 'model':STATE.get('model'), 'api_key':KEY, **STATUS})
        if self.path == '/setup/' + SETUP:
            page = (ROOT / 'setup.html').read_text(encoding='utf-8').replace('__SETUP__', SETUP)
            return self.respond(200, page, 'text/html; charset=utf-8')
        if self.path == '/v1/models':
            if not self.authorized():
                return self.respond(401, {'error': {'message': 'Invalid API key'}})
            models = [{'id': STATE['model'], 'object':'model', 'owned_by':'aipass'}] if STATE else []
            return self.respond(200, {'object':'list', 'data':models})
        self.respond(404, {'error':'Not found'})

    def authorized(self):
        return hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + KEY)

    def do_POST(self):
        if not self.valid_host():
            return self.respond(403, {'error':'Invalid host'})
        origin = self.headers.get('Origin')
        if origin and origin not in ('http://127.0.0.1:%d' % PORT, 'http://localhost:%d' % PORT):
            return self.respond(403, {'error':'Invalid origin'})
        try:
            n = int(self.headers.get('Content-Length', '0'))
            if not 0 < n <= 2_000_000:
                raise ValueError('Invalid request size')
            if not self.headers.get('Content-Type','').startswith('application/json'):
                raise ValueError('JSON content type required')
            data = json.loads(self.rfile.read(n))
            if self.path == '/setup/' + SETUP:
                model = configure(data.get('chat', ''), data.get('refresh', ''))
                return self.respond(200, {'ok':True,'model':model,'base_url':'http://127.0.0.1:%d/v1' % PORT,'api_key':KEY})
            if self.path != '/v1/chat/completions':
                return self.respond(404, {'error':'Not found'})
            if not self.authorized():
                return self.respond(401, {'error':{'message':'Invalid API key'}})
            text, model = complete(data)
            common = {'id':'chatcmpl-' + uuid.uuid4().hex, 'created':int(time.time()), 'model':model}
            if not data.get('stream'):
                return self.respond(200, dict(common, object='chat.completion', choices=[{'index':0,'message':{'role':'assistant','content':text},'finish_reason':'stop'}]))
            # SSE compatibility; upstream is buffered in this initial version.
            first = dict(common, object='chat.completion.chunk', choices=[{'index':0,'delta':{'role':'assistant','content':text},'finish_reason':None}])
            last = dict(common, object='chat.completion.chunk', choices=[{'index':0,'delta':{},'finish_reason':'stop'}])
            out = 'data: ' + json.dumps(first, ensure_ascii=False) + '\n\ndata: ' + json.dumps(last) + '\n\ndata: [DONE]\n\n'
            return self.respond(200, out, 'text/event-stream; charset=utf-8')
        except ValueError as e:
            self.respond(400, {'error':{'message':str(e)}})
        except RuntimeError as e:
            STATUS['state'] = 'needs_login' if any(x in str(e) for x in ('401', '403', 'sign in', 'session signing')) else 'error'
            self.respond(502, {'error':{'message':str(e)}})
        except Exception:
            STATUS['state'] = 'error'
            self.respond(502, {'error':{'message':'Gateway request failed; inspect configuration or reconnect AI Pass'}})


if __name__ == '__main__':
    server = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    (ROOT / 'setup-url.txt').write_text('http://127.0.0.1:%d/setup/%s' % (PORT, SETUP), encoding='utf-8')
    print('Gemini Enterprise Gateway listening on 127.0.0.1:%d.' % PORT, flush=True)
    server.serve_forever()
