# Editing device labels

Administrators and superadministrators can edit Naam, Klant and Site from the
selected device's details in Devices or the dashboard. Toestel bewerken opens an
inline form with Opslaan and Annuleren. Blank fields clear stored values.

Changes are saved on Central and immediately update the inventory, dashboard,
customer/site summaries and search filters. Offline and pending devices can also
be edited. Editing labels requires no agent release or device connection.
Agent-reported network, hardware, firmware and authentication fields are outside
this endpoint.

An automatic refresh keeps the current draft. Only fields changed in the form
are submitted, so another administrator's unrelated label update is preserved.
Concurrent changes to the same field use the last successful save.
Responses from refreshes begun before a successful save cannot overwrite its
immediate display. Changing a filter can hide a device whose new labels no longer
match.

PATCH /api/devices/{serial} (also /devices/{serial}) accepts optional name,
customer and site fields. Omitted fields are untouched; null and whitespace-only
values clear a label. Labels support Unicode, have a 255-character limit and
reject embedded control characters. Unknown fields are rejected. The response
contains only serial, labels and updated_at.

The backend verifies the current active user and admin/superadmin role. Successful
changes create device_metadata_updated audit records with the actor, device,
timestamp and old/new values. A no-op creates no audit entry. Existing device
tables are reused; no schema migration or OTA update is required.
