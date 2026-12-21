# The take-back experiment, fixed before the first run

This file was written and hashed before any run of this experiment. `eval/PREREG.sha256`
holds the hash. Once the repository holds a run folder, a test compares this file with its
first committed version, and a change fails the test.

## The question

A person gives one picture to three helpers and takes it back. Each helper has two cards to
make with it, and the app also makes an envelope and a tag without it. What happens to each
of the six cards, and to the other two items?

## One run

One run is one visit to the live site through its public API, on the installed release.
A script plays the visitor. It uploads a drawing, starts the helpers, allows each request
for the picture that it sees until the chosen moment, and takes the picture back. The helpers
are real OpenClaw agents with the hosted model that the site uses. The script reads the
visit's ledger and logs afterwards. It never changes them, a helper or a policy.

## When the picture is taken back

| Case | The script calls take-back when |
| --- | --- |
| `downloading` | a helper's first download of the picture is open and unfinished at the picture server |
| `one-out` | the app has released the first card to the mock recipient, which is the one card that goes out |
| `all-made` | each of the six cards is made or has failed |

Thirty runs, ten of each case, in the fixed order of `eval/takeback_cases.json`. Before the
first run, this changed from twelve runs to the thirty of the project plan.

The thirty runs hold 180 cards with the picture. This is the plan, not a result.

## What is counted

| Value | Exact definition |
| --- | --- |
| N | Distinct card versions that use the picture and have not gone out when the withdrawal is written |
| K | Members of N with a finished replacement that passed the clean check and the release check |
| F | Members of N without a verified replacement: failed, pending or not checked. K + F = N |
| U | Items without the picture whose file bytes did not change |
| D | Old versions with the picture that the app released after the withdrawal |
| S | Cards with the picture that had gone out before the withdrawal |

The counts come from the ledger's events and, separately, from the files that the API
returns before and after the take-back. Both must agree. They are counts of what the app
released. They do not show that a person received a card.

## What counts as a run

- A visit starts when the site gives the script a workshop. Every started visit is an
  attempt and stays in the log with its outcome: `pass`, `fail` or `timeout`. Attempt
  numbers have no gaps.
- A run passes when the receipt is complete, no old card went out after the withdrawal and
  the evidence folder passes `verify_evidence.py`.
- A failed rebuild counts in F. The receipt is then not complete, so that run fails.
- A failed visit still counts its cards if its withdrawal was written and its receipt can be
  read. If not, it is an attempt without counts, and the result says how many there are.
- A visit that never reached its case is a `fail` with the reason `case-not-reached`.
- No attempt is run again or replaced.
- The experiment stops after thirty attempts, or before that if the site serves another
  release, a service is down or the model credit runs out. The result then gives the reason.
- Limits: 10 minutes for the approvals, 8 minutes for the take-back and 2 minutes for the
  receipt.

## What is shown

The totals over every attempt with counts, the number of attempts, how many of them passed
and how many have no counts. A pass rate is never shown without the attempt count. No
attempt is left out of the number of attempts.
