"""Run factory enrollment with the same physical Ethernet identity as hostname."""
import json
import os
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request,urlopen


def request(base,path,body=None):
    data=None if body is None else json.dumps(body).encode()
    message=Request(base+path,data=data,headers={"Content-Type":"application/json"})
    with urlopen(message,timeout=60) as response:
        return response.read()


def produce(base,ticket,hardware_source,transport=request,runner=subprocess.run):
    parsed=urlsplit(base)
    if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password or parsed.path not in ("","/"):
        raise ValueError("Q-Central requires an HTTPS origin")
    base=base.rstrip("/")
    # run_path defines the existing setup functions without invoking its main.
    serial=runpy.run_path(str(hardware_source))["hardware_hostname"]()
    data=json.loads(transport(base,"/api/production/enroll",{"ticket":ticket,"serial":serial}))
    if data["serial"]!=serial:
        raise ValueError("Central serial does not match the hardware")
    print("Serienummer: "+serial,flush=True)
    installer=transport(base,"/api/devices/install.sh")
    with tempfile.TemporaryDirectory(prefix="qbox-factory-install-") as directory:
        path=Path(directory)/"install.sh"
        path.write_bytes(installer)
        path.chmod(0o700)
        runner(["bash",str(path),"--central-url",base,"--serial",serial,
            "--claim-token",data["claim_token"]],check=True)
    result=json.loads(transport(base,"/api/production/complete",
        {"ticket":ticket,"serial":serial,"run_id":data["run_id"]}))
    print("Serienummer: "+serial,flush=True)
    print("Toewijzen na aanmelden: "+result["assignment_url"],flush=True)
    return serial


def main():
    try:
        if os.geteuid()!=0:
            raise PermissionError("Root required")
        produce(os.environ["QBOX_PRODUCTION_URL"],os.environ["QBOX_PRODUCTION_TOKEN"],sys.argv[1])
        return 0
    except Exception as exc:
        # Never echo HTTP response bodies or command arguments containing tokens.
        print("Productie niet afgerond ("+type(exc).__name__+"). Controleer q-central.",flush=True)
        return 1


if __name__=="__main__":
    sys.exit(main())
