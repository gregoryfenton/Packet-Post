# Release checklist

## Candidate checks

- Run `python3 -m unittest discover -s tests -v`.
- Run `go -C b2f-helper test -mod=vendor ./...`.
- Build with `./build-deb.sh` and install the resulting package on a clean Debian or Ubuntu desktop.
- Check first-run setup, terminal mail, attachment sending and B2F reception on a second LinBPQ installation.
- Exercise interrupted sends, duplicate delivery, a large attachment, backup and restore.
- Confirm the BBS operator understands the forwarding behaviour of B2F reception.

## Publication

- Confirm the maintainer details in `build-deb.sh`. Add a contact email if required by the distribution channel.
- Review `LICENSE` and bundled dependency notices before publishing.
- Publish packages for each tested architecture with the changelog and quick-start instructions.
- Share only diagnostic reports intended for publication. Full wire logs and database backups can contain private mail.

## Comparison with Outpost PMM

Packet Post provides a Linux desktop workflow for composing, reading, routing and organizing packet mail, with LinBPQ terminal and B2F attachment support. It includes White Pages import and packet forms. Outpost's Windows-specific integrations and other BBS dialects have not been validated as equivalent.

## Local data locations

Existing installations retain `~/.local/share/pmmlinux/mail.sqlite3` for mail
and settings (or the corresponding `XDG_DATA_HOME` location). Console logs
are stored under `~/.local/state/packet-post/` (or `XDG_STATE_HOME`).
Incomplete B2F journals are retained in the database directory's
`b2f-recovery/quarantine/` folder for manual inspection. Check the BBS
before retrying an unconfirmed send.
