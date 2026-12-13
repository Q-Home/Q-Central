# Production installer route and completion fix

The production wrapper already calls the full Q-Box installer after registering
the MAC-derived serial. The failing public installer request was caused by the
production Caddy configuration: handle_path /api/* strips /api before forwarding
to FastAPI. The enrollment router had only /api/devices/install.sh and lacked
/devices/install.sh. The remaining PATCH /devices/{serial} metadata route treated
install.sh as a serial, resulting in HTTP 405 with Allow: PATCH.

The enrollment router now exposes both original and stripped routes for installer
download, add, add-command and delete. The proxy configuration stays the same.

Production first downloads and validates the full installer, before registering a
new serial. An unavailable installer/release no longer leaves a new partial
registration. HTTP failures display the endpoint and status without printing
HTTP response bodies, production tokens or installation claims.

The complete path is:
- derive the permanent Ethernet MAC serial and matching device name/hostname;
- create the device on Central with customer/site NEW and a claim token;
- run the full installer: identity, Pi power settings, LoxBerry HTTPS, ZeroTier,
  agent download/checksum/installation and systemd services;
- provision/authenticate the agent to Central and send its heartbeat;
- set the unique LoxBerry credentials and activate the encrypted browser secret;
- confirm production completion, then enable sticker printing;
- scan the sticker later to sign in and assign customer/site only.

Label generation and assignment for production devices require production ready
status. They do not perform device enrollment or install an agent.

For a box already registered by the failed wrapper, deploy this Central fix and
rerun the SAME original production command while its ticket is valid (two hours).
Its serial and claim are reused. Do not start a new production run for that
already registered serial. An expired ticket requires operator recovery; this
change does not delete or silently replace registrations.

The integration test passes requests through /api prefix stripping, executes the
real agent provision/heartbeat Python functions against the real API, and runs
the password preparation/activation endpoints. Physical setup commands are mocked
in CI; the delivered installer is checked for those steps.
