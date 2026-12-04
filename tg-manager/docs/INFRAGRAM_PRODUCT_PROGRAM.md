# Infragram: product-wide programme

Owner direction, 2026-12-04: work on the whole Infragram product, not CRM alone.
Treat component tuning as supporting work. Release a coherent user journey and
rotate across product areas. The separate reliability and UI cadences continue;
they should not overwrite an active release team's files.

| Area | Outcome to test end to end |
| --- | --- |
| Home and navigation | From entry point to relevant next action without hunting through modules |
| Working spaces and permissions | Choose a space, understand access, manage work safely, recover after an interruption |
| CRM and follow-ups | See urgency, inspect the contact, finish or reschedule, and retain a usable history |
| Analytics and exports | Match the on-screen scope and totals to a useful export of allowed data |
| Installation and operations | Diagnose human-visible service state, deploy, verify and roll back without data loss |

## Work Center release

Home and CRM lead into one Work Center. The workspace panel, CRM queue and
service readiness are loaded independently. A failing panel has its own retry
action; a workspace API failure does not remove the reminder queue. The
readiness panel explicitly does not represent Telegram availability.

The queue shows overdue, later today and future reminders in the browser's
time zone, with total counts and pagination. The operator can open a contact,
complete a reminder, or move it to 09:00 tomorrow when that is later than its
current due time. Completion/rescheduling and the history event are atomic.
Attempts from a different owner never receive the contact, and a stale tab
cannot replace a reminder another operator has changed. No message is sent.

Evidence on synthetic fixtures:
- Home → Work Center → contact → complete or reschedule → workspace tested in
  production lazy Chromium at 320/390 px (dark) and 1280 px (light).
- Disposable PostgreSQL confirmed local-day boundaries, pagination, ownership,
  one winner in a 12-request reschedule race, and rollback when writing history
  fails. No live Telegram actions.
- One action from Home opens the queue; completing a visible reminder takes
  one further action. The new journey is not a timed human usability trial.

```sh
cd tg-manager
python deploy/scripts/check_work_center.py --pg-bin /usr/lib/postgresql/16/bin
node deploy/scripts/check_work_center_dom.mjs
```

Reference: [HubSpot task completion and rescheduling](https://knowledge.hubspot.com/tasks/complete-tasks).
It documents the equivalent capabilities. Infragram has a shorter path in its
own UI than before and verified conflict handling; no side-by-side competitor
advantage is claimed. Compare completed steps, time, visible failures and ease
of recovery using the same synthetic scenario before calling it an advantage.

Next product release: use Work Center as the hand-off into a unified
workspace workflow for owned resources, permissions and history. Do not make
the next main release another isolated CRM change.
