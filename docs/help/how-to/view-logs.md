---
title: View the Log Console
summary: Live-tail the application's logs in the browser, filter by level, and download log files.
updated: '2026-11-30'
status: current
audience: admin-staff
------

*Goal: watch the application's logs live while you reproduce a problem,
filter the noise, and grab log files to send to the DRAW team.*

**Prerequisites**

- The **Configuration → Logs** menu

![Log Console](img/logs-console.png)

## Steps

1. Open **Configuration → Logs**.
   The **Log Console** live-tails the application logs. The subtitle shows
   how many log **files** exist and their **total size**.
2. Pick a **File** from the dropdown (e.g. `django.log`) — this selects which
   log stream you're tailing.
3. Set the **Tail** length (how many lines to keep in view, e.g. 500 lines).
4. Filter by **level** with the toggle buttons — **All**, **Critical**,
   **Error**, **Warning**, **Info**, **Debug** — or type in the **Filter
   lines…** box to search the visible stream. Levels are highlighted
   automatically in the terminal.
5. **Pin to top** keeps new lines from scrolling the view; **Pause** stops
   the live stream (useful to scroll back through recent lines).
6. The footer shows the stream state — **Live**, how many lines are in view,
   and the file/size. The stream **reconnects automatically** if the
   connection drops.

## Downloading logs

- **Download file** — grab the currently selected log file.
- **Download all (zip)** — archive every log file at once, handy to attach to
  a support request.

## Working a problem

1. Set the level to **Error** (or **Warning**) and the filter to a relevant
   keyword (a patient ID, a DICOM tag, an endpoint path).
2. Reproduce the action (push a series, run a job, open a page) and watch the
   matching lines appear.
3. Note the timestamp, request path, and status code from the line; include
   the surrounding context (or a **Download all (zip)**) when reporting the
   issue.

## Troubleshooting

**Q: The console shows no lines.**
A: The selected file may simply have no matching lines at the current level —
  switch to **All** and clear the text filter. Also confirm the log file name
  in the dropdown is the active one (the footer shows it).

**Q: Lines stop appearing but the footer still says **Live**.**
A: The stream can pause if the file is being rotated; it reconnects
  automatically. Click **Pause** then **Live** to force a refresh.

## Related

- [Configure the DICOM server](/help/how-to/configure-dicom-server/)
- [System configuration](/help/how-to/system-configuration/)
- [Statistics dashboard](/help/how-to/statistics-dashboard/)
- [Statuses and error messages](/help/reference/statuses-and-errors/)
