# Time & number display

The application works in UTC internally: stored timestamps, logs, API responses and calculations. The interface shows
times and numbers in the format of your browser: its language, time zone, and decimal and thousands separators. There
is no setting for this.

- Without JavaScript, or for an invalid value, a time stays in UTC, for example `2026-01-02 13:04:05 UTC`.
- Hovering over a formatted time shows the ISO value in UTC.
- Charts and the quota usage chart use the same formats; quota sizes appear in binary units (KiB, MiB, GiB).
- The log lines under *Logs* are shown unchanged. They come from DMS and contain its own time stamps as text.
- The API always returns UTC.
