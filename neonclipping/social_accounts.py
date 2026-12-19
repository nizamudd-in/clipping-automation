"""Local account authorization via the platform's own consent screen."""
import base64
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urlparse

from fastapi import HTTPException
from fastapi.responses import JSONResponse
import requests

PROVIDERS={
    "youtube":("https://accounts.google.com/o/oauth2/v2/auth","https://oauth2.googleapis.com/token",
               "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"),
    "instagram":("https://www.instagram.com/oauth/authorize","https://api.instagram.com/oauth/access_token",
                 "instagram_business_basic,instagram_business_content_publish,instagram_business_manage_insights"),
    "tiktok":("https://www.tiktok.com/v2/auth/authorize/","https://open.tiktokapis.com/v2/oauth/token/",
              "user.info.basic,video.publish,video.list"),
    "linkedin":("https://www.linkedin.com/oauth/v2/authorization","https://www.linkedin.com/oauth/v2/accessToken",
                "openid profile w_member_social"),
    "twitter":("https://twitter.com/i/oauth2/authorize","https://api.twitter.com/2/oauth2/token",
               "tweet.read tweet.write users.read media.write offline.access"),
}
pending={}
lock=threading.RLock()
_DATA=None


def _pref_read(name,platform):
    if not _DATA:return None
    try:data=json.loads((_DATA/"preferences"/name).read_text(encoding="utf-8"))
    except (OSError,ValueError,TypeError):return {}
    return data.get(platform,{}) if isinstance(data,dict) else {}


def _pref_write(name,platform,value):
    if not _DATA:return False
    path=_DATA/"preferences"/name
    path.parent.mkdir(parents=True,exist_ok=True)
    try:existing=json.loads(path.read_text(encoding="utf-8"))
    except (OSError,ValueError,TypeError):existing={}
    if not isinstance(existing,dict):existing={}
    existing[platform]=value
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(existing,indent=2),encoding="utf-8")
    tmp.replace(path)
    return True


def credentials(platform,value=None):
    if platform not in PROVIDERS:raise ValueError("Unknown platform.")
    key=platform+"_app"
    try:
        import keyring
        if value is None:
            raw=keyring.get_password("NeonClipping Social",key)
            if raw:return json.loads(raw)
        else:
            keyring.set_password("NeonClipping Social",key,json.dumps(value))
            return value
    except Exception:pass
    if value is None:return _pref_read("social-credentials.json",platform) or {}
    if _pref_write("social-credentials.json",platform,value):return value
    raise ValueError("Could not save platform credentials.")


def default_redirect():
    return "http://127.0.0.1:"+os.getenv("NEONCLIPPING_PORT","8770")+"/social-callback"


def config(platform):
    if platform not in PROVIDERS:raise ValueError("Unknown platform.")
    prefix="NEONCLIPPING_"+platform.upper()+"_"
    saved=credentials(platform)
    client=os.getenv(prefix+"CLIENT_ID") or saved.get("client_id","")
    secret=os.getenv(prefix+"CLIENT_SECRET") or saved.get("client_secret","")
    redirect=os.getenv(prefix+"REDIRECT_URI") or saved.get("redirect_uri") or default_redirect()
    if not client:raise ValueError("Add "+platform.title()+" Client ID in Settings → YouTube (or set "+prefix+"CLIENT_ID).")
    uri=urlparse(redirect)
    if uri.scheme!="https" and not (uri.scheme=="http" and uri.hostname in ("127.0.0.1","localhost")):
        raise ValueError("Register an HTTPS or loopback callback URL.")
    return client,secret,redirect


def vault(platform,value=None):
    try:
        import keyring
        if value is None:return json.loads(keyring.get_password("NeonClipping Social",platform) or "{}")
        keyring.set_password("NeonClipping Social",platform,json.dumps(value))
        return value
    except Exception:
        if value is None:
            saved=_pref_read("social-tokens.json",platform)
            if saved is not None:return saved
        elif _pref_write("social-tokens.json",platform,value):return value
        raise ValueError("Install keyring and unlock the OS credential store, or configure a platform token in the environment.") from None


def begin(platform):
    client,_,redirect=config(platform)
    if os.getenv("NEONCLIPPING_"+platform.upper()+"_TOKEN"):
        raise ValueError("An environment token supplies this account. Remove it before connecting a different account.")
    vault(platform)
    state=secrets.token_urlsafe(32)
    verifier=secrets.token_urlsafe(60)
    with lock:
        for old,entry in list(pending.items()):
            if entry[0]<time.monotonic():pending.pop(old,None)
        pending[state]=(time.monotonic()+600,platform,verifier,redirect)
    args={"client_key" if platform=="tiktok" else "client_id":client,"redirect_uri":redirect,"scope":PROVIDERS[platform][2],
          "response_type":"code","state":state}
    if platform not in ("instagram","linkedin"):
        digest=hashlib.sha256(verifier.encode()).digest()
        args.update(code_challenge=base64.urlsafe_b64encode(digest).decode().rstrip("="),code_challenge_method="S256")
    if platform=="youtube":args.update(access_type="offline",prompt="consent")
    return {"url":PROVIDERS[platform][0]+"?"+urlencode(args)}


def exchange(url,fields,method="POST",auth=None):
    try:
        response=requests.request(method,url,**({"params":fields} if method=="GET" else {"data":fields}),
                                  auth=auth,timeout=30,allow_redirects=False)
        if not response.ok:
            detail=""
            try:
                err=response.json()
                detail=" ("+", ".join(str(err[k]) for k in ("error","error_description") if err.get(k))+")" if isinstance(err,dict) else ""
            except Exception:pass
            raise ValueError("The platform declined authorization"+detail+". Check the Client Secret, redirect URI, app settings and account permissions.")
        result=response.json()
    except requests.RequestException:
        raise ValueError("The token service could not be reached.") from None
    if not result.get("access_token"):raise ValueError("The platform did not return an access token.")
    result["expires_at"]=time.time()+float(result.get("expires_in",3600))
    return result


def finish(raw):
    uri=urlparse(raw)
    fields=parse_qs(uri.query)
    with lock:entry=pending.pop((fields.get("state") or [""])[0],None)
    if not entry or entry[0]<time.monotonic():raise ValueError("Authorization expired. Start Connect again.")
    _,platform,verifier,redirect=entry
    registered=urlparse(redirect)
    if (uri.scheme,uri.netloc,uri.path)!=(registered.scheme,registered.netloc,registered.path):
        raise ValueError("The callback URL differs from the registered redirect.")
    code=(fields.get("code") or [""])[0]
    if not code:raise ValueError("Authorization was canceled.")
    client,secret,_=config(platform)
    payload={"client_key" if platform=="tiktok" else "client_id":client,"code":code,
             "redirect_uri":redirect,"grant_type":"authorization_code"}
    if secret and platform!="twitter":payload["client_secret"]=secret
    if platform not in ("instagram","linkedin"):payload["code_verifier"]=verifier
    result=exchange(PROVIDERS[platform][1],payload,auth=(client,secret) if platform=="twitter" and secret else None)
    if platform=="instagram":
        result=exchange("https://graph.instagram.com/access_token",{"grant_type":"ig_exchange_token","client_secret":secret,
                        "access_token":result["access_token"]},"GET")
    vault(platform,result)
    return {"platform":platform}


def access_token(platform):
    if platform not in PROVIDERS:raise ValueError("Unknown platform.")
    env=os.getenv("NEONCLIPPING_"+platform.upper()+"_TOKEN")
    if env:return env
    with lock:
        record=vault(platform)
        if not record.get("access_token"):raise ValueError("Connect your account first.")
        if record.get("expires_at",0)>time.time()+(86400 if platform=="instagram" else 120):return record["access_token"]
        if platform=="instagram":
            result=exchange("https://graph.instagram.com/refresh_access_token",{"grant_type":"ig_refresh_token","access_token":record["access_token"]},"GET")
        else:
            client,secret,_=config(platform)
            if not record.get("refresh_token"):raise ValueError("Reconnect this account to renew access.")
            payload={"client_key" if platform=="tiktok" else "client_id":client,"refresh_token":record["refresh_token"],"grant_type":"refresh_token"}
            if secret and platform!="twitter":payload["client_secret"]=secret
            result=exchange(PROVIDERS[platform][1],payload,auth=(client,secret) if platform=="twitter" and secret else None)
        vault(platform,{**record,**result})
        return result["access_token"]


def attach(app,data=None):
    global _DATA
    if data is not None:_DATA=Path(data)
    from fastapi.responses import HTMLResponse
    class RedactCallback(logging.Filter):
        def filter(self,record):
            args=record.args
            if isinstance(args,tuple) and len(args)==5 and str(args[2]).startswith("/social-callback?"):
                record.args=(*args[:2],"/social-callback",*args[3:])
            return True
    logging.getLogger("uvicorn.access").addFilter(RedactCallback())
    @app.middleware("http")
    async def local_social(request,call_next):
        if request.url.path.startswith("/social/") or request.url.path=="/social-callback":
            host=request.url.hostname
            origin=request.headers.get("origin")
            if host not in ("127.0.0.1","localhost","::1") or (origin and origin!=str(request.base_url).rstrip("/")):
                return JSONResponse({"detail":"Open publishing on the local app."},status_code=403)
        return await call_next(request)

    @app.get("/social/credentials/{platform}")
    def get_credentials(platform:str):
        if platform not in PROVIDERS:raise HTTPException(400,"Unknown platform.")
        prefix="NEONCLIPPING_"+platform.upper()+"_"
        saved=credentials(platform)
        client=os.getenv(prefix+"CLIENT_ID") or saved.get("client_id","")
        secret=os.getenv(prefix+"CLIENT_SECRET") or saved.get("client_secret","")
        redirect=os.getenv(prefix+"REDIRECT_URI") or saved.get("redirect_uri") or default_redirect()
        return {"configured":bool(client),"client_id":client,"has_secret":bool(secret),"redirect_uri":redirect}

    @app.post("/social/credentials/{platform}")
    def set_credentials(platform:str,body:dict):
        if platform not in PROVIDERS:raise HTTPException(400,"Unknown platform.")
        existing=credentials(platform)
        client=str(body.get("client_id") or "").strip()
        if not client:raise HTTPException(400,"Enter your OAuth Client ID.")
        secret=str(body.get("client_secret") or "").strip() or existing.get("client_secret","")
        redirect=str(body.get("redirect_uri") or "").strip() or existing.get("redirect_uri") or default_redirect()
        uri=urlparse(redirect)
        if uri.scheme!="https" and not (uri.scheme=="http" and uri.hostname in ("127.0.0.1","localhost")):
            raise HTTPException(400,"Register an HTTPS or loopback callback URL.")
        credentials(platform,{"client_id":client,"client_secret":secret,"redirect_uri":redirect})
        return {"ok":True,"configured":True,"client_id":client,"has_secret":bool(secret),"redirect_uri":redirect}

    @app.post("/social/connect/{platform}")
    def connect(platform:str):
        try:return begin(platform)
        except ValueError as error:raise HTTPException(400,str(error)) from error

    @app.post("/social/authorize")
    def authorize(body:dict):
        try:return finish(str(body.get("redirect","")))
        except ValueError as error:raise HTTPException(400,str(error)) from error

    @app.post("/social/disconnect/{platform}")
    def disconnect(platform:str):
        if platform not in PROVIDERS:raise HTTPException(400,"Unknown platform.")
        try:vault(platform,{})
        except ValueError as error:raise HTTPException(400,str(error)) from error
        return {"ok":True}

    @app.get("/social-callback")
    def callback():
        return HTMLResponse("""<!doctype html><meta name="referrer" content="no-referrer"><title>NeonClipping account</title>
        <p id="message">Connecting your account…</p><script>
        const redirect=location.href;history.replaceState(null,'',location.pathname);
        fetch('/social/authorize',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({redirect})})
        .then(async r=>{const v=await r.json();document.getElementById('message').textContent=r.ok?'Account connected. Return to NeonClipping and check the account.':v.detail;})
        .catch(()=>document.getElementById('message').textContent='The local app could not finish authorization.');
        </script>""",headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})
