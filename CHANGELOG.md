# Changelog

## 1.0.0rc2

- Preserve incomplete B2F recovery journals in a local quarantine directory.
- Validate and migrate a staged database copy before restoring it.
- Match B2F messages across folders and refresh saved mail summaries from current message states.
- Accept additional White Pages callsign formats and spacing.
- Preserve existing records when a rename conflicts with another record.
- Check that configured terminal and raw FBB ports differ.
- Retain the legacy database location for existing installations. Console logs use the Packet Post state directory.

## 1.0.0rc1

- Add guided first-run setup and an optional terminal connection test.
- Offer B2F reception during ordinary mail checks after one-time consent.
- Show attachment indicators and upgrade text-only messages with complete B2F copies.
- Add database backup and restore, including a backup before restoration.
- Add a native Debian package builder and standalone diagnostic command.
- Add connection tests, a persistent mail summary and an example inbox screenshot.
- Add timestamped source snapshots for rollback before project edits.

## 0.2.0

- Linux desktop mail client with LinBPQ terminal access, B2F attachments, address book and message tools.
