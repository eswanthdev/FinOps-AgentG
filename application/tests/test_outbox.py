"""Owner emails are written down before they are sent: sent once, tried again when sending fails, never lost with a stopped host."""
import sqlite3
from datetime import datetime, timedelta, timezone

from costlens import outbox, shared_store
from costlens.store import SCHEMA
from tests.test_serverless import S3

NOW = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)


def db():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.executescript(SCHEMA)
    return conn


def test_the_same_email_is_written_once_and_sent_once():
    conn, sent = db(), []
    first = outbox.queue(conn, "owner@example.com", "Can this go ahead?", "link", "owner", "coh-1", "token-hash", NOW)
    again = outbox.queue(conn, "owner@example.com", "Can this go ahead?", "link", "owner", "coh-1", "token-hash", NOW)
    assert first == again and conn.execute("SELECT COUNT(*) FROM mail_outbox").fetchone()[0] == 1
    send = lambda *mail: sent.append(mail)
    assert outbox.deliver(conn, send, now=NOW)["sent"] == 1
    assert outbox.deliver(conn, send, now=NOW + timedelta(hours=5))["sent"] == 0 and len(sent) == 1
    assert conn.execute("SELECT body FROM mail_outbox").fetchone()[0] == ""  # the one-time link is not kept once sent


def test_a_failed_email_is_tried_again_later_with_its_reason():
    conn, answers = db(), ["AWS did not send it (Throttling).", None]
    outbox.queue(conn, "owner@example.com", "s", "link", "owner", "coh-1", "k", NOW)
    done = outbox.deliver(conn, lambda *_: answers.pop(0), now=NOW)
    assert done["failed"] == 1 and "Throttling" in next(iter(done["problems"].values()))
    assert outbox.deliver(conn, lambda *_: None, now=NOW + timedelta(minutes=1))["sent"] == 0  # not before its wait
    assert outbox.deliver(conn, lambda *_: None, now=NOW + timedelta(minutes=6))["sent"] == 1
    assert outbox.waiting(conn) == {"waiting": 0, "given_up": 0}


def test_an_email_that_never_goes_is_given_up_after_eight_tries_and_its_link_dropped():
    conn = db()
    outbox.queue(conn, "owner@example.com", "s", "link", "owner", "coh-1", "k", NOW)
    moment = NOW
    for _ in range(outbox.MAX_ATTEMPTS):
        outbox.deliver(conn, lambda *_: "refused", now=moment)
        moment += timedelta(hours=4)
    assert outbox.waiting(conn) == {"waiting": 0, "given_up": 1}
    assert conn.execute("SELECT body FROM mail_outbox").fetchone()[0] == ""


def test_two_hosts_never_send_the_same_email(tmp_path):
    s3 = S3()
    one, two = (shared_store.SharedState("s3://state-bucket/app/costlens.sqlite", s3) for _ in range(2))
    a = shared_store.connect(tmp_path / "a.sqlite", one)
    outbox.queue(a, "owner@example.com", "s", "link", "owner", "coh-1", "k", NOW)
    a.flush()
    b = shared_store.connect(tmp_path / "b.sqlite", two)
    sent = []
    outbox.deliver(a, lambda *m: sent.append("a"), now=NOW)
    a.flush()
    outbox.deliver(b, lambda *m: sent.append("b"), now=NOW)
    assert sent == ["a"]
