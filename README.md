# Q-Central

Production-ready selfhosted control plane for Q-Box devices over a ZeroTier overlay.

## Components

- **Central API**: provisioning, serial registry, auto authorization, customer mapping, OTA/job queue, app manager, inventory.
- **Frontend**: Q-Central dashboard.
- **Authentication**: Microsoft Entra ID, with assigned Q-Central administrator roles. See [Entra setup](docs/ENTRA.md).
- **Q-Box Agent**: lightweight Python agent installed on each Q-Box. It talks to Central over the ZeroTier overlay.
- **Deploy stack**: Docker Compose, Caddy reverse proxy, non-root containers, health checks, env validation and backup scripts.

## Production assumptions

- Central is reachable by agents on the ZeroTier overlay, e.g. `https://q-central.zt.q-home.local`.
- Public exposure is optional. Prefer access only through VPN/ZeroTier plus HTTPS.
- Device enrollment uses a serial + one-time claim token.
- After enrollment, each device receives its own agent token.
- Agent tokens are stored only on the Q-Box, never committed to Git.

## Quick production deploy

Configure Microsoft Entra ID using the [Entra implementation and operations guide](docs/ENTRA.md)
before testing login. The Cohvera-style setup assigns the existing `SG-PORTAL-Admins`
group to the `Portal.Admin` app role **on the Q-Central enterprise application**.
It uses Q-Central's own client ID and secret in the same organisation tenant;
no group IDs are required in `.env` for this setup.

The production Compose stack reads `deploy/.env`. Preserve existing configuration
when updating it; a change to `.env` requires recreating the affected containers.

```bash
cd deploy
cp .env.production.example .env
nano .env
./start-production.sh
```

Then open:

```text
https://<Q_CENTRAL_HOSTNAME>
```

## Q-Portal integration

Q-Portal uses the read-only Portal API to look up Q-Box devices. Generate a dedicated token and bcrypt hash:

```bash
./scripts/create-portal-token.sh
```

Put the generated hash in the Q-Central production env:

```env
Q_CENTRAL_PORTAL_TOKEN_HASH=$2b$...
```

Put the generated plaintext token in Q-Portal:

```env
QCENTRAL_PORTAL_TOKEN=qcp_...
QCENTRAL_BASE_URL=https://central.q-home.be
```

After restarting Q-Central, this should return device data instead of `portal api not configured`:

```bash
curl -H "X-Portal-Token: $QCENTRAL_PORTAL_TOKEN" \
  https://central.q-home.be/api/portal/device/QBX-TEST-0002
```

## First device provisioning

The dashboard's **Add Device** wizard uses `/api/devices/install.sh` to install
and register a new device. Before the agent registers, this installer sets the
hostname to `QBX-` plus the permanent physical Ethernet MAC in uppercase without
colons (for example `QBX-2CCF67123456`). It prefers `eth0` and excludes WiFi and
virtual interfaces. Missing or invalid hardware MACs stop enrollment instead of
assigning a shared name. The enrollment serial remains unchanged.

On Raspberry Pi 5 only, enrollment also installs `rpi-eeprom` and stages
`WAIT_FOR_POWER_BUTTON=0` and `POWER_OFF_ON_HALT=1` in the EEPROM configuration.
Existing NVMe boot order and other EEPROM settings are preserved. **Reboot after
provisioning** to apply the EEPROM update; enrollment does not reboot the device.
After `poweroff`, the Pi stays off until the button is pressed or power is fully
removed and restored. Restoring power starts the device automatically.
NanoPi and other hardware skip EEPROM configuration. Existing enrolled devices
are not changed by updating Q-Central.

On confirmed LoxBerry installations, enrollment enables the existing Apache HTTPS
site and verifies a local TLS response. Detection requires the LoxBerry general
configuration, Perl system library and authenticated web frontend. Other devices
skip this step. HTTP and existing port settings stay in place. Missing certificates
or invalid Apache configuration stop setup; failed activation removes only the new
site link and reloads the previous configuration. Existing enrolled devices are
not changed until setup is run again. Deploy the updated Central backend to serve
the updated `/api/devices/install.sh` installer.

On Central, create a serial:

```bash
./scripts/create-serial.sh QBX-2026-0001 "Customer name" "Site name"
```

On the Q-Box:

```bash
curl -fsSL https://q-central.zt.q-home.local/api/devices/install.sh | sudo bash -s -- \
  --central-url https://q-central.zt.q-home.local \
  --serial QBX-2026-0001 \
  --claim-token <claim-token>
```

## Repository layout

```text
backend/       FastAPI Central API
frontend/      React/Vite dashboard
agent/         Q-Box agent and install scripts
deploy/        Docker Compose production stack
scripts/       operational scripts
.github/       CI workflow
docs/          architecture and hardening notes
```

## Security baseline

- No default production secrets.
- Required env validation at startup.
- CORS allow-list.
- Rate limiting.
- Per-device tokens.
- One-time claim tokens.
- Audit log table.
- Non-root containers.
- Read-only frontend/reverse-proxy containers where possible.
- Health checks.
- Backups for the SQLite data volume.

See [`docs/HARDENING.md`](docs/HARDENING.md).


## Updates and redeploy

Agent and app updates are managed from Q-Central through OTA jobs over the ZeroTier overlay. Q-Central itself is updated separately at host level.

Queue an agent update:

```bash
curl -fsS -X POST "$QCENTRAL_URL/api/jobs/agent-update" \
  -H "Authorization: Bearer $QCENTRAL_SESSION_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"serial":"QBX-2026-0001","url":"https://github.com/Q-Home/Q-Central/releases/download/agent-v1.0.1/qbox-agent-v1.0.1.tar.gz","sha256":"<sha256>","version":"1.0.1"}'
```

Update an app bundle on a Q-Box:

```bash
curl -fsS -X POST "$QCENTRAL_URL/api/jobs/app-update" \
  -H "Authorization: Bearer $QCENTRAL_SESSION_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"serial":"QBX-2026-0001","path":"/storage/dockers/q-energy-ai","compose_file":"docker-compose.yml"}'
```

Update Q-Central itself on the Central host:

```bash
sudo ./scripts/update-central.sh --ref main --yes
```

See [`docs/UPDATES.md`](docs/UPDATES.md).

## Browser SSH terminal

Device details include **Open SSH** for administrators. It opens a new page with
an interactive root terminal for that Q-Box. The updated agent sets up per-device
SSH keys automatically; no root password is entered in the browser. Deploy both
Central and an agent release containing this feature. Central needs a route to
the device's ZeroTier IP on TCP 2222. See [Web SSH setup and rollout](docs/WEB-SSH.md).

## Agent update from web UI

Open Q-Central, select one or more devices in **Device inventory**, fill in the agent release URL and SHA256, then click **Queue agent update**. This creates `agent_update` jobs that are pulled by agents through their normal heartbeat over the ZeroTier overlay.
