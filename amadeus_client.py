"""Amadeus Self-Service API client (OAuth2 + generic request).

Reads credentials from the tenant's 'amadeus_api' integration config_json:
  {"client_id": "...", "client_secret": "...", "environment": "test|production"}
Tokens are cached in-process with expiry. All failures return clear errors;
no exception escapes to callers.
"""
import json
import sys
import time
import urllib.parse
import urllib.request

_TOKEN_CACHE = {}

HOSTS = {
    'test': 'https://test.api.amadeus.com',
    'production': 'https://api.amadeus.com',
}


def _config(conn, tenant_id):
    from db import q
    row = q(conn, "SELECT config_json,status FROM integrations WHERE tenant_id=? AND provider='amadeus_api' LIMIT 1",
            (tenant_id,), one=True)
    if not row:
        return {}
    cfg = row.get('config_json') or {}
    cfg = json.loads(cfg) if isinstance(cfg, str) else dict(cfg)
    cfg['_status'] = row.get('status')
    return cfg


def is_configured(conn, tenant_id):
    cfg = _config(conn, tenant_id)
    return bool(cfg.get('client_id') and cfg.get('client_secret'))


def _http(url, method='GET', data=None, headers=None, timeout=20):
    body = json.dumps(data).encode('utf-8') if data is not None else None
    h = {'Content-Type': 'application/json', 'Accept': 'application/json'}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=body, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode('utf-8')
        return json.loads(raw) if raw else {}


def get_token(conn, tenant_id, force=False):
    cfg = _config(conn, tenant_id)
    cid = cfg.get('client_id')
    secret = cfg.get('client_secret')
    if not cid or not secret:
        return None, 'Amadeus API not configured (client_id/client_secret missing)'
    env = cfg.get('environment') or 'test'
    host = HOSTS.get(env, HOSTS['test'])
    cached = _TOKEN_CACHE.get((tenant_id, env))
    if cached and cached['expires'] > time.time() and not force:
        return cached['token'], None
    try:
        resp = _http(host + '/v1/security/oauth2/token', method='POST', data={
            'grant_type': 'client_credentials',
            'client_id': cid,
            'client_secret': secret,
        }, headers={'Content-Type': 'application/x-www-form-urlencoded'})
        token = resp.get('access_token')
        if not token:
            return None, 'Amadeus token response missing access_token'
        _TOKEN_CACHE[(tenant_id, env)] = {
            'token': token,
            'expires': time.time() + int(resp.get('expires_in', 1800)) - 60,
        }
        return token, None
    except Exception as exc:
        return None, f'Amadeus auth failed: {exc}'


def request(conn, tenant_id, path, params=None, method='GET', data=None):
    token, err = get_token(conn, tenant_id)
    if err:
        return None, err
    cfg = _config(conn, tenant_id)
    host = HOSTS.get(cfg.get('environment') or 'test', HOSTS['test'])
    url = host + path
    if params:
        url += '?' + urllib.parse.urlencode(params)
    try:
        resp = _http(url, method=method, data=data, headers={'Authorization': 'Bearer ' + token})
        return resp, None
    except Exception as exc:
        return None, f'Amadeus request failed: {exc}'


def search_flights(conn, tenant_id, origin, destination, departure_date, adults=1,
                   return_date=None, cabin=None, max_results=20):
    params = {
        'originLocationCode': origin,
        'destinationLocationCode': destination,
        'departureDate': departure_date,
        'adults': adults,
        'max': max_results,
    }
    if return_date:
        params['returnDate'] = return_date
    if cabin:
        params['travelClass'] = cabin.upper()
    return request(conn, tenant_id, '/v2/shopping/flight-offers', params=params)
