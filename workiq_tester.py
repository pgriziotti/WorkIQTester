#!/usr/bin/env python3
"""
Work IQ API tester
==================
Verifica se l'utente che fa login (es. un utente SENZA licenza Microsoft 365 Copilot
ma coperto da una billing policy pay-as-you-go per il servizio "Work IQ API") puo'
interrogare Work IQ sui propri dati (mail, calendario, ecc.).

Solo libreria standard Python 3.9+ (nessun pip install).
Login delegato con device code: si apre il browser e si entra con l'utente da testare.

Test eseguiti (ognuno indipendente, con esito classificato):
  0. LOGIN      token per api://workiq.svc.cloud.microsoft (scope/permessi nel token)
  1. LICENZE    /me/licenseDetails su Graph: l'utente ha o no una licenza Copilot?
  2. REST       POST /rest/conversations + /chat  (Chat API, risposta di Copilot)
  3. A2A        SendMessage su /a2a/
  4. MCP-META   tools/list + search_paths  (tool di metadati, di norma non fatturati)
  5. MCP-DATA   fetch /me/events  (tool di dati: qui si vede il blocco "not entitled")
  6. MCP-ASK    ask  (domanda in linguaggio naturale a Copilot via MCP)

ATTENZIONE: i test 2, 3, 5, 6 consumano Copilot Credits sulla billing policy.

Funziona su QUALSIASI tenant: di default l'autorita' e' 'organizations', quindi il tenant
e' quello dell'utente che fa login. Serve solo un'app Entra (client ID) valida in quel tenant:
  - creata nel tenant con setup_tenant.ps1 / setup_tenant.sh, oppure
  - un'app multi-tenant gia' esistente, consentita dall'admin del tenant (--consent-url).

Uso:
  python workiq_tester.py                                           # ricerca interattiva (mail, OneDrive, SharePoint)
  python workiq_tester.py --chat                                    # chat libera con Copilot
  python workiq_tester.py --tests licenze,rest,a2a,mcp-meta,mcp-data,mcp-ask   # batteria completa
  python workiq_tester.py --client-id <app-id>                      # tenant dell'utente
  python workiq_tester.py --client-id <app-id> --tenant contoso.com --save-config
  python workiq_tester.py --client-id <app-id> --tenant <tenant> --consent-url
  python workiq_tester.py --tests rest,mcp-data --prompt "Che riunioni ho domani?"
"""
import argparse
import base64
import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import os

# Override solo per test locali con un server finto; in uso reale lasciare i default.
WORKIQ = os.environ.get("WORKIQ_BASE", "https://workiq.svc.cloud.microsoft")
LOGIN = os.environ.get("LOGIN_BASE", "https://login.microsoftonline.com")
GRAPH = os.environ.get("GRAPH_BASE", "https://graph.microsoft.com")
WORKIQ_SCOPE = "api://workiq.svc.cloud.microsoft/.default"
GRAPH_SCOPE = "https://graph.microsoft.com/User.Read"
ALL_TESTS = ["licenze", "rest", "a2a", "mcp-meta", "mcp-data", "mcp-ask"]

# Parole chiave che indicano un blocco di licenza / billing policy
ENTITLEMENT_HINTS = ["not entitled", "entitlement", "billing", "license", "licence",
                     "credit", "payg", "pay-as-you-go", "quota", "budget"]


# --------------------------------------------------------------------------- HTTP
def http(method, url, token=None, body=None, headers=None, form=None, timeout=180):
    h = {"User-Agent": "workiq-tester/1.0"}
    if headers:
        h.update(headers)
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, dict(r.headers), raw, time.time() - t0
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        return e.code, dict(e.headers), raw, time.time() - t0
    except Exception as e:  # rete, timeout, DNS
        return 0, {}, f"{type(e).__name__}: {e}", time.time() - t0


def parse_body(raw):
    """JSON normale oppure Server-Sent Events (MCP streamable HTTP)."""
    try:
        return json.loads(raw)
    except Exception:
        pass
    last = None
    for line in raw.splitlines():
        if line.startswith("data:"):
            try:
                last = json.loads(line[5:].strip())
            except Exception:
                continue
    return last if last is not None else raw


def jwt_claims(token):
    try:
        p = token.split(".")[1]
        p += "=" * (-len(p) % 4)
        return json.loads(base64.urlsafe_b64decode(p))
    except Exception:
        return {}


# --------------------------------------------------------------------------- AUTH
# Errori Entra piu' comuni quando si prova su un tenant "nuovo" -> cosa fare
AADSTS_HINTS = {
    "AADSTS700016": "L'app non esiste in questo tenant. Se e' multi-tenant, un admin del tenant deve dare il "
                    "consenso (usa --consent-url); altrimenti crea l'app nel tenant con setup_tenant.ps1/.sh.",
    "AADSTS65001": "Manca il consenso admin per l'app in questo tenant: usa --consent-url o 'Grant admin consent'.",
    "AADSTS650052": "Nel tenant manca il service principal di Work IQ: "
                    "az ad sp create --id fdcc1f02-fc51-4226-8753-f668596af7f7 (Global Admin).",
    "AADSTS500011": "La risorsa Work IQ non e' registrata nel tenant: "
                    "az ad sp create --id fdcc1f02-fc51-4226-8753-f668596af7f7 (Global Admin).",
    "AADSTS7000218": "Sull'app va abilitato 'Allow public client flows = Yes' (serve per il device code).",
    "AADSTS50020": "L'utente non appartiene al tenant indicato: usa --tenant organizations o il tenant giusto.",
    "AADSTS90002": "Tenant non trovato: controlla --tenant (ID o dominio).",
    "AADSTS50076": "Il tenant richiede MFA/Conditional Access: completa l'MFA nel browser e riprova.",
    "AADSTS53003": "Bloccato da Conditional Access del tenant (device code o app non consentiti).",
}


def login_error(prefix, payload):
    desc = payload.get("error_description", "") if isinstance(payload, dict) else str(payload)
    code = next((k for k in AADSTS_HINTS if k in desc), None)
    msg = f"[{prefix}] {desc[:600]}"
    if code:
        msg += f"\n\n>>> COSA FARE: {AADSTS_HINTS[code]}"
    return msg


def consent_url(tenant, client_id):
    return (f"https://login.microsoftonline.com/{tenant}/v2.0/adminconsent?client_id={client_id}"
            f"&scope={urllib.parse.quote(WORKIQ_SCOPE + ' https://graph.microsoft.com/User.Read')}"
            f"&redirect_uri={urllib.parse.quote('https://login.microsoftonline.com/common/oauth2/nativeclient')}")


def device_code_login(tenant, client_id, scope):
    base = f"{LOGIN}/{tenant}/oauth2/v2.0"
    st, _, raw, _ = http("POST", f"{base}/devicecode",
                         form={"client_id": client_id, "scope": f"{scope} offline_access openid profile"})
    j = parse_body(raw)
    if st != 200:
        sys.exit(login_error("LOGIN device code", j))
    print("\n" + "=" * 72)
    print(j.get("message"))
    print("Entra con l'UTENTE DA TESTARE (quello senza licenza Copilot).")
    print("=" * 72 + "\n")
    interval = int(j.get("interval", 5))
    deadline = time.time() + int(j.get("expires_in", 900))
    while time.time() < deadline:
        time.sleep(interval)
        st, _, raw, _ = http("POST", f"{base}/token", form={
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "client_id": client_id, "device_code": j["device_code"]})
        t = parse_body(raw)
        if st == 200:
            return t
        err = t.get("error") if isinstance(t, dict) else None
        if err == "authorization_pending":
            continue
        if err == "slow_down":
            interval += 5
            continue
        sys.exit(login_error("LOGIN token", t))
    sys.exit("[LOGIN] Device code scaduto.")


def refresh_for(tenant, client_id, refresh_token, scope):
    st, _, raw, _ = http("POST", f"{LOGIN}/{tenant}/oauth2/v2.0/token", form={
        "grant_type": "refresh_token", "client_id": client_id,
        "refresh_token": refresh_token, "scope": f"{scope} offline_access"})
    return st, parse_body(raw)


# --------------------------------------------------------------------------- RESULT
class Result:
    def __init__(self, name):
        self.name, self.status, self.http, self.detail, self.secs, self.sample = name, "SKIP", None, "", 0.0, None

    def set(self, status, http_code=None, detail="", secs=0.0, sample=None):
        self.status, self.http, self.detail, self.secs, self.sample = status, http_code, detail, secs, sample
        return self


def classify(code, payload_text):
    low = (payload_text or "").lower()
    if code == 0:
        return "ERRORE-RETE"
    if any(k in low for k in ENTITLEMENT_HINTS) and (code in (401, 402, 403, 429) or "not entitled" in low):
        return "BLOCCATO-LICENZA/BILLING"
    if code == 401:
        return "NON-AUTORIZZATO (token/consenso)"
    if code == 403:
        return "VIETATO (permessi/policy)"
    if code == 429:
        return "THROTTLING/QUOTA"
    if 200 <= code < 300:
        return "OK"
    return f"ERRORE-{code}"


def short(x, n=400):
    s = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + "…"


# --------------------------------------------------------------------------- TESTS
def t_licenze(ctx):
    r = Result("LICENZE (Graph /me/licenseDetails)")
    st, tok = refresh_for(ctx["tenant"], ctx["client_id"], ctx["rt"], GRAPH_SCOPE)
    if st != 200:
        return r.set("NON-VERIFICATO", st, "Token Graph non ottenuto (aggiungi permesso delegato Graph User.Read "
                     f"all'app): {short(tok.get('error_description', tok) if isinstance(tok, dict) else tok, 200)}")
    st, _, raw, secs = http("GET", f"{GRAPH}/v1.0/me/licenseDetails"
                            "?$select=skuPartNumber,servicePlans", tok["access_token"])
    j = parse_body(raw)
    if st != 200:
        return r.set(classify(st, raw), st, short(raw), secs)
    skus = [l.get("skuPartNumber") for l in j.get("value", [])]
    copilot = sorted({p.get("servicePlanName") for l in j.get("value", []) for p in l.get("servicePlans", [])
                      if "COPILOT" in (p.get("servicePlanName") or "").upper()
                      and p.get("provisioningStatus") == "Success"})
    copilot_sku = [s for s in skus if "COPILOT" in (s or "").upper()]
    has = bool(copilot_sku) or any(p.startswith("M365_COPILOT") for p in copilot)
    ctx["has_copilot"] = has
    detail = (f"SKU: {', '.join(skus) or '-'} | piani 'COPILOT' attivi: {', '.join(copilot) or 'nessuno'} | "
              f"=> licenza M365 Copilot: {'SI (il test NON e PAYG-only!)' if has else 'NO (ok per il test PAYG)'}")
    return r.set("OK", st, detail, secs)


def t_rest(ctx):
    r = Result("REST Chat API (/rest/conversations)")
    st, _, raw, s1 = http("POST", f"{WORKIQ}/rest/conversations", ctx["tok"], body={})
    if st not in (200, 201):
        return r.set(classify(st, raw), st, "create conversation: " + short(raw), s1)
    conv = parse_body(raw).get("id")
    st, _, raw, s2 = http("POST", f"{WORKIQ}/rest/conversations/{conv}/chat", ctx["tok"], body={
        "message": {"text": ctx["prompt"]}, "locationHint": {"timeZone": ctx["tz"]}})
    if st != 200:
        return r.set(classify(st, raw), st, f"chat (conv {conv}): " + short(raw), s1 + s2)
    msgs = parse_body(raw).get("messages", [])
    answer = msgs[-1].get("text", "") if msgs else ""
    return r.set("OK", st, "Risposta: " + short(answer, 600), s1 + s2, answer)


def t_a2a(ctx):
    r = Result("A2A SendMessage (/a2a/)")
    body = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "SendMessage", "params": {"message": {
        "role": "ROLE_USER", "messageId": str(uuid.uuid4()), "parts": [{"text": ctx["prompt"]}],
        "metadata": {"Location": {"timeZone": ctx["tz"], "timeZoneOffset": ctx["tz_offset"]}}}}}
    st, _, raw, secs = http("POST", f"{WORKIQ}/a2a/", ctx["tok"], body=body, headers={"A2A-Version": "1.0"})
    j = parse_body(raw)
    if st != 200:
        return r.set(classify(st, raw), st, short(raw), secs)
    if isinstance(j, dict) and j.get("error"):
        return r.set(classify(403, json.dumps(j["error"])) if "entitle" in json.dumps(j["error"]).lower()
                     else "ERRORE-JSONRPC", st, short(j["error"]), secs)
    task = (j.get("result") or {}).get("task") or j.get("result") or {}
    state = (task.get("status") or {}).get("state")
    texts = [p.get("text", "") for a in task.get("artifacts", []) for p in a.get("parts", [])]
    if not texts:  # alcuni stati restituiscono il messaggio nello status
        texts = [p.get("text", "") for p in ((task.get("status") or {}).get("message") or {}).get("parts", [])]
    ans = "\n".join(t for t in texts if t)
    ok = state in (None, "TASK_STATE_COMPLETED", "completed")
    return r.set("OK" if ok else classify(403, ans) if "entitle" in ans.lower() else f"STATO-{state}",
                 st, f"state={state} | " + short(ans, 600), secs, ans)


class Mcp:
    def __init__(self, ctx):
        self.ctx, self.sid, self.tools = ctx, None, {}

    def call(self, method, params=None, notify=False):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            body["id"] = str(uuid.uuid4())
        h = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        st, hdr, raw, secs = http("POST", f"{WORKIQ}/mcp", self.ctx["tok"], body=body, headers=h)
        for k, v in hdr.items():
            if k.lower() == "mcp-session-id":
                self.sid = v
        return st, parse_body(raw), raw, secs

    def init(self):
        if self.tools:
            return 200, None, ""
        st, j, raw, _ = self.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                 "clientInfo": {"name": "workiq-tester", "version": "1.0"}})
        if st != 200 or not isinstance(j, dict) or "result" not in j:
            return st, j, raw
        self.call("notifications/initialized", notify=True)
        st, j, raw, _ = self.call("tools/list")
        if st == 200 and isinstance(j, dict):
            self.tools = {t["name"]: t for t in (j.get("result") or {}).get("tools", [])}
        return st, j, raw

    def tool(self, name, args):
        st, j, raw, secs = self.call("tools/call", {"name": name, "arguments": args})
        if st != 200:
            return classify(st, raw), st, short(raw), secs, None
        if isinstance(j, dict) and j.get("error"):
            e = json.dumps(j["error"], ensure_ascii=False)
            return (classify(403, e) if "entitle" in e.lower() else "ERRORE-JSONRPC"), st, short(e), secs, None
        res = (j or {}).get("result", {}) if isinstance(j, dict) else {}
        text = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        payload = res.get("structuredContent") or text
        if res.get("isError"):
            return (classify(403, text) if any(k in text.lower() for k in ENTITLEMENT_HINTS)
                    else "ERRORE-TOOL"), st, short(text, 600), secs, None
        return "OK", st, short(payload, 600), secs, payload


def mcp_ready(ctx, r):
    m = ctx.setdefault("mcp", Mcp(ctx))
    st, j, raw = m.init()
    if not m.tools:
        r.set(classify(st, raw), st, "initialize/tools/list: " + short(raw))
        return None
    return m


def t_mcp_meta(ctx):
    r = Result("MCP metadati (tools/list + search_paths)")
    m = mcp_ready(ctx, r)
    if not m:
        return r
    names = ", ".join(sorted(m.tools))
    if "search_paths" not in m.tools:
        return r.set("OK", 200, f"tools: {names} (search_paths assente)")
    s, code, det, secs, _ = m.tool("search_paths", first_string_arg(m.tools["search_paths"], "calendar events"))
    return r.set(s, code, f"tools: {names} | search_paths: {det}", secs)


def t_mcp_data(ctx):
    r = Result("MCP dati (fetch /me/events)")
    m = mcp_ready(ctx, r)
    if not m:
        return r
    path = "/me/events?$select=subject,start,end&$top=3"
    s, code, det, secs, payload = m.tool("fetch", {"entityUrls": [path],
                                                   "query": "list my next calendar events"})
    # il tool puo' rispondere 200 ma con statusCode interno di errore
    if s == "OK" and isinstance(payload, dict):
        inner = (payload.get("results") or [{}])[0].get("statusCode")
        if inner and inner >= 400:
            s = classify(inner, json.dumps(payload))
    return r.set(s, code, f"{path} -> {det}", secs, payload)


def t_mcp_ask(ctx):
    r = Result("MCP ask (Copilot)")
    m = mcp_ready(ctx, r)
    if not m:
        return r
    if "ask" not in m.tools:
        return r.set("SKIP", None, "tool 'ask' non esposto per questo utente/tenant")
    s, code, det, secs, payload = m.tool("ask", first_string_arg(m.tools["ask"], ctx["prompt"]))
    return r.set(s, code, det, secs, payload)


def first_string_arg(tool, value):
    """Costruisce gli argomenti leggendo lo schema del tool (resiste a rinomine dei parametri)."""
    sch = tool.get("inputSchema") or {}
    props = sch.get("properties") or {}
    req = sch.get("required") or list(props)
    for k in req + list(props):
        t = props.get(k, {}).get("type")
        if t == "string":
            return {k: value}
        if t == "array":
            return {k: [value]}
    return {"query": value}


# --------------------------------------------------------------------------- ONEDRIVE
def _name_hit(name, blob):
    """Il nome del file (con o senza estensione) compare nel risultato?"""
    low = json.dumps(blob, ensure_ascii=False).lower() if not isinstance(blob, str) else blob.lower()
    base = name.lower()
    stem = base.rsplit(".", 1)[0] if "." in base else base
    return base in low or stem in low or urllib.parse.quote(stem).lower() in low


def t_onedrive(ctx):
    """Cerca un documento specifico nel OneDrive dell'utente con 3 metodi Work IQ diversi."""
    name = ctx["file"]
    r = Result(f"OneDrive: cerca '{name}'")
    m = mcp_ready(ctx, r)
    if not m:
        return r
    lines, found_by, statuses, secs_tot = [], [], [], 0.0

    # A) ricerca per nome sul drive (Graph via Work IQ): fetch, poi call_function come ripiego
    q = urllib.parse.quote(name.replace("'", "''"), safe="")
    path = f"/me/drive/root/search(q='{q}')?$select=name,webUrl,lastModifiedDateTime,size&$top=10"
    s, code, det, secs, payload = m.tool("fetch", {"entityUrls": [path], "query": f"find file {name}"})
    if s == "OK" and isinstance(payload, dict):
        inner = (payload.get("results") or [{}])[0]
        if (inner.get("statusCode") or 200) >= 400:
            s = classify(inner["statusCode"], json.dumps(inner))
    if s != "OK" and "call_function" in m.tools:
        s2, code2, det2, secs2, payload2 = m.tool("call_function", {"functionUrl": path})
        secs += secs2
        if s2 == "OK":
            s, det, payload = s2, det2, payload2
    secs_tot += secs
    statuses.append(s)
    items = []
    if s == "OK":
        data = payload.get("data") if isinstance(payload, dict) else None
        if data is None and isinstance(payload, dict):
            data = (payload.get("results") or [{}])[0].get("data")
        items = (data or {}).get("value", []) if isinstance(data, dict) else []
        names = [f"{i.get('name')} ({i.get('webUrl', '')})" for i in items[:5]]
        hit = _name_hit(name, items)
        if hit:
            found_by.append("ricerca per nome")
        lines.append(f"[A ricerca per nome] {'TROVATO' if hit else 'non trovato'} - {len(items)} risultati: "
                     + ("; ".join(names) or "-"))
    else:
        lines.append(f"[A ricerca per nome] {s}: {det}")

    # B) retrieve (preview): ricerca semantica limitata a OneDrive/SharePoint
    if "retrieve" in m.tools:
        args = {"query": name, "capabilities": [{"name": "OneDriveAndSharePoint"}]}
        s, code, det, secs, payload = m.tool("retrieve", args)
        if s.startswith("ERRORE"):  # schema capabilities diverso: riprovo senza filtro
            s, code, det, secs2, payload = m.tool("retrieve", {"query": name})
            secs += secs2
        secs_tot += secs
        statuses.append(s)
        if s == "OK":
            res = payload.get("application/vnd.ms-workiq.retrieval", payload) if isinstance(payload, dict) else payload
            results = res.get("results", []) if isinstance(res, dict) else []
            hit = _name_hit(name, results) if results else _name_hit(name, payload)
            if hit:
                found_by.append("retrieve")
            lines.append(f"[B retrieve] {'TROVATO' if hit else 'non trovato'} - {len(results)} risultati")
        else:
            lines.append(f"[B retrieve] {s}: {det}")
    else:
        lines.append("[B retrieve] tool non esposto")

    # C) ask: domanda a Copilot in linguaggio naturale
    if "ask" in m.tools:
        s, code, det, secs, payload = m.tool("ask", {
            "question": f"Trova nel mio OneDrive il documento '{name}' e dammi nome esatto, link e data di modifica.",
            "timeZone": ctx["tz"]})
        secs_tot += secs
        statuses.append(s)
        if s == "OK":
            hit = _name_hit(name, payload)
            if hit:
                found_by.append("ask")
            lines.append(f"[C ask] {'TROVATO' if hit else 'non trovato'} - {short(payload, 400)}")
        else:
            lines.append(f"[C ask] {s}: {det}")

    detail = "\n    ".join(lines)
    if found_by:
        return r.set("OK", 200, f"TROVATO con: {', '.join(found_by)}\n    {detail}", secs_tot)
    blocked = [x for x in statuses if x.startswith("BLOCCATO")]
    if blocked:
        return r.set(blocked[0], None, detail, secs_tot)
    if "OK" in statuses:
        return r.set("NON-TROVATO", 200, "Work IQ risponde ma il file non compare (nome esatto? file "
                     "indicizzato? appena caricato?)\n    " + detail, secs_tot)
    return r.set(statuses[0] if statuses else "ERRORE", None, detail, secs_tot)


# --------------------------------------------------------------------------- PAROLA VIA COPILOT
def _rest_ask(ctx, question):
    """Chat API REST: crea conversazione + messaggio. Ritorna (stato, http, testo, n_citazioni, secondi)."""
    st, _, raw, s1 = http("POST", f"{WORKIQ}/rest/conversations", ctx["tok"], body={})
    if st not in (200, 201):
        return classify(st, raw), st, short(raw), 0, s1
    conv = parse_body(raw).get("id")
    st, _, raw, s2 = http("POST", f"{WORKIQ}/rest/conversations/{conv}/chat", ctx["tok"], body={
        "message": {"text": question}, "locationHint": {"timeZone": ctx["tz"]}})
    if st != 200:
        return classify(st, raw), st, short(raw), 0, s1 + s2
    msgs = parse_body(raw).get("messages", [])
    last = msgs[-1] if msgs else {}
    return "OK", st, last.get("text", ""), len(last.get("attributions") or []), s1 + s2


def _mcp_ask(ctx, question):
    r = Result("tmp")
    m = mcp_ready(ctx, r)
    if not m:
        return r.status, r.http, r.detail, r.secs
    if "ask" not in m.tools:
        return "SKIP", None, "tool 'ask' non esposto", 0.0
    s, code, det, secs, p = m.tool("ask", {"question": question, "timeZone": ctx["tz"]})
    if s != "OK":
        return s, code, det, secs
    text = p if isinstance(p, str) else json.dumps(p, ensure_ascii=False)
    try:
        text = json.loads(text).get("response", text)
    except Exception:
        pass
    return s, code, text, secs


NOT_FOUND_HINTS = ["non ho trovato", "nessun", "non risulta", "non compare", "couldn't find", "could not find",
                   "no results", "not find", "didn't find", "non trovo"]


def t_search(ctx):
    """Chiede a Copilot (Work IQ) dove compare una parola: nessuna API di ricerca, solo domanda in linguaggio naturale."""
    word, sources, site = ctx["search"], ctx["sources"], ctx["site"]
    where = {"mail": "nelle mie mail", "file": "nei file del mio OneDrive",
             "sharepoint": f"nel sito SharePoint {site}" if site else "nei siti SharePoint a cui ho accesso"}
    question = (f"Cerca la parola \"{word}\" " + ", ".join(where[s] for s in sources) +
                ". Per ogni elemento in cui compare indica il tipo (mail/file/pagina), il titolo o l'oggetto, "
                "il link e una breve frase in cui compare la parola. Se non la trovi da nessuna parte, "
                "rispondi esattamente: NON TROVATO.")
    r = Result(f"Copilot: dove compare '{word}' ({','.join(sources)})")
    lines, statuses, secs_tot, found = [f"Domanda: {question}"], [], 0.0, []
    for label, fn in (("REST Chat API", lambda: _rest_ask(ctx, question)),
                      ("MCP ask", lambda: (lambda x: (x[0], x[1], x[2], None, x[3]))(_mcp_ask(ctx, question)))):
        s, code, text, cites, secs = fn()
        secs_tot += secs
        statuses.append(s)
        if s == "OK":
            low = text.lower()
            nf = "non trovato" in low or any(h in low for h in NOT_FOUND_HINTS) and word.lower() not in low
            if not nf and word.lower() in low:
                found.append(label)
            extra = f", citazioni: {cites}" if cites is not None else ""
            lines.append(f"[{label}] {'TROVATO' if label in found else 'non trovato'}{extra}\n      "
                         + short(text, 1500).replace("\n", "\n      "))
        else:
            lines.append(f"[{label}] {s}: {text}")
    detail = "\n    ".join(lines)
    if found:
        return r.set("OK", 200, f"TROVATO (risposta di Copilot via {', '.join(found)})\n    {detail}", secs_tot)
    blocked = [x for x in statuses if x.startswith("BLOCCATO")]
    if blocked:
        return r.set(blocked[0], None, detail, secs_tot)
    if "OK" in statuses:
        return r.set("NON-TROVATO", 200, "Copilot risponde ma dice di non trovare la parola\n    " + detail, secs_tot)
    return r.set(statuses[0] if statuses else "ERRORE", None, detail, secs_tot)


# --------------------------------------------------------------------------- CHAT INTERATTIVA
def _print_answer(text, attributions):
    print("\nCopilot> " + (text or "(risposta vuota)").replace("\n", "\n         "))
    links = []
    for a in attributions or []:
        url = a.get("seeMoreWebUrl") or a.get("url") or ""
        name = a.get("providerDisplayName") or a.get("attributionSource") or ""
        if url and url not in [l[1] for l in links]:
            links.append((name, url))
    if links:
        print("\n         Fonti:")
        for i, (n, u) in enumerate(links, 1):
            print(f"         [{i}] {n + ' - ' if n else ''}{u}")


def chat_loop(ctx, via):
    """Chat come in Copilot: domande libere, conversazione multi-turno, risposte con le fonti."""
    print("\n" + "=" * 72)
    print(f"CHAT CON COPILOT (Work IQ, canale {via.upper()}) come {ctx['user']}")
    print("Scrivi la domanda e premi Invio.  /nuova = nuova conversazione   /esci = termina")
    print("Ogni domanda consuma Copilot Credits.")
    print("=" * 72)
    conv, log = None, []
    while True:
        try:
            q = input("\nTu> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not q:
            continue
        if q.lower() in ("/esci", "/exit", "/quit"):
            break
        if q.lower() == "/nuova":
            conv = None
            print("(nuova conversazione)")
            continue
        t0 = time.time()
        if via == "rest":
            if not conv:
                st, _, raw, _ = http("POST", f"{WORKIQ}/rest/conversations", ctx["tok"], body={})
                if st not in (200, 201):
                    print(f"[{classify(st, raw)}] http={st} {short(raw)}")
                    log.append({"q": q, "status": classify(st, raw), "error": short(raw)})
                    continue
                conv = parse_body(raw).get("id")
            st, _, raw, _ = http("POST", f"{WORKIQ}/rest/conversations/{conv}/chat", ctx["tok"], body={
                "message": {"text": q}, "locationHint": {"timeZone": ctx["tz"]}})
            if st != 200:
                print(f"[{classify(st, raw)}] http={st} {short(raw)}")
                log.append({"q": q, "status": classify(st, raw)})
                continue
            msgs = parse_body(raw).get("messages", [])
            last = msgs[-1] if msgs else {}
            text, attrs = last.get("text", ""), last.get("attributions") or []
        else:  # MCP ask
            r = Result("chat")
            m = mcp_ready(ctx, r)
            if not m:
                print(f"[{r.status}] {r.detail}")
                continue
            args = {"question": q, "timeZone": ctx["tz"]}
            if conv:
                args["conversationId"] = conv
            s, code, det, _, p = m.tool("ask", args)
            if s != "OK":
                print(f"[{s}] {det}")
                log.append({"q": q, "status": s})
                continue
            raw_text = p if isinstance(p, str) else json.dumps(p, ensure_ascii=False)
            try:
                j = json.loads(raw_text)
                text, conv = j.get("response", raw_text), j.get("conversationId") or conv
            except Exception:
                text = raw_text
            attrs = []
        _print_answer(text, attrs)
        print(f"         ({time.time() - t0:.1f}s)")
        log.append({"q": q, "status": "OK", "answer": text,
                    "sources": [a.get("seeMoreWebUrl") for a in attrs if a.get("seeMoreWebUrl")]})
    return log


# --------------------------------------------------------------------------- RICERCA INTERATTIVA (come Copilot)
def _ask_full(ctx, question):
    """REST Chat API, con ripiego su MCP ask. Ritorna (stato, canale, testo, attributions, errore)."""
    st, _, raw, _ = http("POST", f"{WORKIQ}/rest/conversations", ctx["tok"], body={})
    if st in (200, 201):
        conv = parse_body(raw).get("id")
        st, _, raw, _ = http("POST", f"{WORKIQ}/rest/conversations/{conv}/chat", ctx["tok"], body={
            "message": {"text": question}, "locationHint": {"timeZone": ctx["tz"]}})
        if st == 200:
            msgs = parse_body(raw).get("messages", [])
            last = msgs[-1] if msgs else {}
            return "OK", "REST", last.get("text", ""), last.get("attributions") or [], ""
    rest_err = f"REST: {classify(st, raw)} http={st} {short(raw)}"
    s, code, text, _ = _mcp_ask(ctx, question)
    if s == "OK":
        return "OK", "MCP ask", text, [], rest_err
    return s, "-", "", [], rest_err + f"\n  MCP ask: {s} http={code} {text}"


def cerca_loop(ctx):
    print("\n" + "=" * 72)
    print(f"RICERCA CON COPILOT (Work IQ) come {ctx['user']}")
    print("Scrivi una parola: Copilot la cerca in MAIL, DOCUMENTI PERSONALI (OneDrive) e SITI SHAREPOINT")
    print("e ti mostra cosa legge con il riferimento del file. INVIO vuoto = esci.  Ogni domanda consuma crediti.")
    print("=" * 72)
    log = []
    while True:
        try:
            word = input("\nParola da cercare> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not word:
            break
        q = (f"Cerca \"{word}\" nelle mie mail, nei miei documenti personali su OneDrive e nei siti SharePoint "
             "a cui ho accesso. Elenca i risultati divisi in tre sezioni: MAIL, DOCUMENTI ONEDRIVE, SHAREPOINT. "
             "Per ogni risultato indica: titolo del file o oggetto della mail, mittente o autore, data, "
             f"il link/percorso del file e il testo esatto in cui compare \"{word}\" (una o due frasi). "
             "Se una sezione non ha risultati scrivi 'nessun risultato'.")
        print("  ...chiedo a Copilot, attendi (anche 30-60 secondi)...", flush=True)
        t0 = time.time()
        try:
            s, via, text, attrs, err = _ask_full(ctx, q)
        except Exception as e:
            s, via, text, attrs, err = "ERRORE-SCRIPT", "-", "", [], f"{type(e).__name__}: {e}"
        if s == "OK":
            print(f"\n[OK via {via}, {time.time() - t0:.1f}s]")
            _print_answer(text, attrs)
            if not attrs:
                print("\n         (nessuna fonte strutturata restituita: i riferimenti sono nel testo sopra)")
        else:
            print(f"\n[{s}]\n  {err}")
            if s.startswith("BLOCCATO"):
                print("  -> Work IQ blocca per licenza/billing: verifica billing policy PAYG, utente nel gruppo, "
                      "propagazione (~2h).")
        log.append({"parola": word, "status": s, "via": via, "answer": text, "error": err,
                    "sources": [a.get("seeMoreWebUrl") for a in attrs if a.get("seeMoreWebUrl")]})
        try:
            input("\n--- Premi INVIO per fare un'altra ricerca ---")
        except (EOFError, KeyboardInterrupt):
            break
    return log


HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(HERE, "workiq_tester.config.json")


def load_config():
    try:
        # utf-8-sig: Windows PowerShell 5.1 (Set-Content -Encoding UTF8) scrive il BOM
        with open(CONFIG_FILE, encoding="utf-8-sig") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"ATTENZIONE: {CONFIG_FILE} non leggibile ({e}); uso solo i parametri da riga di comando.")
        return {}


TESTS = {"licenze": t_licenze, "rest": t_rest, "a2a": t_a2a,
         "mcp-meta": t_mcp_meta, "mcp-data": t_mcp_data, "mcp-ask": t_mcp_ask, "onedrive": t_onedrive,
         "search": t_search}


# --------------------------------------------------------------------------- MAIN
def main():
    cfg = load_config()
    ap = argparse.ArgumentParser(description="Tester Work IQ API per utenti PAYG senza licenza Copilot "
                                             "(funziona su qualsiasi tenant)")
    ap.add_argument("--tenant", default=os.environ.get("WORKIQ_TENANT") or cfg.get("tenant") or "organizations",
                    help="Tenant ID o dominio. Default 'organizations': il tenant e' quello dell'utente che fa login")
    ap.add_argument("--client-id", default=os.environ.get("WORKIQ_CLIENT_ID") or cfg.get("client_id"),
                    help="Application (client) ID dell'app Entra (o env WORKIQ_CLIENT_ID, o workiq_tester.config.json)")
    ap.add_argument("--consent-url", action="store_true",
                    help="Stampa il link di consenso admin per --tenant (app multi-tenant) ed esce")
    ap.add_argument("--save-config", action="store_true",
                    help="Salva --tenant/--client-id in workiq_tester.config.json per i lanci successivi")
    ap.add_argument("--file", help="Nome (anche parziale) di un documento nel OneDrive dell'utente da cercare. "
                                   "Da solo esegue: licenze, mcp-meta, onedrive")
    ap.add_argument("--parola", "--search", dest="search",
                    help="Parola/frase da far trovare a COPILOT dentro mail, file e SharePoint (solo domanda in "
                         "linguaggio naturale, nessuna API di ricerca). Da sola esegue: licenze, search")
    ap.add_argument("--sources", default="mail,file,sharepoint",
                    help="Dove chiedere a Copilot di cercare: mail,file,sharepoint (default tutti)")
    ap.add_argument("--site", help="URL di un sito SharePoint a cui limitare la ricerca "
                                   "(es. https://contoso.sharepoint.com/sites/Vendite)")
    ap.add_argument("--chat", nargs="?", const="rest", choices=["rest", "mcp"],
                    help="Chat interattiva con Copilot come l'utente di test (come in Copilot Chat). "
                         "Default canale REST; '--chat mcp' usa il tool ask")
    ap.add_argument("--tests", default=None,
                    help=f"Elenco separato da virgole. Default: {','.join(ALL_TESTS)}")
    ap.add_argument("--prompt", default="Quali riunioni ho in calendario oggi e domani?",
                    help="Domanda per i test REST / A2A / ask")
    ap.add_argument("--tz", default="Europe/Rome")
    ap.add_argument("--report", default=os.path.join(HERE, "workiq_test_report.json"))
    ap.add_argument("--cerca", action="store_true",
                    help="Modalita' interattiva: chiede una parola e la fa cercare a Copilot in mail, documenti personali e SharePoint, mostrando cosa legge e il riferimento dei file (default se lanci senza parametri)")
    ap.add_argument("--no-pausa", action="store_true", help="Non attendere INVIO prima di chiudere")
    a = ap.parse_args()
    if len(sys.argv) == 1:
        a.cerca = True

    if not a.client_id:
        sys.exit("Manca il client ID dell'app Entra.\n"
                 "  - Tenant di prova con app propria: esegui setup_tenant.ps1 (o .sh) come admin di quel tenant\n"
                 "  - App multi-tenant gia' esistente: passa --client-id <id> e, se serve, --consent-url\n"
                 "Poi: python workiq_tester.py --client-id <id> [--tenant <tenant>]")
    if a.save_config:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"tenant": a.tenant, "client_id": a.client_id}, f, indent=2)
        print(f"Configurazione salvata in {CONFIG_FILE}")
    if a.consent_url:
        if a.tenant in ("organizations", "common"):
            sys.exit("Per il link di consenso indica il tenant di destinazione: --tenant <id o dominio>")
        print("Apri questo link con un admin (Global Admin / Cloud App Admin) del tenant di destinazione:\n")
        print(consent_url(a.tenant, a.client_id))
        print("\nNota: prima il tenant deve avere il service principal Work IQ "
              "(az ad sp create --id fdcc1f02-fc51-4226-8753-f668596af7f7).")
        return

    if a.tests is None:
        extra = (["onedrive"] if a.file else []) + (["search"] if a.search else [])
        a.tests = ",".join(["licenze"] + (["mcp-meta"] if a.file else []) + extra) if extra else ",".join(ALL_TESTS)
    tests = [t.strip().lower() for t in a.tests.split(",") if t.strip()]
    if "onedrive" in tests and not a.file:
        sys.exit('Il test onedrive richiede --file "nome del documento"')
    if "search" in tests and not a.search:
        sys.exit('Il test search richiede --parola "parola"')
    sources = [s.strip().lower() for s in a.sources.split(",") if s.strip()]
    if any(s not in ("mail", "file", "sharepoint") for s in sources):
        sys.exit("--sources accetta solo: mail, file, sharepoint")
    bad = [t for t in tests if t not in TESTS]
    if bad:
        sys.exit(f"Test sconosciuti: {bad}. Validi: {ALL_TESTS}")

    tok = device_code_login(a.tenant, a.client_id, WORKIQ_SCOPE)
    c = jwt_claims(tok["access_token"])
    offset = -int(round((dt.datetime.now().astimezone().utcoffset().total_seconds()) / 60))
    # con 'organizations' il tenant reale e' quello dell'utente: lo prendo dal token
    ctx = {"tenant": c.get("tid") or a.tenant, "client_id": a.client_id, "tok": tok["access_token"],
           "rt": tok.get("refresh_token"), "prompt": a.prompt, "tz": a.tz, "tz_offset": offset, "file": a.file,
           "search": a.search, "sources": sources, "site": a.site}

    print(f"[LOGIN] OK  utente={c.get('upn') or c.get('preferred_username')}  tenant={c.get('tid')}  "
          f"aud={c.get('aud')}")
    print(f"        scp={c.get('scp')}  tid={c.get('tid')}")
    if not c.get("scp"):
        print("        ATTENZIONE: nessuno scope Work IQ nel token -> manca il consenso admin sull'app.")

    if a.cerca:
        ctx["user"] = c.get("upn") or c.get("preferred_username")
        lic = t_licenze(ctx) if ctx["rt"] else Result("LICENZE").set("NON-VERIFICATO")
        print(f"\n[LICENZE] {lic.status}  {lic.detail}")
        log = cerca_loop(ctx)
        with open(a.report, "w", encoding="utf-8") as f:
            json.dump({"timestamp": dt.datetime.now().astimezone().isoformat(), "user": ctx["user"],
                       "tenant": c.get("tid"), "has_copilot_license": ctx.get("has_copilot"),
                       "ricerche": log}, f, ensure_ascii=False, indent=2)
        print(f"\nRicerche salvate in {a.report}")
        return

    if a.chat:
        ctx["user"] = c.get("upn") or c.get("preferred_username")
        lic = t_licenze(ctx) if ctx["rt"] else Result("LICENZE").set("NON-VERIFICATO")
        print(f"\n[LICENZE] {lic.status}  {lic.detail}")
        log = chat_loop(ctx, a.chat)
        with open(a.report, "w", encoding="utf-8") as f:
            json.dump({"timestamp": dt.datetime.now().astimezone().isoformat(), "user": ctx["user"],
                       "tenant": c.get("tid"), "has_copilot_license": ctx.get("has_copilot"),
                       "channel": a.chat, "chat": log}, f, ensure_ascii=False, indent=2)
        print(f"\nConversazione salvata in {a.report}")
        return

    results = []
    for name in tests:
        if name == "licenze" and not ctx["rt"]:
            results.append(Result("LICENZE").set("NON-VERIFICATO", None, "nessun refresh token"))
            continue
        print(f"\n>>> {name} ...", flush=True)
        try:
            r = TESTS[name](ctx)
        except Exception as e:
            r = Result(name).set("ERRORE-SCRIPT", None, f"{type(e).__name__}: {e}")
        results.append(r)
        print(f"    [{r.status}] http={r.http} {r.secs:.1f}s\n    {r.detail}")

    # ---- riepilogo
    print("\n" + "=" * 72 + "\nRIEPILOGO\n" + "=" * 72)
    w = max(len(r.name) for r in results)
    for r in results:
        print(f"{r.name.ljust(w)}  {r.status:<28} http={r.http}")

    data_ok = [r for r in results if r.status in ("OK", "NON-TROVATO") and not r.name.startswith(("LICENZE", "MCP metadati"))]
    blocked = [r for r in results if r.status.startswith("BLOCCATO")]
    print("\nCONCLUSIONE:")
    if ctx.get("has_copilot"):
        print("  L'utente HA una licenza Copilot: il test non dimostra l'accesso PAYG-only. Usa un utente senza licenza.")
    if data_ok:
        print(f"  SI - l'utente interroga Work IQ sui propri dati ({', '.join(r.name for r in data_ok)}).")
    elif blocked:
        print("  NO - Work IQ risponde ma blocca per licenza/billing ("
              f"{', '.join(r.name for r in blocked)}). Verifica policy, gruppo utente, propagazione (~2h).")
    else:
        print("  NON DETERMINATO - nessuna chiamata ai dati e' andata a buon fine; vedi errori sopra.")

    report = {"timestamp": dt.datetime.now().astimezone().isoformat(),
              "user": c.get("upn") or c.get("preferred_username"), "tenant": c.get("tid"),
              "app_id": c.get("appid") or c.get("azp"), "scopes": c.get("scp"),
              "has_copilot_license": ctx.get("has_copilot"), "prompt": a.prompt,
              "results": [{"test": r.name, "status": r.status, "http": r.http, "seconds": round(r.secs, 2),
                           "detail": r.detail} for r in results]}
    with open(a.report, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\nReport (senza token) salvato in {a.report}")


if __name__ == "__main__":
    code = 0
    try:
        main()
    except SystemExit as e:
        if e.code not in (None, 0):
            print(e.code if isinstance(e.code, str) else f"Uscita con codice {e.code}")
            code = 1
    except KeyboardInterrupt:
        print("\nInterrotto.")
    except Exception:
        import traceback
        traceback.print_exc()
        code = 1
    if "--no-pausa" not in sys.argv:
        try:
            input("\nPremi INVIO per chiudere la finestra...")
        except (EOFError, KeyboardInterrupt):
            pass
    sys.exit(code)
