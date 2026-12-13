# Q-Box production and assignment

The + Productie button replaces the manual Add Device enrollment form. There are
no serial, name, customer, site or model inputs during production.

1. An active admin/superadmin starts production on Central and copies the command
   to a root shell on one new Q-Box.
2. The device uses the existing hardware_hostname function to determine its
   permanent physical Ethernet MAC. Its serial and hostname are the same:
   QBX- followed by the twelve uppercase MAC digits.
3. A short-lived production ticket registers that serial with the same automatic device name and
   customer/site NEW. One ticket binds to one physical serial. Retrying with the
   same ticket and serial reuses its claim; another ticket cannot overwrite an
   existing serial. The MAC is supplied by the device; this is not hardware
   attestation against a privileged client deliberately spoofing its identity.
4. The wrapper runs the normal installer with that automatically determined
   serial, retaining Pi power settings, LoxBerry HTTPS and unique LoxBerry password
   provisioning. No new agent release or OTA is needed.
5. The production page shows progress and the serial, with a printable sticker.
   A pending LoxBerry password keeps the production status pending until applied.
   Authenticated heartbeats recover readiness after a reboot even if the wrapper
   could not send its final receipt; an expired install ticket does not hide a
   completed device.
6. Scan the sticker later, sign in, verify the displayed serial and assign a
   customer and site. NEW and blank values cannot complete assignment.

## Labels and login

/labels?device=QBX-... renders a 62 x 40 mm sticker with serial and a locally
generated SVG QR code. Print at actual size without browser headers/footers.
It does not contain a password, claim token, production ticket or authorization
capability. It encodes only the normal HTTPS /assign?device=... URL.
The label can be reprinted from recent production; customer/site changes do not
require replacing it.

The assignment page requires an active administrator. Microsoft sign-in preserves
an allowlisted local return path in the signed OIDC session, including the serial,
and returns to the assignment after login. Local sign-in works in place.
An assignment checks the previous customer/site values under a row lock; a stale
page receives a conflict instead of replacing another operator's assignment.
The central audit log records the operator and changed values.

## Ticket handling

Production tickets expire after two hours and are stored only as SHA-256 digests.
The installation claim is encrypted with a dedicated derivation from
Q_CENTRAL_SECRET_KEY to make a registration retry possible. The ticket creation
response includes the installation command once; history/status/labels never
return tickets or claims. A revoked operator invalidates their tickets.
Old manual registration/install APIs remain for compatibility.

The root wrapper obtains hardware identification and the legacy installer from
Central over validated HTTPS. It prints the serial and non-secret assignment URL;
HTTP credential response bodies and command arguments are not printed on errors.
Production tokens belong only in the temporary installation command, never on a
box label. Back up the database together with Q_CENTRAL_SECRET_KEY.

Deploy Central from codex/production-assignment, then obtain a fresh production
command for each new Q-Box. Existing enrollments are not renamed or reassigned.
The existing device edit feature remains available for later name/customer/site
changes. Legacy incorrectly named enrollments require explicit operator cleanup;
they are not merged based on MAC automatically.
