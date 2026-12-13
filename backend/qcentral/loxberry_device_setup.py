"""Root-only, restartable installer helper; no plaintext credential files."""
import argparse
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import requests

CONFIG=Path("/etc/qbox-agent/config.json")
TOKEN=Path("/etc/qbox-agent/agent-token")
PASSWORD_FILE=Path("/opt/loxberry/config/system/htusers.dat")
LOCK=Path("/run/lock/qbox-loxberry-provision.lock")


def checked(arguments, data):
    # Passwords are sent on stdin, never argv, shell commands or journal output.
    result=subprocess.run(arguments,input=data,text=True,capture_output=True,timeout=60,check=False)
    if result.returncode:
        raise RuntimeError("Credential utility failed")


def validate_credentials(value):
    if (not isinstance(value,dict) or value.get("username")!="loxberry"
            or not isinstance(value.get("password"),str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}",value["password"])):
        raise ValueError("Invalid provisioning credentials")
    return value["username"],value["password"]


def install_password(value):
    username,password=validate_credentials(value)
    original=PASSWORD_FILE.lstat()
    if not stat.S_ISREG(original.st_mode):
        raise RuntimeError("LoxBerry password file must be regular")
    htpasswd=shutil.which("htpasswd")
    if not htpasswd:
        raise RuntimeError("LoxBerry htpasswd is unavailable")
    # Keep the LoxBerry user's console password consistent with its standard
    # admin password workflow. This also prevents the first-use wizard from
    # restoring the default web password. Root and SecurePIN are not modified.
    checked(["/usr/sbin/chpasswd","-c","SHA512"],username+":"+password+"\n")
    fd,name=tempfile.mkstemp(prefix=".qbox-credentials-",dir=PASSWORD_FILE.parent)
    temporary=Path(name)
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(PASSWORD_FILE.read_bytes())
            stream.flush()
            os.fsync(stream.fileno())
        checked([htpasswd,"-i","-B","-C","10",str(temporary),username],password+"\n")
        checked([htpasswd,"-v","-i",str(temporary),username],password+"\n")
        current=PASSWORD_FILE.lstat()
        if (original.st_ino,original.st_mtime_ns,original.st_size)!=(current.st_ino,current.st_mtime_ns,current.st_size):
            raise RuntimeError("Password file changed during provisioning")
        os.chown(temporary,original.st_uid,original.st_gid)
        os.chmod(temporary,stat.S_IMODE(original.st_mode))
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary,PASSWORD_FILE)
        directory=os.open(PASSWORD_FILE.parent,os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        checked([htpasswd,"-v","-i",str(PASSWORD_FILE),username],password+"\n")
    finally:
        temporary.unlink(missing_ok=True)


def post(client, cfg, path, body, token=None):
    base=cfg["central_url"].rstrip("/")
    parsed=urlsplit(base)
    if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Central must use HTTPS")
    headers={"X-Agent-Token":token} if token else {}
    response=client.post(base+path,json=body,headers=headers,timeout=30)
    response.raise_for_status()
    return response.json()


def is_loxberry(home=Path("/opt/loxberry")):
    return ((home/"config/system/general.json").is_file()
            and (home/"libs/perllib/LoxBerry/System.pm").is_file()
            and (home/"webfrontend/htmlauth").is_dir())


def prepare(client, cfg):
    if not is_loxberry():
        return "skipped"

    result=post(client,cfg,"/api/provision/loxberry/prepare",
                {"serial":cfg["serial"],"claim_token":cfg["claim_token"]})
    if result.get("status") not in ("pending","applied","skipped"):
        raise ValueError("Unexpected provisioning state")
    return result["status"]


def apply(client, cfg, token):
    result=post(client,cfg,"/api/agent/loxberry/provision",{"serial":cfg["serial"]},token)
    if result.get("status") in ("applied","skipped"):
        return result["status"]
    if result.get("status")!="pending":
        raise ValueError("Unexpected provisioning state")
    revision=result.get("revision")
    if not isinstance(revision,str) or not re.fullmatch(r"[A-Za-z0-9_-]{32}",revision):
        raise ValueError("Invalid provisioning revision")
    install_password(result.get("credentials"))
    # Acknowledge only after both password writes and verification succeeded.
    answer=post(client,cfg,"/api/agent/loxberry/provision/complete",
                {"serial":cfg["serial"],"revision":revision},token)
    if answer.get("status")!="applied":
        raise RuntimeError("Central did not activate the browser secret")
    return "applied"


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--prepare",action="store_true")
    args=parser.parse_args()
    if os.geteuid()!=0:
        print("LoxBerry password provisioning requires root.",flush=True)
        return 1
    try:
        LOCK.parent.mkdir(parents=True,exist_ok=True)
        with os.fdopen(os.open(LOCK,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_CLOEXEC,0o600),"a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            cfg=json.loads(CONFIG.read_text())
            with requests.Session() as client:
                client.trust_env=False
                state=prepare(client,cfg) if args.prepare else apply(client,cfg,TOKEN.read_text().strip())
        print("LoxBerry password provisioning: "+state,flush=True)
        return 0
    except Exception as exc:
        # Never print exception bodies, HTTP response bodies or subprocess output.
        print("LoxBerry password provisioning pending ("+type(exc).__name__+").",flush=True)
        return 1


if __name__=="__main__":
    sys.exit(main())
