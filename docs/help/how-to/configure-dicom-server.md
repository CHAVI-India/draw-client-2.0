---
title: Configure the DICOM server
summary: Start and stop the built-in DICOM service, tune its network/storage/security settings, and control which senders are allowed.
updated: '2026-12-06'
status: current
audience: admin-staff
------

*Goal: operate DRAW's built-in DICOM SCP service — start/stop it, verify
storage and transaction health, and adjust its configuration so your site's
modalities can push CT series to it.*

**Prerequisites**

- The **Configuration → DICOM Configuration** menu (admin/staff permission)

![DICOM Server Dashboard](img/dicom-server-dashboard.png)

## Dashboard

Open **Configuration → DICOM Configuration** to reach the **DICOM Server
Dashboard**:

- **Service Status** — the service's **AE Title** (e.g. `DRAW_SCP`), the
  **Network** endpoint (e.g. `0.0.0.0:11112`), **Uptime**, and **Active
  Connections**. Use **Start Service** (or Stop/Restart) to control the
  service.
- Summary cards — **Total Connections**, **Files Received** (average size),
  **Storage Used** (against the configured limit), **Total Errors**.
- **Transaction Statistics (Last 24 Hours)** — Total / Success / Failed /
  C-STORE / C-ECHO counts.
- **Recent Transactions** — the latest C-STORE/C-ECHO transactions
  (**View All** for the full log).
- **Quick Actions** — Patient List, Query Remote Nodes, Remote Nodes,
  Retrieve Jobs, Send Files (C-STORE).
- **Remote DICOM Nodes** — configured remote PACS with their direction
  (in/out AE titles), capabilities, and status
  ([Query a remote PACS](/help/how-to/query-remote-pacs/)).

An **Auto-refresh** checkbox keeps the page live while you monitor an
incoming transfer.

## Configuration

Open the **Configuration** button (top-right) for the full settings page
(**Back to Dashboard** returns you):
![DICOM Server Configuration](img/dicom-server-config.png)

The settings, top to bottom:

| Section | Key settings |
|---|---|
| **Service Status** | **Auto-start Service** — start the DICOM service when the app starts |
| **Network Configuration** | **AE Title** (max 16 chars, uppercase alphanumeric), **Host**, **Port** (default 11112), **Max Associations**, **Max PDU Size**, **Network / ACSE / DIMSE Timeout** (seconds) |
| **Storage Configuration** | **Storage Structure** (e.g. *Series UID — Organized by Patient/Study/Series hierarchy*), **File Naming Convention**, **Max Storage Size (GB)**, **Storage Retention Days**, **Enable Storage Cleanup** |
| **Security & Access Control** | **Require Calling AE Validation** (only allowed AE titles can connect), **Require IP Validation** + **Allowed IP Addresses** (comma-separated IPs/CIDR ranges) |
| **DIMSE Services** | which services are enabled: **C-ECHO**, **C-STORE**, **C-FIND**, **C-MOVE**, **C-GET** |
| **Query/Retrieve Configuration** | **Max Query Results** for C-FIND |
| **Storage SOP Classes** | which DICOM image classes are accepted (CT, MR, RT Structure Set, RT Plan, RT Dose, Secondary Capture) |
| **Logging & Monitoring** | **Logging Level**, **Log Connection Attempts**, **Log Received Files**, **Enable Performance Metrics** |
| **Validation Settings** | **Validate DICOM on Receive**, **Reject Invalid DICOM** |

Save with **Save Configuration**. After saving, restart the DICOM service for
network and protocol settings (AE Title, Host/Port, DIMSE services, SOP
classes, timeouts) to take effect — for example `docker compose restart
dicom-scp` in Docker or `systemctl restart dicom-service` under systemd.

> **Note:** the storage *folder* is set from System Configuration, not here —
> see [System configuration](/help/how-to/system-configuration/).
>
> The server accepts **all standard DICOM transfer syntaxes** (Implicit/Explicit
> VR, JPEG, JPEG-LS, JPEG 2000, RLE, MPEG4) — there is no per-syntax setting.

## Controlling who can push (AE titles)

Incoming connections are validated against configured remote nodes
(previously "Allowed AE Titles" — that management is now merged into Remote
Nodes). Manage them on the **Remote DICOM Nodes** page:
![Remote DICOM Nodes](img/dicom-server-ae-titles.png)

- **Add Remote Node** — configure a PACS/modality: host:port, direction
  (incoming and/or outgoing), the AE titles used in each direction
  (IN/OUT), and capabilities.
- Per node: **Test Connection** (sends C-ECHO), **Edit**, **Delete**,
  **Send Files** (C-STORE to that node).

If a modality's push fails with an association error, first confirm its
calling AE title is allowed here (and that **Require Calling AE Validation**
is on).

## Troubleshooting

**Q: **Start Service** fails or the service drops.**
A: Check that the port is free (the endpoint is shown in Service Status) and
  review the [Log Console](/help/how-to/view-logs/). On a fresh install,
  **Auto-start Service** is off — enable it if you want the service to come
  up with the app.

**Q: A modality can't associate.**
A: In order: (1) calling AE title allowed (Remote Nodes), (2) IP allowed if
  **Require IP Validation** is on, (3) port reachable, (4) after changing any
  network/protocol setting, the service was restarted — then check the DICOM
  server log for the association rejection reason.

**Q: **Total Errors** is climbing.**
A: Open **Recent Transactions → View All** to see which transactions failed
  and why, then check the DICOM server's own log via the
  [Log Console](/help/how-to/view-logs/).

## Related

- [Query a remote PACS](/help/how-to/query-remote-pacs/)
- [System configuration](/help/how-to/system-configuration/)
- [View the Log Console](/help/how-to/view-logs/)
- [Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
