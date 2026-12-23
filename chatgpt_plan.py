"""Local Sign in with ChatGPT and Responses API client used by Scripture app."""
from __future__ import annotations
import base64
import json
import os
from pathlib import Path
import secrets
import shutil
import socketserver
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

AUTH='https://auth.openai.com'
API='https://api.openai.com/v1'
SCOPES='openid profile email offline_access resource.invoke chatgpt.tokens.use.direct'

class ResponseNotCompletedError(RuntimeError):
    def __init__(self,message,partial_text='',response_id=None):
        super().__init__(message)
        self.partial_text=partial_text or ''
        self.response_id=response_id

def response_output_text(response):
    if not isinstance(response,dict):return ''
    parts=[]
    for item in response.get('output',[]) or []:
        if not isinstance(item,dict):continue
        for part in item.get('content',[]) or []:
            if isinstance(part,dict) and part.get('type')=='output_text' and isinstance(part.get('text'),str):
                parts.append(part['text'])
    return ''.join(parts)

def b64u(raw): return base64.urlsafe_b64encode(raw).decode().rstrip('=')
def dec64(value): return base64.urlsafe_b64decode(value+'='*((4-len(value)%4)%4))
def form(fields): return urllib.parse.urlencode(fields).encode()

def http_json(url, *, method='GET', token=None, data=None, stream=False):
    headers={'User-Agent':'DailySoulcraft-Scripture/1.0','Accept':'text/event-stream' if stream else 'application/json'}
    if token: headers['Authorization']='Bearer '+token
    if data is not None: headers['Content-Type']='application/json'
    req=urllib.request.Request(url,data=data,headers=headers,method=method)
    try:
        with urllib.request.urlopen(req,timeout=240) as r:
            if stream:return r
            return json.load(r)
    except urllib.error.HTTPError as e:
        detail=e.read(3000).decode('utf-8','replace')
        raise RuntimeError(f'ChatGPT HTTP {e.code}: {detail}') from e

def form_post(url,fields):
    req=urllib.request.Request(url,data=form(fields),headers={'Content-Type':'application/x-www-form-urlencoded','User-Agent':'DailySoulcraft-Scripture/1.0'})
    try:
        with urllib.request.urlopen(req,timeout=60) as r:return json.load(r)
    except urllib.error.HTTPError as e:raise RuntimeError(f'ChatGPT sign-in HTTP {e.code}: {e.read(1500).decode("utf-8","replace")}') from e

def _der_len(n):
    if n<128:return bytes([n])
    raw=n.to_bytes((n.bit_length()+7)//8,'big');return bytes([128+len(raw)])+raw
def _der(tag,data):return bytes([tag])+_der_len(len(data))+data
def _der_int(raw):
    raw=raw.lstrip(b'\0') or b'\0'
    if raw[0]&128:raw=b'\0'+raw
    return _der(2,raw)

def verify_identity(token,client_id,nonce):
    parts=token.split('.')
    if len(parts)!=3:raise RuntimeError('ChatGPT returned a malformed identity token.')
    header=json.loads(dec64(parts[0]));claims=json.loads(dec64(parts[1]))
    if header.get('alg')!='RS256':raise RuntimeError('Unsupported identity signature algorithm.')
    config=http_json(AUTH+'/.well-known/openid-configuration')
    jwks=http_json(config['jwks_uri'])
    jwk=next((x for x in jwks['keys'] if x.get('kid')==header.get('kid') and x.get('kty')=='RSA'),None)
    if not jwk:raise RuntimeError('Could not validate ChatGPT identity signature.')
    rsa=_der(0x30,_der_int(dec64(jwk['n']))+_der_int(dec64(jwk['e'])))
    alg=bytes.fromhex('300d06092a864886f70d0101010500')
    spki=_der(0x30,alg+_der(3,b'\0'+rsa))
    pem='-----BEGIN PUBLIC KEY-----\n'+base64.encodebytes(spki).decode()+'-----END PUBLIC KEY-----\n'
    openssl=shutil.which('openssl')
    if not openssl:raise RuntimeError('OpenSSL is required to validate the ChatGPT sign-in token.')
    with tempfile.TemporaryDirectory(prefix='chatgpt-id-') as d:
        p=Path(d);(p/'key.pem').write_text(pem);(p/'signed').write_text(parts[0]+'.'+parts[1]);(p/'sig').write_bytes(dec64(parts[2]))
        result=subprocess.run([openssl,'dgst','-sha256','-verify',str(p/'key.pem'),'-signature',str(p/'sig'),str(p/'signed')],capture_output=True,text=True)
    if result.returncode:raise RuntimeError('ChatGPT identity signature validation failed.')
    aud=claims.get('aud')
    if claims.get('iss')!='https://auth.openai.com' or not (aud==client_id or isinstance(aud,list) and client_id in aud):raise RuntimeError('ChatGPT identity did not match this sign-in.')
    if claims.get('exp',0)<=time.time() or claims.get('nonce')!=nonce:raise RuntimeError('ChatGPT identity token expired or nonce did not match.')
    return claims

class ChatGPTPlan:
    def __init__(self,profile_path):
        self.path=Path(profile_path)
        try:self.profile=json.loads(self.path.read_text())
        except (OSError,ValueError):self.profile=None
    def save(self,p):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        tmp=self.path.with_suffix('.tmp');tmp.write_text(json.dumps(p));os.chmod(tmp,0o600);tmp.replace(self.path);os.chmod(self.path,0o600);self.profile=p
    def sign_in(self):
        state=b64u(secrets.token_bytes(32));nonce=b64u(secrets.token_bytes(32));verifier=b64u(secrets.token_bytes(48));challenge=b64u(__import__('hashlib').sha256(verifier.encode()).digest())
        class Callback(HTTPServer):allow_reuse_address=True
        server=Callback(('127.0.0.1',0),BaseHTTPRequestHandler);server.timeout=180
        redirect=f'http://127.0.0.1:{server.server_port}/auth/callback';result={}
        class H(BaseHTTPRequestHandler):
            def do_GET(inner):
                q=urllib.parse.parse_qs(urllib.parse.urlsplit(inner.path).query)
                result.update({k:v[0] for k,v in q.items() if v})
                body=b'<html><body>ChatGPT connected. Return to the Scripture app.</body></html>'
                inner.send_response(200);inner.send_header('Content-Type','text/html');inner.send_header('Content-Length',str(len(body)));inner.end_headers();inner.wfile.write(body)
            def log_message(inner,*a):pass
        server.RequestHandlerClass=H
        profile=self.profile or {};client=profile.get('client_id','dynamic_agent_client')
        params={'client_id':client,'response_type':'code','redirect_uri':redirect,'scope':SCOPES,'resource':API,'state':state,'nonce':nonce,'code_challenge_method':'S256','code_challenge':challenge,'ext_agent_host_id':profile.get('host_id','urn:uuid:'+str(uuid.uuid4())),'agent_name_hint':'Daily Soulcraft'}
        if profile.get('id_token'):params['id_token_hint']=profile['id_token']
        if profile.get('email'):params['login_hint']=profile['email']
        url=AUTH+'/api/accounts/authorize?'+urllib.parse.urlencode(params)
        import webbrowser
        webbrowser.open(url)
        try:server.handle_request()
        finally:server.server_close()
        if result.get('state')!=state:raise RuntimeError('ChatGPT sign-in state did not match.')
        if result.get('error'):raise RuntimeError('ChatGPT sign-in was cancelled: '+result['error'])
        if not result.get('code'):raise RuntimeError('ChatGPT did not return an authorization code.')
        client_id=profile.get('client_id') or result.get('client_id')
        if not client_id:raise RuntimeError('ChatGPT did not return a client ID.')
        token=form_post(AUTH+'/api/accounts/oauth/token',{'grant_type':'authorization_code','client_id':client_id,'code':result['code'],'code_verifier':verifier,'redirect_uri':redirect,'resource':API})
        claims=verify_identity(token.get('id_token',''),client_id,nonce)
        scopes=set((token.get('scope') or result.get('scope','')).split())
        if not {'chatgpt.tokens.use.direct','resource.invoke'}<=scopes:raise RuntimeError('Plan usage permission was not granted during sign-in.')
        self.save({'client_id':client_id,'email':claims.get('email',''),'id_token':token['id_token'],'access_token':token['access_token'],'refresh_token':token['refresh_token'],'expires_at':time.time()+token.get('expires_in',3600),'scopes':sorted(scopes),'host_id':params['ext_agent_host_id']})
    def access_token(self):
        p=self.profile
        if not p:raise RuntimeError('Sign in with ChatGPT first.')
        if p['expires_at']<time.time()+60:
            t=form_post(AUTH+'/api/accounts/oauth/token',{'grant_type':'refresh_token','client_id':p['client_id'],'refresh_token':p['refresh_token'],'resource':API})
            p.update(access_token=t['access_token'],refresh_token=t.get('refresh_token',p['refresh_token']),expires_at=time.time()+t.get('expires_in',3600));self.save(p)
        return p['access_token']
    def models(self):
        data=http_json(API+'/models',token=self.access_token());catalog=[m['slug'] for m in data.get('models',[]) if m.get('visibility')=='list' and m.get('slug')]
        return [m for m in (['gpt-6.1-terra','gpt-6-luna']+[x for x in catalog if x not in ('gpt-6.1-terra','gpt-6-luna')]) if m in catalog][:3]
    def response(self,payload):
        payload={**payload,'store':False,'stream':True}
        req=urllib.request.Request(API+'/responses',data=json.dumps(payload).encode(),method='POST',headers={'Authorization':'Bearer '+self.access_token(),'Content-Type':'application/json','Accept':'text/event-stream','User-Agent':'DailySoulcraft-Scripture/1.0'})
        try:r=urllib.request.urlopen(req,timeout=240)
        except urllib.error.HTTPError as e:raise RuntimeError(f'ChatGPT HTTP {e.code}: {e.read(1800).decode("utf-8","replace")}') from e
        out=[];completed=False;response_id=None
        with r:
            for line in r:
                if not line.startswith(b'data: '):continue
                raw=line[6:].strip()
                if raw==b'[DONE]':continue
                try:event=json.loads(raw)
                except ValueError:continue
                kind=event.get('type')
                if kind=='response.output_text.delta':out.append(event.get('delta',''))
                elif kind=='response.output_text.done' and not out and event.get('text'):
                    out.append(event['text'])
                elif kind=='response.completed':
                    completed=True
                    response=event.get('response') or {}
                    response_id=response.get('id')
                    if not out:out.append(response_output_text(response))
                elif kind=='response.incomplete':
                    response=event.get('response') or {}
                    response_id=response.get('id')
                    if not out:out.append(response_output_text(response))
                    details=response.get('incomplete_details') or {}
                    reason=details.get('reason') or 'no reason supplied'
                    raise ResponseNotCompletedError(f'ChatGPT response ended incomplete ({reason}).',
                                                    ''.join(out).strip(),response_id)
                elif kind=='response.failed':
                    response=event.get('response') or {}
                    response_id=response.get('id')
                    if not out:out.append(response_output_text(response))
                    message=(response.get('error') or {}).get('message') or 'ChatGPT response failed.'
                    raise ResponseNotCompletedError(message,''.join(out).strip(),response_id)
                elif kind=='error':
                    raise ResponseNotCompletedError(event.get('message') or 'ChatGPT request failed.',
                                                    ''.join(out).strip(),response_id)
        text=''.join(out).strip()
        if not completed:
            raise ResponseNotCompletedError('ChatGPT stream ended before response.completed.',text,response_id)
        if not text:
            raise ResponseNotCompletedError('ChatGPT completed without returning text.',text,response_id)
        return text
