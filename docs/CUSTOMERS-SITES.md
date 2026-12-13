# Customers, sites and device locations

Q-Central now has a registry under **Klanten/Sites**. Startup creates only the
**Q-Home** and **NEW** customers, idempotently. NEW is the staging customer for a
produced box ready for deployment; it has no physical site and no invented map pin.

## Workflow

1. A manager creates the customer on Klanten/Sites.
2. A manager or installer creates a site under that customer, with the full physical
   address and WGS84 map coordinates. Click the building on the map, enter coordinates,
   or use the installer's current browser position while on the site.
3. Add device and Toestel bewerken select existing customers and sites from dropdowns.
   The QR assignment page uses the same lists. Changing customer resets the site selection.
4. Production starts devices under NEW with no site. Scanning the box sticker after
   production lets an authenticated installer select the deployment customer/site.

Sites appear on an OpenStreetMap/Leaflet map with their devices and status.
IP suggestions can be shown separately in orange for devices without a registered
site. The site list is available even when map tiles cannot load.
Browser location access requires HTTPS, permission from the browser, and the updated
Caddy Permissions-Policy allowing geolocation for this origin only.

Customers and sites can be renamed; existing device labels are updated in the
same transaction to preserve the existing Portal API's customer/site name contract.
Q-Home can be renamed from the Customers panel; startup does not recreate its old name.
NEW keeps its reserved staging identity and cannot be renamed or removed. A site with assigned devices
and a customer with sites or devices cannot be removed. Site ownership cannot be
changed to another customer: create a new site and reassign the devices.

## Existing installations and rollout

The Customer and Site tables are additive. No existing Device columns, tokens,
jobs or enrollments are dropped. Existing free-text labels remain visible but are
not silently turned into real clients or fabricated addresses. Create the actual
sites and reassign these devices. Future assignments must pass registry validation,
including /api/serials, /api/devices/add, /api/devices/add-command, PATCH device and
QR assignment. The proxy-stripped routes enforce the same checks.

Deploy Central's backend, frontend and Caddy configuration together. Central startup
creates the registry tables for SQLite and PostgreSQL. Registration scripts must
supply an existing customer/site pair (or NEW with no site).
Use the normal reviewed agent release process to package and roll out the agent
changes; updating Central alone does not update agents already deployed.

## Agent IP suggestion

The agent calls https://ipwho.is/ from the device itself to locate its public egress
IP. It does not geolocate its private LAN/ZeroTier IP or Central's address.
The result includes approximate coordinates, city, region, country, IP and observation
time. Successful results are cached for six hours per process, failures for fifteen
minutes. Provider/network failures return no suggestion and do not interrupt
heartbeat, SSH synchronization or OTA job handling. A restart resets the cache.
The IP provider requires outbound HTTPS; VPN/carrier routing may locate the egress
point rather than the building. Provider documentation: https://ipwhois.io/documentation.

Set `"location_lookup_enabled": false` in /etc/qbox-agent/config.json to disable
the external lookup on a box. No device serial, customer, address or token is sent
to the provider. The provider inherently sees the box's public egress IP.

Central validates suggestion coordinates, public IP, source and observation time;
data older than 48 hours is discarded. Suggestions never create a site, choose a
customer or overwrite an installer's confirmed assignment. The installer explicitly
selects a registered site and may correct its address/pin in Klanten/Sites.
No external address geocoder is needed: the full address and map position are
entered/confirmed by the installer.

## Verification

CI runs backend registry/enrollment/metadata/production tests, agent lookup/cache/
failure tests, frontend mapping tests, a production Vite build and Chromium checks
of site creation, dropdown device editing/addition and installer QR assignment.
