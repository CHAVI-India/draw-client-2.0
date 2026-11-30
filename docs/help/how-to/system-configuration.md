---
title: System configuration
summary: Point the client at the DRAW API, set the DICOM datastore folder, and tune which series get processed.
updated: '2026-11-30'
status: current
audience: admin-staff
------

*Goal: configure the site-level settings that connect this DRAW client to the
DRAW API server, define where DICOM data lives on disk, and control which
series the pipeline touches.*

**Prerequisites**

- The **Configuration → Configuration** menu (the *System Configuration* page;
  editing requires the change-system-configuration permission)
- The API credentials issued for your site (base URL, client ID, tokens)

![System Configuration](img/config-system.png)

> **Note:** this screenshot is from an earlier UI revision; the fields below
> match the current page.

## Sections

### DRAW API Configuration

- **Draw base url** — the base URL of the DRAW API server (must end with `/`,
  e.g. `https://draw.chavi.ai/`).
- **Client id** — the client ID issued for your center. **Case-sensitive:** it
  must exactly match what was entered on the server, or you won't see your
  center's data.

### API Endpoints

The individual endpoints (upload, status, download, notify, token-refresh).
Defaults are correct for the standard API; use **Show Default Values** to
reset a field. Only change these if the API team tells you to.

### Authentication

- **Draw bearer token** and **Draw refresh token** — issued by the DRAW API
  server. Tokens are stored encrypted; leave a field blank to keep the
  existing token (the **✓ Token Set** badge shows when one is present).
- **Draw bearer token validity** — the date/time the bearer token expires.

### Storage & processing

- **DICOM folder** (`folder_configuration`) — the full path where the client
  reads DICOM from and exports RT structure files to (default `/app/datastore`
  for docker installs). This is also the storage path used by the DICOM
  server (see [Configure the DICOM server](/help/how-to/configure-dicom-server/)).
- **Data pull start datetime** — the system only copies DICOM data created or
  modified *after* this date/time.
- **Study-date based filtering** (optional) — when checked, the export task
  filters out studies whose *study date* (read from DICOM metadata) is before
  the pull-start date above.
- **Exclude localizer series** (default on) — skip scanograms / surveys /
  scouts / topograms so they aren't sent for autosegmentation.
- **Exclude secondary capture** (default on) — skip secondary-capture images
  (which can report a CT/MR/PT modality but aren't diagnostic images).

Save the form to apply. Changes take effect for subsequent processing; the
API health pill in the top-right reflects connectivity to the configured API.

## Troubleshooting

**Q: The API health pill says **API: Error** / **Offline**.**
A: Verify **Draw base url** (trailing slash required) and **Client id**
  (case-sensitive). Then confirm the **bearer token** is present and not past
  its **validity** date — refresh it with the refresh token and update the
  validity. See also [Statuses and error
  messages](/help/reference/statuses-and-errors/).

**Q: New studies aren't being picked up from the folder.**
A: Check the **Data pull start datetime** — files created/modified before it
  are ignored. Also confirm the **DICOM folder** path is correct and readable
  by the service.

**Q: I see unexpected series being processed.**
A: If scout/localizer or secondary-capture images are reaching the pipeline,
  make sure **Exclude localizer series** and **Exclude secondary capture** are
  both checked.

## Related

- [Configure the DICOM server](/help/how-to/configure-dicom-server/)
- [Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
- [How the DRAW pipeline works](/help/explanation/how-the-pipeline-works/)
- [Statuses and error messages](/help/reference/statuses-and-errors/)
