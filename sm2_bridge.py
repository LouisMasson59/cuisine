# -*- coding: utf-8 -*-
"""Pont SM2 de démonstration -> API standard Openbravo, exécuté par GitHub Actions.

action = send  : POST ImportService/BusinessPartner (fiche client, si fournie), POST External Order Loader, puis suivi (GET Order/byDocumentNo) pendant N minutes
action = watch : suivi seul (relance depuis le bouton « Actualiser »)
action = ping  : test de connexion Openbravo

Chaque résultat est écrit dans sm2/<documentNo>.json sur la branche sm2-data, que le site relit.
Aucune dépendance : bibliothèque standard Python uniquement.
"""
import base64, datetime, json, os, sys, time, urllib.error, urllib.parse, urllib.request

OB = os.environ['OB_URL'].rstrip('/')
OB_AUTH = 'Basic ' + base64.b64encode(f"{os.environ['OB_USER']}:{os.environ['OB_PASSWORD']}".encode()).decode()
GH = os.environ.get('GITHUB_API', 'https://api.github.com')
REPO, TOKEN = os.environ['GITHUB_REPOSITORY'], os.environ['GITHUB_TOKEN']
BRANCH = os.environ.get('DATA_BRANCH', 'sm2-data')
RUN = os.environ.get('GITHUB_RUN_ID', 'local')
ACTION, DOC, NONCE = os.environ['ACTION'], os.environ['DOCNO'], os.environ.get('NONCE', '')
MINUTES = int(os.environ.get('MINUTES') or 20)
INTERVAL = int(os.environ.get('INTERVAL') or 15)
PATH_OL = '/org.openbravo.mobile.core.service.jsonrest/org.openbravo.retail.posterminal.ExternalOrderLoader'
PATH_GET = '/ws/org.openbravo.api.ExportService/Order/byDocumentNo?documentNo='
PATH_BP = '/ws/org.openbravo.api.ImportService/BusinessPartner'


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')


def http(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            code, txt = r.status, r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        code, txt = e.code, e.read().decode('utf-8', 'replace')
    except Exception as e:  # réseau, DNS, TLS
        return 'ERR', str(e)
    try:
        return code, json.loads(txt)
    except ValueError:
        return code, txt[:4000]


def ob(method, path, body=None):
    return http(method, OB + path, body, {'Authorization': OB_AUTH, 'Accept': 'application/json', 'Content-Type': 'application/json'})


def gh(method, path, body=None):
    return http(method, f'{GH}/repos/{REPO}{path}', body, {'Authorization': 'Bearer ' + TOKEN, 'Accept': 'application/vnd.github+json',
                                                          'X-GitHub-Api-Version': '2022-11-28', 'Content-Type': 'application/json'})


def ensure_branch():
    if gh('GET', f'/git/ref/heads/{BRANCH}')[0] == 200:
        return
    _, repo = gh('GET', '')
    _, ref = gh('GET', f"/git/ref/heads/{repo['default_branch']}")
    gh('POST', '/git/refs', {'ref': f'refs/heads/{BRANCH}', 'sha': ref['object']['sha']})


def path_of(name):
    return 'sm2/' + urllib.parse.quote(name) + '.json'


def read(name):
    code, j = gh('GET', f'/contents/{path_of(name)}?ref={BRANCH}')
    if code == 200:
        return json.loads(base64.b64decode(j['content']).decode()), j['sha']
    return {}, None


def write(name, rec, msg):
    content = base64.b64encode(json.dumps(rec, ensure_ascii=False, indent=1).encode()).decode()
    for _ in range(6):
        _, sha = read(name)
        body = {'message': f'{msg} [run {RUN}]', 'branch': BRANCH, 'content': content}
        if sha:
            body['sha'] = sha
        code, j = gh('PUT', f'/contents/{path_of(name)}', body)
        if code in (200, 201):
            return
        time.sleep(2)
    sys.exit(f'Écriture impossible de {name} : HTTP {code} {j}')


def get_status():
    url = PATH_GET + urllib.parse.quote(DOC)
    code, res = ob('GET', url)
    item = res['data'][0] if code == 200 and isinstance(res, dict) and res.get('data') else None
    return url, code, res, item


def main():
    ensure_branch()
    if ACTION == 'ping':
        url = PATH_GET + 'PING-SM2&_pageSize=1'
        code, res = ob('GET', url)
        write('_ping', {'at': now(), 'nonce': NONCE, 'http': code, 'url': url, 'response': res, 'runId': RUN}, 'ping')
        print('ping', code)
        return

    rec, _ = read(DOC)
    rec['docNo'] = DOC
    if ACTION == 'send':
        payload = json.loads(os.environ['PAYLOAD'])
        if os.environ.get('CUSTOMER'):
            customer = json.loads(os.environ['CUSTOMER'])
            code, res = ob('POST', PATH_BP, customer)
            ok = isinstance(code, int) and 200 <= code < 300 and not (isinstance(res, dict) and (res.get('errors') or res.get('error')))
            rec['customer'] = {'at': now(), 'nonce': NONCE, 'http': code, 'request': customer, 'response': res, 'runId': RUN}
            write(DOC, rec, f'customer {DOC}')
            print('customer', code, json.dumps(res)[:300])
            if not ok:
                return
        code, res = ob('POST', PATH_OL, payload)
        rec['send'] = {'at': now(), 'nonce': NONCE, 'http': code, 'request': payload, 'response': res, 'runId': RUN}
        write(DOC, rec, f'send {DOC}')
        ok = code == 200 and isinstance(res, dict) and res.get('response', {}).get('status') == 0
        print('send', code, json.dumps(res)[:300])
        if not ok:
            return

    until = time.time() + 60 * MINUTES
    rec['watch'] = {'active': True, 'until': datetime.datetime.fromtimestamp(until, datetime.timezone.utc).isoformat(timespec='seconds'), 'runId': RUN}
    write(DOC, rec, f'watch {DOC}')
    last = None
    while time.time() < until:
        url, code, res, item = get_status()
        sig = json.dumps([code, item and item.get('docStatus'), item and item.get('payments'), item and item.get('isCancelled'),
                          item and item.get('isDelivered'), item and item.get('grossAmount')], sort_keys=True, default=str)
        if sig != last:
            rec['status'] = {'at': now(), 'http': code, 'url': url, 'response': res if item is None else {'data': [item]}}
            write(DOC, rec, f'status {DOC}')
            last = sig
            print('status', code, item and item.get('docStatus'))
        if item:
            paid = sum(float(p.get('paidAmount', p.get('amount', 0)) or 0) for p in item.get('payments') or [] if not p.get('isNettingPayment'))
            if item.get('isCancelled') or paid >= float(item.get('grossAmount') or 0) - 0.005:
                break  # soldée ou annulée : fin du suivi
        time.sleep(INTERVAL)
    rec['watch']['active'] = False
    write(DOC, rec, f'watch end {DOC}')


if __name__ == '__main__':
    main()
