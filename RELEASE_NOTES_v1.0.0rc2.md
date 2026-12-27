# Packet Post v1.0.0rc2 Release Notes

## B2F Helper & Packaging
- Fixed the Go concurrency race in GetInboundAnswer and switched temp-file writes to atomic saves in b2f-helper/main.go and b2f-helper/main_test.go.
- Updated b2f-diagnose.py and build-deb.sh (maintainer metadata, vendored licence staging, and release checks).
- Confirmed b2f-helper/packetpost-b2f builds as a statically linked x86-64 ELF binary and remains ignored by .gitignore.

## White Pages Parser
- Added handling for SPECIAL callsigns, comma-delimited QTH entries, and name/postal token ordering in pmmlinux/whitepages.py.

## 7+ & Storage Guards
- Preserved raw_body with a latin-1 fallback in pmmlinux/features_ui.py (reassemble()) and pmmlinux/app.py (_has_7plus_payload()) to avoid high-ASCII loss during 7+ reassembly and detection.
- Guarded empty fields in Store.update() (pmmlinux/store.py) so no-op updates do not execute invalid SQL.

## Regression Tests & Verification
- Added tests/test_store_update_noop.py and tests/test_journal_truncated_poll.py.
- Verified all 66 Python unit tests and go -C b2f-helper test -race -mod=vendor ./... with Go 1.27.5.
