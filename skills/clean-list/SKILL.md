---
name: clean-list
description: Turn messy email list exports (CSV from HubSpot, Mailchimp, Substack, Beehiiv, Paragraph, ConvertKit, Klaviyo, a CRM or a spreadsheet) into one send-ready list — find the email column, merge several files, dedupe across them, fix obvious typos, verify every address for free with openbounce, and write a clean CSV plus a removed CSV with the reason for each removal. Use when the user wants to clean, scrub, dedupe, combine or prepare a mailing list before a send, or reduce their bounce rate. For checking a few addresses use verify-emails.
---

# Cleaning a List

## Initial Response

When this skill is first invoked without files, respond only with:

> Point me at your list exports (one file or a folder) and I'll hand back a send-ready list plus everything I removed and why. Nothing is ever emailed.

Do not provide any other information until the user gives you files.

## Hard rules

1. **Never modify or delete the user's original files.** Write new files next to them in a `cleaned/` folder.
2. **Never drop an address silently.** Everything removed goes into `removed.csv` with a `removed_reason`.
3. **`unknown` is kept, not removed** (see the `verify-emails` skill for why). Put it in the clean list with its status so the user can decide.
4. **Keep every other column** (name, tags, signup date…) from the first file the address appeared in. Add `sources` listing every file it was found in.
5. **Don't print the list in chat.** Report counts and samples of at most 5 rows.

## Workflow

### 1. Inspect

For each file: row count, the email column (look for `email`, `Email Address`, `E-mail`, `subscriber_email`; if unclear, show the headers and ask), and any status column such as `unsubscribed`, `bounced`, `cleaned`, `status`.

**Previous bounces are the best evidence there is.** If the user has bounce emails (a folder of .eml files, or a mail connector you can search for "Undeliverable" / "Mail Delivery"), run `openbounce bounce <folder>` first and remove every `bounced_mailbox_not_found` with reason `previously_bounced`. This works even where port 25 is blocked.

**Unsubscribed and previously bounced people are removed first**, before verification, with reasons `unsubscribed` / `previously_bounced`. Mailing them again is the fastest way to get flagged as spam.

### 2. Combine and dedupe

Lowercase and trim addresses, then dedupe across all files. Report: total rows → unique addresses, and how many appeared in more than one source.

### 3. Verify

Write the unique addresses to `cleaned/to_verify.csv` (`email` column). If `openbounce` isn't installed, run `curl -fsSL https://raw.githubusercontent.com/levychain/openbounce/main/install.sh | sh` first. Then:

```bash
openbounce csv cleaned/to_verify.csv -o cleaned/verified.csv
```

Run it in the background for big lists. It's deliberately polite to mail servers, so big lists take hours, not minutes. Time the first ~200 results, extrapolate, and tell the user the estimate. Also tell them it resumes if interrupted: running the same command again continues where it stopped.

**Check the first ~200 results before letting it run.** If more than half are `unknown`, stop and switch to the `ask-openbounce` skill: the machine can't reach mail servers properly, and the full run would be wasted.

### 4. Split

From `verified.csv`:

- **`cleaned/send_ready.csv`** — `deliverable`, plus `unknown`, plus `risky/accept_all` (with a `status` column so the user can filter)
- **`cleaned/removed.csv`** — `undeliverable`, `risky/disposable`, unsubscribed, previously bounced, each with `removed_reason`
- **`cleaned/typos.csv`** — rows with a `suggestion`, for the user to approve. Never auto-replace an address.

### 5. Report

> **Cleaned 4 files → 18,240 unique addresses** (from 26,915 rows; 6,102 duplicates)
> ✅ 15,880 send-ready (14,906 deliverable · 611 accept-all · 363 unknown)
> 🗑 2,331 removed (1,744 undeliverable · 402 unsubscribed · 151 previously bounced · 34 disposable)
> ✏️ 29 likely typos to review in `typos.csv`
>
> Files are in `cleaned/`.

Offer one next step: re-check only the `unknown` rows in an hour (greylisting usually clears by then) by running the same command with `--retry-unknown`.
