# Ask in chat (Microsoft Teams; Slack next)

A question asked in Teams is answered by the same planner and query engine as the Ask tab, and shown as one card: a
sentence, a number, a chart, the largest lines, what moved, and a link that opens the same view in CostLens. Chat only
reads. Nothing is bought, changed or approved from a message.

```text
Teams -> Bot Connector -> POST /api/teams/messages   web function: checks Microsoft's token, reads the message, queues it, answers 200
                                   |
                               chat queue
                                   |
                          chat function: who is asking -> their scope -> the answer (chat/answer.py) -> the card -> reply
```

Teams wants its own reply within 15 seconds and an answer can take longer, so the door only checks and queues.

## Who gets an answer

| Where | Who may ask | Answered with |
|---|---|---|
| A direct message | A person whose work email is a CostLens sign-in that is switched on | Their own role and workspaces, read again at every question |
| A channel or group chat | Anyone there, once a CostLens administrator or approver wrote `@CostLens connect` | The channel's scope: the clouds it was connected to, as a viewer. Never the asker's wider access |

- The sender's email comes from Microsoft (the conversation's member list); it is never typed.
- Messages from any tenant but `TeamsTenantId` are dropped.
- `@CostLens connect aws azure` connects a channel to those clouds (only ones the administrator may open), `@CostLens disconnect` ends it.
- A person limited to some accounts gets no figures in chat: that limit is not applied there yet.
- A question is recorded once (`chat_questions`: who, where, what happened; never its words) and in the audit log (`chat.asked`).
  A message delivered twice is answered once.
- `COSTLENS_CHAT_DAILY` caps the questions a day (default 300).

## The door's checks

The token in `Authorization` is verified in full before the body is used: signed by a key of the Bot Connector
(`login.botframework.com/v1/.well-known/keys`, endorsed for Teams), issuer `https://api.botframework.com`, audience the
bot's app id, within its time, and its `serviceurl` equal to the message's. Replies go only to Microsoft's addresses.
Anything else gets 403. With `TeamsAppId` empty the route answers 404.

## Switching it on

1. In Azure: run [`infrastructure/azure/setup-costlens-teams.ps1`](../../infrastructure/azure/setup-costlens-teams.ps1). It registers
   the bot for one tenant, points it at `https://<site>/api/teams/messages`, switches on the Teams channel, and stores the bot's
   secret in AWS Secrets Manager (`costlens/teams-bot`).
2. On the `costlens` stack: set `TeamsAppId` and `TeamsTenantId`. Only then do the queue, the chat function and its role exist.
3. Make the app package: `python -m costlens teams-app --app-id <id> --site <host>`, and upload the zip in Teams
   (Apps, Manage your apps, Upload an app).

## Code

| File | Does |
|---|---|
| `costlens/chat/answer.py` | The one answer every door draws from: the Ask tab's plan and query results. No amount is computed here |
| `costlens/chat/access.py` | The person behind a sender, channel scope, the record of questions, what a thread last showed |
| `costlens/chat/teams.py` | Token check, reading a message, the Adaptive Card, the reply through the Bot Connector |
| `costlens/chat/worker.py` | One question from the queue to one reply |
| `costlens/chat/teams_app.py` | The Teams app package |

## Not built yet

Slack. The morning note and alerts. Scheduled answers. An MCP server for other agents. Scope narrower than a workspace
(a business group or team). Buttons that approve anything.
