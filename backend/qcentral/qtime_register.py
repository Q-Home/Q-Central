"""Register an approved Q-Time gateway from the Q-Central API container."""
import argparse
import getpass
import json
from pathlib import Path
import ssl
import tempfile

from sqlmodel import Session

from .config import get_settings
from .db import engine
from .qtime import SERIAL, lookup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--building", type=int, required=True)
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--ca", type=Path, required=True)
    parser.add_argument("--usage", action="store_true")
    parser.add_argument("--sso", action="store_true")
    args = parser.parse_args()
    if not SERIAL.fullmatch(args.serial) or args.building < 1 or not 1 <= args.port <= 65535:
        parser.error("Controleer serienummer, gebouw en poort.")
    settings = get_settings()
    with Session(engine) as session:
        device = lookup(session, args.serial)
        if not device.authorized or not device.zerotier_node_id or not device.zerotier_network_id:
            parser.error("Controleer de autorisatie en wacht op een volledige ZeroTier-heartbeat.")
        root = Path(settings.qtime_directory)
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        target = root / device.serial.lower().replace(":", "-")
        if target.exists():
            parser.error("Bestaande registratie blijft behouden. Controleer de bestaande gegevens.")
        cfg = {"serial": device.serial, "building": args.building,
               "node": device.zerotier_node_id, "port": args.port}
        print(f"Gebouw {args.building} / {device.serial} / {device.name} / {device.ip_address}")
        if input("Bevestig de node-ID vanaf de fysieke Q-Box: ").strip().lower() != cfg["node"]:
            parser.error("Node-ID komt niet overeen.")
        for key in ("usage", "sso"):
            if getattr(args, key):
                value = getpass.getpass(f"QTIME_{key.upper()}_TOKEN: ")
                if len(value) < 32 or value in (cfg.get("usage"), settings.qtime_sso_secret):
                    parser.error("Gebruik onafhankelijke sleutels van minstens 32 tekens.")
                cfg[key] = value
        certificate = args.ca.read_bytes()
        if b"PRIVATE KEY" in certificate:
            parser.error("Gebruik alleen het publieke CA-certificaat.")
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=certificate.decode("ascii"))
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            directory = Path(tmp)
            access = directory / "access.json"
            access.touch(mode=0o600)
            access.write_text(json.dumps(cfg))
            (directory / "ca.crt").write_bytes(certificate)
            directory.rename(target)
        print("Registratie opgeslagen. Test via Q-Portal > Services > Verbinding testen.")


if __name__ == "__main__":
    main()
