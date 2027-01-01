"""The Slack app manifest: what you paste at api.slack.com/apps ("Create New App", "From a manifest"). It holds no secret.

  python -m costlens slack-app --site costlens.example.com --out costlens-slack-manifest.json

The scopes are the least the app needs: hear a mention and a direct message, reply, post the chart picture, and read the
asker's email to find their CostLens sign-in. It reads no channel history and joins no channel by itself.
"""
from __future__ import annotations

import re

_HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
SCOPES = ("app_mentions:read", "chat:write", "files:write", "im:history", "users:read", "users:read.email")
EVENTS = ("app_mention", "message.im")


def manifest(site: str) -> dict:
    if not _HOST.fullmatch(site or ""):
        raise ValueError("Give the CostLens address as a host name, for example costlens.example.com.")
    return {
        "display_information": {"name": "CostLens", "description": "Ask about your cloud cost and get the number, a chart and the reason.",
                                "background_color": "#14163a"},
        "features": {"bot_user": {"display_name": "CostLens", "always_online": True},
                     "app_home": {"home_tab_enabled": False, "messages_tab_enabled": True, "messages_tab_read_only_enabled": False}},
        "oauth_config": {"scopes": {"bot": list(SCOPES)}},
        "settings": {"event_subscriptions": {"request_url": f"https://{site}/api/slack/events", "bot_events": list(EVENTS)},
                     "interactivity": {"is_enabled": True, "request_url": f"https://{site}/api/slack/actions"},
                     "org_deploy_enabled": False, "socket_mode_enabled": False, "token_rotation_enabled": False},
    }
