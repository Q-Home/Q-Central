# Q-Box web SSH

Open device details and choose **Open SSH**. A new page connects to the selected
device as root, using an interactive terminal with keyboard input and resizing.
Q-Central administrators and superadministrators can use it without entering or
storing a root password. Readonly, support and installer roles cannot open a shell.

## Deploy

Deploy the backend and frontend from this change using the regular Central update
script. The SSH host registry table is created on API startup without altering
existing tables. The API stores per-device client private keys in `/data/ssh`
(configurable with `Q_CENTRAL_SSH_KEY_DIR`). Keep the existing persistent
`qcentral-data` volume and its backups; private keys never reach the browser or
the Q-Box agent.

Publish an agent release containing this change using `scripts/release-agent.sh`
and roll it out via the existing OTA page. New provisioning must also use this
updated agent release. An older agent reports SSH as unavailable until updated.
The OTA installer installs `openssh-server`; the updated agent exchanges public
keys with Central at its next heartbeat and retries setup every five minutes.
The agent requires an HTTPS Central URL for SSH setup.

Central's API container must be able to reach the Q-Box IP on TCP **2222**,
normally via the ZeroTier overlay. A ZeroTier client on the Central host must
provide routing from the API container to that network. The agent prefers its
ZeroTier IPv4 address when reporting the device IP. No inbound SSH access from
the browser's computer is needed. The browser uses same-origin HTTPS/WSS;
Caddy's existing API reverse proxy supports the WebSocket connection. Routes
support both `/api/...` and the prefix-stripped paths used by Caddy.

## Agent setup

The agent runs a dedicated `qbox-central-ssh.service` on port 2222. Its host key,
authorized client public key and SSH configuration are in `/etc/qbox-agent/ssh`.
It accepts public-key root authentication only and disables password,
keyboard-interactive, TCP, agent and X11 forwarding. The existing SSH/Dropbear
configuration and port 22 remain available independently. Only the public key
for this device is installed. Setup uses systemd-run, as the existing OTA path
does, to operate outside the long-running agent's filesystem restrictions.

## Access and lifecycle

The browser sends the existing HttpOnly Central session cookie, with no secrets
in the terminal URL. Each connection verifies the same-origin Origin header,
current active administrator role, device authorization and recent heartbeat.
The target IP comes from the device registry; browser-supplied SSH hosts or users
are not accepted. The SSH server host key is pinned to the key reported over
that device's authenticated agent connection. A different host key fails closed;
an authenticated agent can register its rotated key, which is audited.

Authorization is checked every five seconds while connected. Sessions close on
browser disconnect, SSH exit, revoked device/account access, session expiry,
five minutes without keyboard input, or thirty minutes total. Session open,
failure and close are audited. Terminal input/output is recorded centrally with timestamps, operator identity and replay. See [SSH recordings](SSH-RECORDINGS.md).

## Verify after rollout

1. Wait for the updated Q-Box heartbeat, open its details and click **Open SSH**.
2. Verify the header contains the selected serial and IP; run `hostname` and `id`.
3. Test typing, resizing, `exit` and closing the browser tab.
4. Verify a readonly account cannot call the SSH status or WebSocket endpoint.
5. If unavailable, check agent logs, `qbox-central-ssh.service` and routing to
   the device IP on port 2222. The normal agent heartbeat/OTA remains functional
   if SSH setup fails.
