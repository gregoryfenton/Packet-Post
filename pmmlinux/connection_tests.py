"""Test the configured mail services without sending or fetching mail."""
from dataclasses import replace
import poplib
import smtplib

from .bpq import Session


def test_connections(config):
    results = []

    def check(name, action):
        try:
            detail = action() or "Connected"
            results.append((name, True, detail))
        except Exception as exc:
            detail = str(exc)
            if config.password:
                detail = detail.replace(config.password, "[redacted]")
            results.append((name, False, detail))

    def terminal(cfg, fbb=False):
        with Session(cfg, fbb_login=fbb) as session:
            return f"BBS prompt reached ({session.bbs_name or cfg.host})"

    check(f"Terminal {config.port}", lambda: terminal(config))
    if config.b2f_target:
        check(f"FBB {config.b2f_port}", lambda: terminal(replace(config, port=config.b2f_port), True))
    if config.attachment_transport == "smtp":
        def smtp():
            with smtplib.SMTP(config.host, config.attachment_smtp_port, timeout=config.timeout) as client:
                client.ehlo_or_helo_if_needed()
                client.login(config.callsign, config.password, initial_response_ok=False)
            return "Login accepted"
        check(f"SMTP {config.attachment_smtp_port}", smtp)
    if config.attachment_pop_enabled:
        def pop():
            client = poplib.POP3(config.host, config.attachment_pop_port, timeout=config.timeout)
            try:
                client.user(config.callsign)
                client.pass_(config.password)
            finally:
                try:
                    client.quit()
                except (OSError, poplib.error_proto):
                    client.close()
            return "Login accepted"
        check(f"POP3 {config.attachment_pop_port}", pop)
    return results
