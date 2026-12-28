# Cleanup rules

Rules are `*.json` files in `<data folder>/cleaner/rules/` (or the rules directory chosen
in settings), read in file name order.
Rules added in the app go to `default.json`.

```json
{
  "rules": [
    {
      "name": "Old store promos",
      "match": {
        "from_domain": ["shop.example.com"],
        "category": "promotions",
        "older_than_days": 365
      },
      "unless": [{ "subject_contains": ["order", "receipt"] }],
      "actions": ["trash"]
    },
    {
      "name": "Newsletters",
      "match": { "from": ["news@example.org"] },
      "actions": ["label:Newsletters", "archive"]
    }
  ]
}
```

Each rule has a unique `name`, a `match`, `actions`, and optionally `unless`.

## Conditions (`match`, and each entry of `unless`)

All conditions in one object must hold. Where a list is given, any one entry is enough.
A rule leaves a message alone if **any** `unless` entry matches it. Text is compared
without regard to case.

| Key | Value | Matches |
|---|---|---|
| `from` | text or list | exact sender address |
| `from_domain` | text or list | that domain and its subdomains |
| `subject_contains` | text or list | part of the subject |
| `body_contains` | text or list | part of the plain-text body, or the HTML if there is none |
| `category` | `personal`, `social`, `promotions`, `updates`, `forums` | Gmail's category |
| `label` | label name or list | your Gmail labels (name is case-sensitive) |
| `older_than_days`, `newer_than_days` | whole number | age of the message |
| `larger_than_kb` | whole number | message size |
| `unread`, `in_inbox` | `true` / `false` | state when last scraped |

## Actions

| Action | Effect | Frees storage |
|---|---|---|
| `trash` | move to Trash; must be the only action | yes, once Trash empties |
| `archive` | remove from the inbox | no |
| `label:<name>` | add a label | no |
| `mark_read` | mark as read | no |
| `keep` | no rule may touch the message; must be the only action | |

## When rules overlap

`keep` beats everything, then `trash` replaces other actions, then the rest combine.

## Always left alone

Starred, sent, drafts, chats, any thread you wrote in, and messages you excluded in
the app. Mail already in Trash or Spam is ignored.

`body_contains` reads message bodies, so it is much slower than the other conditions
(around 20 seconds on a 130,000-message mailbox).

Unknown keys and bad values are errors, and one bad file stops the whole plan.
