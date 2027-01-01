# Ask in chat (Microsoft Teams and Slack)

A question asked in Teams or Slack is answered by the same planner and query engine as the Ask tab, and shown as one card: a
sentence, a number, a chart, the largest lines, what moved, and a link that opens the same view in CostLens. Chat only
reads. Nothing is bought, changed or approved from a message.

```text
Teams -> Bot Connector -> POST /api/teams/messages   web function: checks Microsoft's token, reads the message, queues it, answers 200
                                   |
                               chat queue
                                   |
                          chat function: who is asking -> their scope -> the answer (chat/answer.py) -> the card -> reply
```

Slack -> POST /api/slack/events (a message, a mention) and /api/slack/actions (a clicked suggestion) take the same path.

Teams wants its own reply within 15 seconds and Slack within 3, and an answer can take longer, so a door only checks and queues.
Teams draws the chart itself. Slack cannot, so the chart is drawn as a picture (`chat/chart.py`, in the site's series colours)
and posted into the same thread after the numbers.

## Who gets an answer

| Where | Who may ask | Answered with |
|---|---|---|
| A direct message | A person whose work email is a CostLens sign-in that is switched on | Their own role and workspaces, read again at every question |
| A channel or group chat | Anyone there, once a CostLens administrator or approver wrote `@CostLens connect` | The channel's scope: the clouds it was connected to, as a viewer. Never the asker's wider access |

- The sender's email comes from Microsoft (the conversation's member list) or from Slack (`users.info`); it is never typed.
- Messages from any tenant but `TeamsTenantId`, and from any Slack workspace or app but `SlackTeamId` and `SlackAppId`, are dropped.
- In Slack a question is a direct message to the app or a mention of it. It reads no other message, and never answers its own.
- `@CostLens connect aws azure` connects a channel to those clouds (only ones the administrator may open), `@CostLens disconnect` ends it.
- A person limited to some accounts gets no figures in chat: that limit is not applied there yet.
- A question is recorded once (`chat_questions`: who, where, what happened; never its words) and in the audit log (`chat.asked`).
  A message delivered twice is answered once.
- `COSTLENS_CHAT_DAILY` caps the questions a day (default 300).

## The doors' checks

The token in `Authorization` is verified in full before the body is used: signed by a key of the Bot Connector
(`login.botframework.com/v1/.well-known/keys`, endorsed for Teams), issuer `https://api.botframework.com`, audience the
bot's app id, within its time, and its `serviceurl` equal to the message's. Replies go only to Microsoft's addresses.
Anything else gets 403. With `TeamsAppId` empty the route answers 404.

Slack signs every request with the app's signing secret: HMAC-SHA256 over `v0:<timestamp>:<raw body>`. The signature is compared in
constant time on the raw body, and a request more than five minutes old is refused. Slack's one-time address check is answered
only when it is signed too. With `SlackTeamId` empty both routes answer 404. Text from the bill (a service's name) is escaped, so
it can never become a link or a mention in a message.

## Switching Teams on

1. In Azure: run [`infrastructure/azure/setup-costlens-teams.ps1`](../../infrastructure/azure/setup-costlens-teams.ps1). It registers
   the bot for one tenant, points it at `https://<site>/api/teams/messages`, switches on the Teams channel, and stores the bot's
   secret in AWS Secrets Manager (`costlens/teams-bot`).
2. On the `costlens` stack: set `TeamsAppId` and `TeamsTenantId`. Only then do the queue, the chat function and its role exist.
3. Make the app package: `python -m costlens teams-app --app-id <id> --site <host>`, and upload the zip in Teams
   (Apps, Manage your apps, Upload an app).

## Switching Slack on

1. Make the manifest: `python -m costlens slack-app --site <host>`. At api.slack.com/apps: Create New App, From a manifest, paste it,
   then Install to Workspace. The app asks for six scopes: hear a mention and a direct message, reply, post the chart, read the
   asker's email. Slack will say the request address is not verified yet; that comes in step 4.
2. Store the two secrets: run [`infrastructure/slack/store-costlens-slack-secrets.ps1`](../../infrastructure/slack/store-costlens-slack-secrets.ps1).
   The signing secret goes to `costlens/slack-signing` (the web function reads it), the bot token to `costlens/slack-bot` (only the
   chat function reads it).
3. On the `costlens` stack: set `SlackTeamId` and `SlackAppId`.
4. In the Slack app, Event Subscriptions: press Retry next to the request address. It turns to Verified.

The agent panel in Slack (its own entry point and suggested prompts) needs a paid Slack plan and is not in the manifest yet.

## Code

| File | Does |
|---|---|
| `costlens/chat/answer.py` | The one answer every door draws from: the Ask tab's plan and query results. No amount is computed here |
| `costlens/chat/access.py` | The person behind a sender, channel scope, the record of questions, what a thread last showed |
| `costlens/chat/teams.py` | Token check, reading a message, the Adaptive Card, the reply through the Bot Connector |
| `costlens/chat/slack.py` | Signature check, reading an event or a click, the blocks, the reply through the Web API |
| `costlens/chat/chart.py` | The answer's chart as a picture, for Slack |
| `costlens/chat/worker.py` | One question from the queue to one reply |
| `costlens/chat/teams_app.py`, `slack_app.py` | The Teams app package; the Slack app manifest |

## Not built yet

The morning note and alerts. Slack's agent panel. Scheduled answers. An MCP server for other agents. Scope narrower than a workspace
(a business group or team). Buttons that approve anything.
