"""Email to one person through Amazon SES, from the address set for this site (COSTLENS_MAIL_FROM).

Used to ask a resource owner to confirm a change. While the AWS account's SES is in test mode (the sandbox), both the sender and
the recipient must be addresses verified in SES; a message to any other address is refused by AWS and reported as not sent."""
from __future__ import annotations

import os
import re

ADDRESS = re.compile(r"[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}")


def sender() -> str:
    found = os.environ.get("COSTLENS_MAIL_FROM", "").strip()
    return found if ADDRESS.fullmatch(found) else ""


def client():
    import boto3
    from botocore.config import Config
    return boto3.client("sesv2", region_name=os.environ.get("AWS_REGION", "us-east-1"), config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 2}))


def send(to: str, subject: str, text: str, ses=None) -> str | None:
    """Send one plain-text email. None when sent, else a short reason a person can act on."""
    if not sender():
        return "Email is not switched on for this site."
    if not ADDRESS.fullmatch(to or ""):
        return "The owner is not an email address."
    try:
        (ses or client()).send_email(FromEmailAddress=f'"CostLens" <{sender()}>', Destination={"ToAddresses": [to]},  # shown as CostLens in the inbox
                                     Content={"Simple": {"Subject": {"Data": subject[:200], "Charset": "UTF-8"}, "Body": {"Text": {"Data": text, "Charset": "UTF-8"}}}})
        return None
    except Exception as exc:  # noqa: BLE001 - reported to the person, never raised
        name = getattr(exc, "response", {}).get("Error", {}).get("Code", type(exc).__name__)
        if name == "MessageRejected":
            return f"AWS did not send it. While email is in test mode, {to} must first be verified in Amazon SES."
        return f"AWS did not send it ({name})."
