# Cleanup rules

Rules are `*.json` files in `<data folder>/cleaner/rules/` (or the rules directory chosen
in settings), read in file name order.
Rules added in the app go to `default.json`.

After an apply or resume in the app, **Archive rule** moves the rules applied to
`<data folder>/cleaner/archived.json`. On the Rules or Apply tab you can also right-click rules that
have 0 changes and choose **Archive**. Archived rules are not loaded or shown. To bring
one back, move its entry into a file in the rules directory (with a name no other rule has).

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
| `unread`, `in_inbox`, `starred` | `true` / `false` | state when scraped, plus the cleaner's own changes |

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

Drafts, and messages you excluded in the app. These are also left alone unless you
untick their box in settings:

- **Protect sent emails and threads you wrote in**
- **Protect chats**. A chat you wrote in is still covered by the box above.

Mail already in Trash or Spam is never changed,
and is left out of lists and counts. Untick **Ignore trashed emails** in
settings to include mail in Trash.

**Starred mail is not protected by itself.** Add `"starred": false` to a rule to leave it
alone. With **Always add Starred filter to new rules** ticked in settings (the default),
rules made in the app start with that filter.

`body_contains` reads message bodies, so it is much slower than the other conditions
(around 20 seconds on a 130,000-message mailbox).

Unknown keys and bad values are errors, and one bad file stops the whole plan.

## Apply and undo

`preview` changes nothing. `apply` (or the app's Apply tab) shows the plan and asks before
changing anything. What each action does:

| Action | In Gmail | Undo |
|---|---|---|
| `trash` | adds Trash, removes Inbox | removes Trash; back to the inbox only if it was there |
| `archive` | removes Inbox | adds it back |
| `label:<name>` | adds the label, creating it first if needed | removes it (the label itself stays) |
| `mark_read` | removes Unread | adds it back |

Label names are matched without regard to case when applying. A rule can't add one of
Gmail's own labels (such as `Spam` or `Important`). See the README for the details.
