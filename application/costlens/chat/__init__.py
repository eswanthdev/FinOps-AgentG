"""Ask, wherever people work (owner's decision, 1 January 2027).

A question asked in Microsoft Teams (Slack next) is answered by the same planner and query engine as the Ask tab, and shown
as one card: a sentence, a number, a chart, and a link that opens the same view in CostLens.

  answer.py   the one answer every door draws from
  access.py   who is asking, which channel is connected to what, and the record of every question
  teams.py    Microsoft Teams: the token check, reading a message, the card, the reply
  worker.py   takes a question from the queue and answers it

Chat only reads. Nothing is bought, changed or approved from a chat message.
"""
