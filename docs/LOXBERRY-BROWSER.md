# Embedded LoxBerry browser

Device details include **Open LoxBerry** for active administrators and superadministrators.
It opens a new q-central page with the selected device's HTTPS interface embedded in an
interactive browser. The URL is fixed to https://<registered-device-IP>/ on port 443.
The computer running q-central does not need a direct route to the Q-Box.

New installations can [provision a unique LoxBerry password automatically](LOXBERRY-PROVISIONING.md).
Its verified password is saved as the device secret, so no initial manual login is needed.

## Architecture and access

A dedicated, non-root browser-service container renders LoxBerry. q-central forwards
screenshots and mouse/keyboard events over an authenticated same-origin WebSocket.
LoxBerry scripts, cookies and plugin pages execute in that separate browser, not in
the q-central application's origin. There is no iframe proxy that shares q-central
cookies or requires LoxBerry to remove its framing restrictions. No extra public
port, DNS hostname or Q-Box agent release is needed.

The worker has no q-central data volume, SSH private keys or application secret.
It exchanges a short-lived, single-use random ticket for the registered target;
the ticket is stored hashed in the Central database. Browser requests and
WebSockets are restricted to the selected device's HTTPS origin. External sites,
other hosts, plaintext HTTP and other ports are blocked.

Each user connection gets a fresh, ephemeral browser context. HTTP Basic/Digest
authentication is supplied automatically, restricted to the enrolled HTTPS origin.
Without a saved secret, Central uses the device defaults loxberry / loxberry.
This does not change the password on the device. A changed device password can be
entered once using Aanmelding and saved with Als secret bewaren voor dit toestel.
Separate credentials can be saved for each device. Unchecking the option uses the
credentials for the current browser context only. A saved secret takes precedence;
failed stored credentials do not trigger retries with defaults.

Device secrets are encrypted in the Central database with Fernet and a dedicated
key derivation from Q_CENTRAL_SECRET_KEY. Back up this key with the database.
The secret is bound to the device serial; ciphertext cannot be moved to another
device. Active admins/superadmins may replace/remove it. Public UI APIs never
return a password. Only the isolated worker receives credentials when redeeming a
short-lived, one-use device ticket, over the private container network. The worker
keeps them in the temporary browser context; it has no database or encryption key.
Credential save/remove actions are audited without username/password contents.
Deleting a device also removes its saved secret.

The Aanmelding button is always available, even when a native HTTP authentication
popup is invisible in screenshots. Authentication challenges from links or reloads
also open the Central form. HTML form logins still work inside the embedded page;
automatic credentials apply to HTTP authentication, not arbitrary plugin forms.
Input, page contents, passwords and screenshots are not logged. Contexts are
destroyed on disconnect.

Self-signed device HTTPS certificates are accepted only in the isolated browser
context. Browser-to-Central HTTPS retains its normal certificate validation. This
trusts the enrolled device address and its overlay network, rather than pinning the
LoxBerry TLS certificate. Central must have a trusted route to the device.

User role, account activity, device authorization and heartbeat freshness are checked
before opening and every five seconds while connected. Sessions close after thirty
minutes total or ten minutes without input, and when access is revoked. Session
open/close/failure events are audited.

## Supported actions and limits

Mouse, keyboard, scrolling, paste, back, home and reload are supported. JavaScript
confirmation dialogs are relayed for the user to answer. File uploads and downloads
are supported up to 8 MB per file, one file at a time. Two concurrent sessions share
the renderer container, which has a 1 GB memory limit. New connections start a new
LoxBerry session and automatically supply the device credentials.

Pages and resources must stay on the selected device's HTTPS port 443. Plugins
that depend on external CDNs, other hosts or other ports are outside this first
version. Native OS dialogs, browser extensions and audio/video streaming are not
part of the embedded browser.

## Deployment

Deploy q-central from this change and keep the existing deploy/.env and data volumes.
The production Compose file adds loxberry-browser on a dedicated private Docker
network shared with the API. It publishes no port and mounts no server files.
The first build downloads a Chromium image, so it takes longer than a normal API
update. The update script now builds all services from the checked-out Compose file,
including the renderer, and also supports rollback to a Compose file without it.

The Central host/container network needs a route to the device IP on TCP 443,
normally through ZeroTier. This is the same device IP shown in the details panel.
An older agent that reports a site's LAN address may require routing or the existing
agent update that prefers ZeroTier addresses. No additional device-side component
is installed by this feature.

On the Central host:

```bash
cd /opt/Q-Central
QCENTRAL_HEALTH_URL="https://central.q-home.be/healthz" \
bash scripts/update-central.sh --ref origin/codex/loxberry-auto-login --yes
```

Wait for all services to be healthy, reload q-central and choose a device, then
Open LoxBerry. The API creates the browser ticket and encrypted secret tables automatically on startup.

To inspect the renderer:

```bash
docker compose --env-file deploy/.env -f deploy/docker-compose.production.yml ps
docker compose --env-file deploy/.env -f deploy/docker-compose.production.yml logs --tail=80 loxberry-browser
```

## Verification

Automated tests cover authorization, one-use tickets, target binding, account
revocation, frame/input forwarding, self-signed HTTPS rendering, HTTP Basic login,
modal dialogs, file upload and the selected-device browser UI. CI also starts the
actual read-only renderer container with the production restrictions.

After deployment, validate the actual LoxBerry version and plugins on one Q-Box
before wider use. These are fixture-based integration tests, not a physical Q-Box
validation.
