"""Optional single-operator HTTP Basic authentication for the loopback dashboard.

Use only behind a private SSH tunnel or TLS-authenticated reverse proxy.
No credentials in JSON, command line, reports, or logs.
"""
import base64
import hashlib
import hmac
import os
import re

ENV_KEYS=("JEWELS_DASHBOARD_USERNAME","JEWELS_DASHBOARD_PASSWORD")


def credentials(environ=None):
    env=os.environ if environ is None else environ
    user=env.get(ENV_KEYS[0],"")
    password=env.get(ENV_KEYS[1],"")
    if (not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",user) or not 24<=len(password)<=256
            or not password.isascii() or any(ord(x)<33 or ord(x)>126 for x in password)):
        raise ValueError("dashboard authentication requires a username and a strong 24..256-character ASCII password in environment")
    return hashlib.sha256((user+":"+password).encode("ascii")).digest()


def authorized(headers,expected):
    if expected is None:
        return True
    values=headers.get_all("Authorization",[])
    if len(values)!=1 or len(values[0])>512:
        return False
    scheme,sep,value=values[0].partition(" ")
    if scheme.lower()!="basic" or not sep or not value:
        return False
    try:
        decoded=base64.b64decode(value,validate=True)
    except (ValueError,TypeError):
        return False
    return hmac.compare_digest(hashlib.sha256(decoded).digest(),expected)
