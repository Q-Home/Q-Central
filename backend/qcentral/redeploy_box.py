"""Standalone root installer, served over HTTPS. No Q-Central imports."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

AGENT = Path("/opt/qbox-agent")
CONFIG = Path("/etc/qbox-agent")
UNIT = Path("/etc/systemd/system/qbox-agent.service")


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def write(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as f:
        f.write(data)
        os.fchmod(f.fileno(), mode)
    os.replace(f.name, path)


def unpack(archive, target, expected):
    sha = hashlib.sha256()
    with archive.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    if sha.hexdigest() != expected.lower():
        raise ValueError("SHA256 van agentrelease klopt niet")
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            path = Path(member.name)
            if path.is_absolute() or ".." in path.parts or not (member.isdir() or member.isfile()):
                raise ValueError("Onveilig pad in agentrelease")
            if member.isfile():
                dest = target / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as src, dest.open("wb") as out:
                    shutil.copyfileobj(src, out)
                dest.chmod(member.mode & 0o755)
    packages = list(target.rglob("qbox_agent/__main__.py"))
    if len(packages) != 1:
        raise ValueError("Onvolledige agentrelease")
    return packages[0].parent.parent


def main(central, ticket):
    os.umask(0o077)
    lock = open("/run/qbox-redeploy.lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    cfg = json.loads((CONFIG / "config.json").read_text())
    if not central.startswith("https://") or cfg["central_url"].rstrip("/") != central:
        raise SystemExit("Controleer het Q-Central-adres in config.json.")
    original = (CONFIG / "agent-token").read_text().strip()
    body = json.dumps({"serial": cfg["serial"], "ticket": ticket}).encode()

    def post(suffix, token):
        req = urllib.request.Request(central + "/api/agent/redeploy" + suffix, data=body,
                                     headers={"Content-Type": "application/json", "X-Agent-Token": token})
        with urllib.request.build_opener(NoRedirect).open(req, timeout=45) as response:
            return json.load(response)

    backup = Path(tempfile.mkdtemp(prefix="qbox-backup-", dir="/opt"))
    print("Back-up:", backup, flush=True)
    shutil.copytree(CONFIG, backup / "config")
    for path in (UNIT, Path("/etc/hostname"), Path("/etc/hosts")):
        shutil.copy2(path, backup / path.name)
    active = subprocess.call(["systemctl", "is-active", "--quiet", UNIT.name]) == 0
    enabled = subprocess.call(["systemctl", "is-enabled", "--quiet", UNIT.name]) == 0
    release = post("", original)
    stopped = False
    switched = False
    confirmed = False
    try:
        with tempfile.TemporaryDirectory(dir="/opt") as tmp:
            work = Path(tmp)
            archive = work / "agent.tar.gz"
            with urllib.request.urlopen(release["url"], timeout=120) as src, archive.open("wb") as out:
                shutil.copyfileobj(src, out)
            src = unpack(archive, work / "src", release["sha256"])
            os.umask(0o022)
            os.environ["DEBIAN_FRONTEND"] = "noninteractive"
            run("apt-get", "update")
            run("apt-get", "install", "-y", "python3-venv", "python3-pip", "rsync",
                "openssh-server", "ca-certificates", "curl")
            wheels = work / "wheels"
            run("python3", "-m", "pip", "wheel", "-w", wheels, "-r", src / "requirements.txt")
            write(work / "setup.py", release["setup"])
            run("python3", work / "setup.py")
            run("systemctl", "stop", UNIT.name)
            stopped = True
            AGENT.rename(backup / "agent")
            switched = True
            src.rename(AGENT)
            run("python3", "-m", "venv", AGENT / "venv")
            python = AGENT / "venv/bin/python"
            run(python, "-m", "pip", "install", "--no-index", "--find-links", wheels,
                "-r", AGENT / "requirements.txt")
            run(python, "-m", "qbox_agent", "--help", cwd=AGENT, stdout=subprocess.DEVNULL)
            cfg.pop("claim_token", None)
            cfg["firmware"] = release["version"]
            write(CONFIG / "config.json", json.dumps(cfg))
            write(CONFIG / "version", release["version"] + "\n")
            write(CONFIG / "agent-token", release["token"])
            write(UNIT, release["unit"], 0o644)
            run("systemctl", "daemon-reload")
            run("systemctl", "enable", "--now", UNIT.name)
            print("Wachten op bevestiging van Q-Central...", flush=True)
            for _ in range(90):
                if post("/check", release["token"])["confirmed"]:
                    confirmed = True
                    break
                time.sleep(3)
            if not confirmed:
                raise TimeoutError("Geen heartbeat binnen 270 seconden")
            run("systemctl", "is-active", "--quiet", UNIT.name)
            print("Heartbeat bevestigd:", cfg["serial"], cfg["firmware"], os.uname().nodename)
    except BaseException:
        if confirmed:
            print("Token al actief. Controleer systemctl status qbox-agent.")
            raise
        # A response may be lost after the heartbeat committed. Never blindly
        # replace a token that Central has already activated.
        try:
            post("/abort", original)
        except Exception:
            if switched:
                print("Status onzeker. Bewaar beide tokens en controleer Q-Central en", backup)
            raise
        if switched:
            run("systemctl", "stop", UNIT.name)
            if AGENT.exists():
                AGENT.rename(backup / "failed-agent")
            (backup / "agent").rename(AGENT)
            shutil.copytree(backup / "config", CONFIG, dirs_exist_ok=True)
            shutil.copy2(backup / UNIT.name, UNIT)
            run("systemctl", "daemon-reload")
            if not enabled:
                run("systemctl", "disable", UNIT.name)
        if stopped and active:
            run("systemctl", "start", UNIT.name)
        print("Installatie afgebroken. Controleer hostname, HTTPS en eventuele EEPROM-wijzigingen.")
        raise


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


if __name__ == "__main__":
    if os.geteuid() != 0:
        raise SystemExit("Voer dit commando uit als root.")
    main(sys.argv[1], sys.stdin.readline().strip())
