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
from urllib.error import HTTPError,URLError


class ProductionRequestError(RuntimeError):
    def __init__(self,path,status=None):
        self.path,self.status=path,status
        message=("HTTP "+str(status)) if status else "Verbindingsfout"
        message+=" bij "+path
        if status==502 and path=="/api/devices/install.sh":
            message+=". Controleer of een bruikbare agentrelease beschikbaar is en GitHub bereikbaar is."
        super().__init__(message)


def request(base,path,body=None):
    data=None if body is None else json.dumps(body).encode()
    message=Request(base+path,data=data,headers={"Content-Type":"application/json"})
    try:
        with urlopen(message,timeout=60) as response:
            return response.read()
    except HTTPError as exc:
        raise ProductionRequestError(path,exc.code) from None
    except URLError:
        raise ProductionRequestError(path) from None


def produce(base,ticket,hardware_source,transport=request,runner=subprocess.run):
    parsed=urlsplit(base)
    if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password or parsed.path not in ("","/"):
        raise ValueError("Q-Central requires an HTTPS origin")
    base=base.rstrip("/")
    # run_path defines the existing setup functions without invoking its main.
    serial=runpy.run_path(str(hardware_source))["hardware_hostname"]()
    print("Stap 1/4: volledig Q-Box-installatiescript ophalen",flush=True)
    installer=transport(base,"/api/devices/install.sh")
    if not installer.startswith(b"#!"):
        raise RuntimeError("Geen geldig installatiescript ontvangen")
    print("Stap 2/4: "+serial+" registreren op q-central",flush=True)
    data=json.loads(transport(base,"/api/production/enroll",{"ticket":ticket,"serial":serial}))
    if data["serial"]!=serial:
        raise ValueError("Central serial does not match the hardware")
    print("Serienummer: "+serial,flush=True)
    print("Stap 3/4: volledige Q-Box-installatie en agentaanmelding uitvoeren",flush=True)
    with tempfile.TemporaryDirectory(prefix="qbox-factory-install-") as directory:
        path=Path(directory)/"install.sh"
        path.write_bytes(installer)
        path.chmod(0o700)
        runner(["bash",str(path),"--central-url",base,"--serial",serial,
            "--claim-token",data["claim_token"]],check=True)
    print("Stap 4/4: productie bevestigen op q-central",flush=True)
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
    except ProductionRequestError as exc:
        print("Productie niet afgerond: "+str(exc),flush=True)
        return 1
    except subprocess.CalledProcessError as exc:
        print("De volledige Q-Box-installatie is gestopt (exitcode "+str(exc.returncode)+"). Controleer de uitvoer hierboven.",flush=True)
        return 1
    except Exception as exc:
        # Never echo HTTP response bodies or command arguments containing tokens.
        print("Productie niet afgerond ("+type(exc).__name__+"). Controleer q-central.",flush=True)
        return 1


if __name__=="__main__":
    sys.exit(main())
