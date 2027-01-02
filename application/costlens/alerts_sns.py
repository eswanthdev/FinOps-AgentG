"""Email alerts through one SNS topic. Each address is its own subscription that only receives messages addressed to it.

AWS sends every new address one confirmation email; until the link in it is clicked, nothing is delivered there.
Without COSTLENS_ALERT_TOPIC nothing is sent and the page says so.
"""
from __future__ import annotations

import json
import os


def topic() -> str:
    return os.environ.get("COSTLENS_ALERT_TOPIC", "").strip()


def client():
    import boto3
    from botocore.config import Config
    return boto3.client("sns", region_name=topic().split(":")[3], config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 3}))


def states(sns, arn: str) -> dict:
    """Each subscribed address: "confirmed" or "waiting" for the click in AWS's confirmation email."""
    found, token = {}, None
    while True:
        page = sns.list_subscriptions_by_topic(TopicArn=arn, **({"NextToken": token} if token else {}))
        for s in page.get("Subscriptions", []):
            if s.get("Protocol") == "email":
                found[s["Endpoint"].lower()] = "confirmed" if s["SubscriptionArn"].startswith("arn:") else "waiting"
        token = page.get("NextToken")
        if not token or len(found) > 2000:
            return found


def subscribe(sns, arn: str, emails, known: dict) -> None:
    for email in emails:
        if email not in known:
            sns.subscribe(TopicArn=arn, Protocol="email", Endpoint=email, Attributes={"FilterPolicy": json.dumps({"to": [email]})}, ReturnSubscriptionArn=True)


def sender(sns, arn: str):
    def send(email: str, subject: str, text: str) -> bool:
        sns.publish(TopicArn=arn, Subject=subject[:100], Message=text, MessageAttributes={"to": {"DataType": "String", "StringValue": email}})
        return True
    return send
