# Mini App UX checkpoint: navigation

## What changed

On mobile, the menu now fits at 320 px, exposes real open and close buttons, and removes the closed drawer from keyboard and assistive-technology navigation. Opening the drawer puts focus inside it; Tab stays in it, Escape closes it, and focus returns to the menu button. On desktop, the sidebar stays visible and does not trap focus. Switching sizes clears stale drawer state.

Section search now has a visible clear control, an announced result count, and an explicit empty state. The current page is indicated both visually and semantically. Focus stays visible in both themes and the drawer respects reduced-motion preferences.

## Evidence

- Chromium: 4/4 scenarios passed (320 px and 390 px, each dark and light), including a switch to 1280 px and back. The test checks focus, Escape, result clearing, page changes, horizontal overflow and uncaught page errors.
- Targeted Mini App Python regressions: 27 passed.
- Before/after captures were produced at mobile and desktop widths in both themes. These are local Chromium checks with synthetic data and blocked external requests, not live Telegram or real-device certification.

Re-run from the repository root:

```sh
node tg-manager/deploy/scripts/check_navigation_accessibility.mjs
NAV_SCREENSHOT_DIR=/tmp/pablo-nav node tg-manager/deploy/scripts/check_navigation_accessibility.mjs
```

Next priority: apply the same mobile test standard to long labels and empty/error states in the CRM client card rather than restyling isolated controls.

## Draft review, 4 Dec 2026

Virtual Administrator → channel list / individual channel → pending drafts:
earlier cards now append below the existing page without replacing the editor
or its unsaved text. The pagination button stays focused on non-final pages;
the final page announces the end. A failed read leaves the page retryable.
A response for an abandoned channel is ignored. Pagination only reads drafts.

- Previous UI exposed at most 50 drafts. The browser fixture reached 52,
  using two extra responses, including a retry after a simulated network
  error. A previous PostgreSQL rehearsal returned all 126 test drafts
  without duplicates, including rows with identical timestamps.
- Chromium at 320 px dark, 390 px light and 1280 px dark tested the actual
  draft textarea, pagination focus, end of results and a late channel
  response. Existing full Virtual Administrator navigation smoke passed.
- On base `078e51d`, full gzip 918,528 → 918,968 bytes, below the unchanged
  919,552-byte cap. The separate first-open budget test also passed.
- Home Projects: not published with this slice. The original combined patch
  weighed 919,877 bytes on the same base, even before the draft focus change.
  Keep the tested project behavior in the separate checkpoint and do not
  reopen a generic compression experiment each run.
- Telepost documents shared draft review for channel editors. Compare the
  same task (find and edit the oldest item in a queue of 126, without
  losing an open edit) before making a speed or reliability claim:
  https://telepost.me/en/help/channel/editors

From `tg-manager`: `node deploy/scripts/check_va_draft_pages_dom.mjs`.

## System status, 4 Dec 2026

Health → System status now renders each check as it arrives. An open queue
breaker is visible even if the live metrics request has not returned.
Missing or invalid responses are counted explicitly; a confirmed fault
remains visible. Fleet counts use the API's actual nested summary and an
empty summary is not an all-clear. Refresh and retry use the same path;
the operation row is a native keyboard- and touch-operable button.

- Baseline `fa95f35`: the warning was absent while one of four mocked
  requests was held; a later partial failure produced «Всё работает»
  despite three accounts in quarantine. New code shows the warning while
  the held response is unresolved and shows the three accounts later.
- Production lazy build in Chromium: 320 px dark, 390 px light, 1280 px
  dark; verified early warning, partial errors, retry, missing/empty
  responses, keyboard opening of an exact operation and no horizontal
  overflow. No production or Telegram calls.
- Gzip: full 918,968 → 919,353 bytes (cap 919,552); first-open 187,041
  bytes (cap 187,392). Neither budget nor any server API changed.
- [Grafana](https://grafana.com/docs/grafana/latest/alerting/fundamentals/alert-rule-evaluation/nodata-and-error-states/)
  is a reference for distinguishing missing data from a confirmed state.
  Compare time to the first actionable warning when one data source hangs
  before claiming a competitive advantage; no such comparison was run.

Run from `tg-manager`: `node deploy/scripts/check_diagnostics_partial.mjs`.

## Audience by bot, 4 Dec 2026

- Selecting a bot no longer allows an earlier response to appear under the
  new bot's name. The native picker stays focused while figures and segments
  render independently, and is usable with a keyboard at 320 px.
- The API already returns percentage points. The baseline showed 1% as 100%
  and 0.5% as 50%; the screen now shows the original values. Segment activity
  is an average message count, and fractional session minutes are retained.
- A failed section keeps the successful one available and offers retry. True
  zero stays zero, no subscribers means no rate, and the initial peak-hour
  placeholder is not presented as observed activity for an inactive bot.
  Refresh falls back to an available bot if the current one disappears.
- Production lazy build: Chromium at 320 px dark, 390 px light and 1280 px
  dark with synthetic responses and no Telegram calls. Reproduced the stale
  response and percentage errors on the baseline in all three variants.
- Gzip: full 919,353 → 918,914 bytes (cap 919,552); first-open
  187,041 → 186,960 bytes (cap 187,392). The rendering helpers are
  declared for the existing lazy splitter, not kept as eager callbacks.
- [Combot](https://combot.org/api) is a reference for active-user and activity
  metrics at the Telegram group level, not an equivalent bot-audience UI.
  No claim of competitive superiority; next compare metric correctness and
  time to identify a low-activity resource on the same authorized event set.

From `tg-manager`: `node deploy/scripts/check_audience_per_bot_dom.mjs`.

## Bot setting changes, 4 Dec 2026

- In the own-bot Settings dialog, an untouched form cannot submit; one
  confirmation is active at a time. Previously a reentrant save could open
  two confirmations, and editing during the first request lost late input.
- While confirmation or saving is in progress, the submitted values stay
  fixed. Cancelling makes no request and restores keyboard focus. The
  native confirmation gets at most 256 characters; the actual request
  still sends the complete edited text. Unknown settings stay untouched.
- A failed POST keeps the draft; refresh explicitly asks before discarding
  it. A saved-but-unreadable response is distinct from a failed save.
  Closing the modal during the request no longer reopens it on success.
- Production lazy build with all requests intercepted in Chromium: 320 px
  dark, 390 px light, 1280 px dark. Compared the same action with the old
  dialog at all three sizes. No Telegram or production writes were made.
- Gzip: full 918,914 → 919,317 bytes (cap 919,552); first-open
  186,960 → 186,969 bytes (cap 187,392). No new API or bundle threshold.
- [BotFather](https://core.telegram.org/bots/features#edit-bots) is the
  native settings reference. Benchmark the same supported edit, cancel
  and interrupted-save recovery before claiming competitive advantage.

From `tg-manager`: `node deploy/scripts/check_bot_settings_save_dom.mjs`.

## Integration delivery journal, 4 Dec 2026

- Filter failures against retained history before applying the 100-row cap.
  The count and rows use one owner-scoped snapshot. Delivered and queued
  records never fill the failed view, including after the last failure clears.
- A destination switch resets the filter and ignores late replies from the
  previous screen request. The native filter button is keyboard-operable,
  restores focus and exposes its pressed state. Bulk retry remains restricted
  to the visible failed/skipped rows; no delivery logic changed.
- Signed HTTP with PostgreSQL 16: 5,013 rows, including 13 incidents behind
  recent successes. Failed view exposed 0 → 13; 200 failures returned 100
  rows with the correct total. Anonymous and foreign destinations denied.
- Production lazy build in Chromium at 320, 390 and 1280 px, dark/light,
  with local fixtures and no webhook or Telegram writes. See
  `deploy/scripts/check_webhook_journal.py` and
  `deploy/scripts/check_webhook_journal_dom.mjs`.
- The journal still cannot page past 100 results; measure time to find a
  historical failure against other tools on identical data before claiming
  competitive superiority. Next rotation: Projects or the resource work
  center, not another integration-screen polish pass.

## Project navigation during an overview outage, 4 Dec 2026

- On Home, keep the last confirmed project cards and their existing
  navigation when the overview refresh temporarily fails. Label the
  stale view; a keyboard-operable retry replaces it on success.
- Keep nothing when the server reports 401/403/404 or disables the
  overview. Clear on session change and never let a previous request
  overtake that decision. No new persistence, routes, or permissions.
- Chromium production lazy build, synthetic own project: on the same
  HTTP 500, the project card and journal link went from 0 to 1 at
  320/390/1280 px. Enter on Journal requested the correct project ID
  while the separate journal API was available. First load still needs
  access; not full offline mode. Confirmed with before/after screenshots.
- 51 related tests passed, 3 optional TypeScript checks skipped; final
  styling also passed focused regressions and both gzip gates. Full
  919,312 → 919,492 bytes (cap 919,552); first-open 187,187 → 187,380
  bytes (cap 187,392). Next UI scope should stay lazy or fund its own
  size reduction; no higher threshold.
- [Linear offline sync](https://linear.app/docs/get-the-app) is a
  reference for graceful handling of connection trouble. Compare the
  same partial outage and time to open an already-known project,
  not offline writes; no superiority established.

From `tg-manager`: `node deploy/scripts/check_home_projects_dom.mjs`.

## Notification inbox: rapid filter changes, 4 Dec 2026

- The selected combination of category and Unread wins, even if a
  previous read or an older-page request is still pending. Previously
  the second selection could be ignored and a read item shown under Unread.
- An acknowledged read refreshes the unread view; an in-flight failure
  can be retried without reverting the filter. Filter buttons have native
  keyboard activation, retain focus after refresh and have 44 px targets.
- Production lazy build on Chromium, 320/390/1280 px, dark/light:
  two rapid choices produced one incorrectly filtered request before,
  two scoped requests with only the newest rendered after. Confirmed
  late page rejection, correct in-app read, failed-load retry and no
  horizontal overflow. Compared synthetic screenshots; no Telegram calls.
- 62 related tests passed, 3 optional TypeScript checks skipped.
  Gzip: full 919,492 → 919,540 bytes (cap 919,552), first-open
  187,380 → 187,381 bytes (cap 187,392). No cap increase.
- [GitHub Notifications](https://docs.github.com/en/subscriptions-and-notifications/how-tos/viewing-and-triaging-notifications/managing-notifications-from-your-inbox)
  is a relevant filter and inbox reference. Benchmark wrong rows
  and time to triage the same unread category under a delayed response
  before claiming an advantage. No new access or eventual-delivery claim.

From `tg-manager`: `node deploy/scripts/check_notification_filters_dom.mjs`.

## Fleet dashboard: the selected tab owns the screen, 4 Dec 2026

- One request generation is shared by fleet refreshes and the other hub
  tabs. Late successes and errors cannot replace the selected tab's content
  or action-card data. Refreshes of a closed hub are ignored.
- The tab strip now uses native buttons with the selected state exposed
  to assistive technology. Activation preserves focus; touch targets are
  at least 44 px. The strip can still scroll at narrow widths, not the page.
- A failed current load can be retried without leaving its tab. Background
  fleet reads retain the marked last snapshot on transient trouble,
  but 401/403/404 remove it and the associated actions. No new writes
  or permissions; existing backend checks remain authoritative.
- Chromium with the production lazy bundle, 320 dark, 390 light and
  1280 dark: both a delayed failure and a delayed success overwrote the
  tab before (2 of 2 per viewport); neither did after (0 of 2).
  Verified keyboard activation, retry, access denial, and viewport width.
  Synthetic before/after screenshots; no Telegram or operation writes.
- 44 related tests passed, 3 optional checks skipped. Gzip: full
  919,540 → 919,499 bytes (cap 919,552), first-open 187,381 → 187,383
  (cap 187,392). Size gates unchanged.
- [Grafana dashboard controls](https://grafana.com/docs/grafana/latest/visualizations/dashboards/build-dashboards/create-dashboard/dashboard-controls/)
  are a reference for changing the displayed slice without leaving a dashboard.
  No head-to-head result. Next compare wrong-screen rate and time to the
  desired panel on the same set of delayed reads; separately test real WebView
  focus and scroll on slow mobile devices.

From `tg-manager`: `node deploy/scripts/check_dashboard_tabs_dom.mjs`.

## Editorial settings: keep each channel's rules in its own form, 4 Dec 2026

- The header identifies common rules or the channel ID. A channel shows
  whether it has its own policy. The test-post section says it checks
  saved general rules, not this channel's draft.
- After a failed channel load, Retry previously fetched the general
  policy; a late response could overwrite the form for a different
  channel. Retry now retains the selected channel and the old response
  is discarded. Confirming a reset after changing context does nothing;
  confirming in the original view still resets that channel only.
- One save button follows the policy fields, instead of three identical
  buttons in the same form. It has a native keyboard action and a 44 px
  touch target; the fields have linked labels. A failed save leaves the
  text in place. Slow copying of the defaults cannot wipe a newer edit.
- Production lazy Chromium on 320 dark, 390 light and 1280 dark: scope
  correct in 0/3 retry cases before and 3/3 after. Verified both late
  reads and an in-flight default copy, one request per save, retained
  text after a 400 and two separate reset confirmations (abandoned and
  accepted). Before/after screenshots; synthetic HTTP only.
- Gzip: full 919,499 → 919,104 (cap 919,552 bytes); first-open
  187,383 → 187,386 (cap 187,392). No changed policy, endpoint, permissions
  or Telegram calls. No guarantee that an unsaved draft persists after
  leaving; guard against that separately if usage supports it.
- [Buffer channel settings](https://support.buffer.com/articles/getting-started-with-buffers-publishing-features-adhqleECyT)
  are an orientation point for settings scoped to one connected channel.
  No comparative result. Replay the same failed load and switch on a
  constrained mobile WebView and measure wrong-scope edits and time to
  save a single channel's settings.

From `tg-manager`: `node deploy/scripts/check_editorial_scope_dom.mjs`.

## Deal board: editing a contact's amount, 4 Dec 2026

Opening a contact or standalone deal and moving it are separate native buttons.
The quick stage target grew from 32 to 44 px; the modal names the active deal
and focuses its close button. Long names wrap at 320 px. Inline contact amounts
have labeled amount/currency inputs and a visible keyboard-submit button.
Blank, negative and sub-cent values are rejected without a write; deliberate
zero remains valid. One in-flight write per contact, recoverable errors leave
the inputs intact, and a response from A cannot close or update B's editor.
Successful saves update just the affected card and column, not the whole board.
The card, column and text report show cents without combining currencies.

Baseline: blank input sent an actual zero request to the mock API on 3/3
viewports; 12.25 USD was displayed as 12 USD. After: zero requests from invalid
inputs, one request per accepted submission, a retry retains amount/currency,
and a delayed success leaves the next card's draft alone on 3/3 (320 dark,
390 light, 1280 dark). The same UI probe checks the explicit-zero path and
the standalone card's existing stage command. Run
`node deploy/scripts/check_deals_amount_dom.mjs` from tg-manager. This is
synthetic Chromium with external requests blocked; not a Telegram-device run.
A signed HTTP regression on PostgreSQL 16 round-trips 55.75 GBP and
checks that another owner and an unauthenticated caller cannot write it.

The full first-open assets are 187,324 of 187,392 gzip bytes (before 187,386).
Total compressed code is 919,508 of 919,552 (before 919,104). Kept both limits
and removed duplicate money/stage renderers rather than adding a library.
The stored contact amount continues to use the existing database type; this
is not an accounting precision migration or an exactly-once guarantee.

[Pipedrive's editing workflow](https://support.pipedrive.com/en/article/updating-items-in-the-detail-view)
and [totals by stage/currency](https://support.pipedrive.com/en/article/how-can-i-see-the-total-value-of-my-deals-by-stage-or-pipeline)
are useful baselines. No head-to-head result. A paired real-device task should
measure time, corrections and lost drafts while editing a multi-currency board.
Rotate next to an untouched workspace or resource settings path; defer broader
CRM work and do not overlap the two in-flight Telegram drafts.

## Workflow map: readable branches and version-safe editing, 4 Dec 2026

- The map keeps its step widths and scrolls sideways instead of squeezing
  every branch into the viewport. Branch legend and unreachable step numbers
  appear before the graph. The title wraps, and the keyboard can focus the
  scroll region and operate native step buttons. The unwired steps still have
  a dashed border; graph transition rules and step statistics are unchanged
  for published workflows.
- Only the latest request can update the map; a delayed response cannot replace the
  next workflow's name or graph. A failed read retries the same ID. Closing
  or switching away invalidates the in-flight response. A step opens its
  existing editor only when the visible map and editor still reference the
  same saved step sequence. If a step has moved, the user is asked to reopen
  the map rather than sent into a different step. Legacy maps remain read-only.
- Drafts explicitly suppress counters from the published version. The 28-step
  Chromium fixture showed 42 readers from the published version on the draft in 3/3 baseline
  viewports, and none after; the published fixture still showed 42. When
  workflow A resolved after B it overwrote B in 3/3 before, and 0/3 after.
  Effective step label font size at 320 / 390 / 1280 px was 5.5 / 6.9 /
  11.3 CSS pixels and is now 12 / 12 / 12. The keyboard opened the actual
  editor at step 26, and a changed sequence blocked the stale action.
- Tested a production lazy build in Chromium on 320 dark, 390 light and
  1280 dark with synthetic HTTP only. No workflow writes or Telegram
  actions. Both gzip caps kept: total 919,486 of 919,552 (before 919,508);
  first 187,304 of 187,392 (before 187,324).
  Run `node deploy/scripts/check_workflow_map_dom.mjs` from tg-manager.
- [Manychat Flow Builder](https://help.manychat.com/en/articles/17741989-how-to-build-a-manychat-automation)
  documents an interactive canvas with zoom and a separate linear editor.
  No head-to-head result. Next comparable test: follow and correct a branch
  in the same long flow on a real phone; compare time, wrong step opens
  and completion without hints. Rotate to workspace/resource settings next.

## Infrastructure audit: first-screen evidence and reliable filters, 4 Dec 2026

- A long period summary no longer pushes the records off the first screen.
  It is still available and explicitly labelled as not using the list's
  filters. On the same 844px-high fixture, the first record's title moved
  from y=1,011 to 463 at 320px, 937 to 396 at 390px, and 897 to 346 at 1,280px.
- Native filter buttons expose selection and retain keyboard focus when
  activated (44px minimum). A native disclosure opens a record from the
  keyboard and reveals its complete target and technical reason; a long
  target is abbreviated only in the collapsed row.
- After switching filters, the old response added an unrelated record in
  all three before runs, and in none after. Search invalidates the previous
  list and its CSV while waiting; an empty result only says the filters
  matched nothing, not that an entire period was incident-free.
- Two immediate presses request the same page once. A failed page retries
  at the same offset, preserving open details and loaded rows; a replayed
  row is not shown twice. Only the displayed unique rows count toward
  the CSV; new records may still shift server offsets between requests.
- Verified production lazy Chromium with synthetic HTTP and external traffic
  blocked on 320 dark, 390 light and 1280 dark; no Telegram writes or new API.
  55 targeted tests passed, seven skipped without optional services/tools.
  Full gzip 919,535 < 919,552 (before 919,486), first open 187,298 <
  187,392 (before 187,304). Reproduce with
  `node deploy/scripts/check_infra_audit_dom.mjs` from tg-manager, or put
  the script on the parent checkout and run with `IA_BASELINE=1`.
- [GitHub organization audit search](https://docs.github.com/en/organizations/keeping-your-organization-secure/managing-security-settings-for-your-organization/reviewing-the-audit-log-for-your-organization)
  is a benchmark reference, not a head-to-head result. Next compare the
  time and wrong selections while locating and exporting the same failed
  change on a phone. Rotate the next UX cycle away from audit.

## Reporting currency and cohort periods, 4 Dec 2026

- Switching USD → EUR → USD in the same form now preserves the entered
  USD-based rate (0.97 in the fixture), with a separate editable EUR-based
  draft. Saved overrides outside the default list are displayed and round-trip
  instead of silently disappearing. Only the selected currency and its rates
  are saved; no schema change or assumption that drafts persist across opens.
- Each field has a currency-pair label and a 44px height. Keyboard activates
  Save; invalid values stay local and focus the invalid field. A failed
  request keeps all entered values. Two rapid clicks while pending yield
  one POST. Reopening waits for an outstanding save before reading settings,
  and the old response cannot close the reopened form.
- A slow monthly response overwrote the selected weekly cohort in 3/3
  baseline viewports and 0/3 after. Tabs identify the selected period/metric;
  the chart, labels and CSV cannot pick up a stale data set while loading.
- Production lazy Chromium with exterior traffic blocked at 320 dark,
  390 light and 1280 dark. Both budgets held: total 919,521 < 919,552;
  first open 187,322 < 187,392. 53 tests passed including live disposable
  PostgreSQL round trip, three optional tool checks skipped. No live
  Telegram or production settings changes.
- [Google Analytics reporting currency](https://support.google.com/analytics/answer/9796179)
  is a reference for the scope of a currency change, not a comparative
  result. Next compare time, unintended overwrites and recovery from a
  failed save on a real mobile device.

Reproduce with `node deploy/scripts/check_money_settings_dom.mjs` from tg-manager.
Copy the script to the parent checkout with `MS_BASELINE=1` for the comparison.

### Notification routing: repair an unavailable destination (2026-12-04)

- An old destination absent from the channel list displayed the first available
  option while sending the old ID. Across 320/390/1280 px, malformed save
  attempts went from 3/3 to 0/3; an operator must explicitly choose a valid
  channel, event set and applicable bots. With several channels, new routes
  also require an explicit choice. Server permission checks remain unchanged.
- Route editing and pause are distinct keyboard-operable controls. A paused
  route is labelled in text, and the pause control stays inside the card with
  a 44 px target. The checkbox list follows the scope; preset “all bots” does
  not occupy an extra scroll area. Save moved from y=823/789/713 to
  678/674/612 px at 320 dark, 390 light, and 1280 dark (844 px viewport).
- Repeated save clicks issue one request while pending, 503 preserves the
  draft, an in-flight save settles before a reopened list reads, and a late GET
  cannot replace the latest list. The explicit test control still acts on
  persisted settings. No live Telegram action or production configuration
  change was used to verify this.
- Production lazy Chromium, synthetic requests only:
  `node deploy/scripts/check_notify_routes_dom.mjs`. For baseline copy the
  script to the parent checkout and set `NR_BASELINE=1`. Gzip total 919,525
  (<919,552), first open 187,357 (<187,392).
- [Grafana notification policies](https://grafana.com/docs/grafana/latest/alerting/configure-notifications/create-notification-policy/)
  is a reference for the route-to-destination workflow, not evidence that
  Infragram outperforms it. Next benchmark: time and wrong-destination rate
  when reassigning a broken route using the same inputs on a mobile device.

### Fleet registry → resource card (2026-12-04)

- Names in registry rows now open native owner-scoped cards in one activation:
  account, bot, channel, and group. Previously 0/4 kinds opened an Infragram
  card from the row; now 4/4. Unknown types continue to have no invented card.
  Typed IDs stay strings even above JS's exact integer limit. This is internal
  navigation, not a grant or test of Telegram permissions.
- Native keyboard buttons with 44 px targets. Returning keeps the typed search
  and selected filters. Paging still moves focus to the first result. The
  existing retry handles a revoked card (synthetic 404) and preserves context
  on return. Registry read and cached snapshot stay bound to the same session.
- Production lazy Chromium, synthetic GETs only: 320 dark, 390 and 1280 light,
  all four routes and one revoked group card per viewport. Baseline on all
  three: no direct card action. Existing 50-row pages, access warning, stale
  response, retry, and overflow checks passed. 31 Python tests, 3 optional
  skips. Total gzip 919,542 (<919,552); first open 187,158 (<187,392).
- Reproduce with `node deploy/scripts/check_fleet_registry_dom.mjs`; copy the
  test to the parent and set `REGISTRY_CARD_BASELINE=1` for comparison.
  [Grafana data links](https://grafana.com/docs/grafana/latest/visualizations/dashboards/build-dashboards/manage-dashboard-links/)
  are a drill-down reference, not a head-to-head result. Next measure time
  from a fleet exception to its exact card; for search visibility, audit
  freshness/coverage of existing trusted measurements of owned resources,
  not ordering manipulation or automated search traffic.

### Channel positions: searchable observed evidence (2026-12-04)

- Saved channel/chat observations now page in the Mini App, with a range and
  exact matching total at the top. A server-side literal lookup covers channel
  title, username, and keyword (including % and _ as literal input).
- With 720 synthetic tracked keywords, 500 → 720 reachable, 500 → 60
  rows rendered per page. The last key is also reachable with one search.
  No measurement, saved measurement without position, and recorded position
  are separate; when present, the actual timestamp is shown. A saved blank
  cannot distinguish a transport error from absence in Telegram search.
- Browser regression on 320 dark, 390 light, 1280 dark (production lazy):
  reached page 12, an old response did not overwrite a new search, and a
  failed lookup could be retried without losing the search. Settings collapse
  behind a disclosure. No live Telegram calls or change to the collector.
- Reproduce with `node deploy/scripts/check_channel_rank_dom.mjs`; use
  `CR_BASELINE=1` on the parent with that script. Disposable PG:
  `PYTHONPATH=. python deploy/scripts/check_channel_rank_evidence.py --pg-bin <pg-bin>`
  covers literal filtering, exact totals and tenant isolation. Gzip:
  total 919,536 (<919,552), first-open 187,199 (<187,392).
- [Search Console](https://support.google.com/webmasters/answer/17010961)
  is a reference for coherent search-evidence reporting, not a Telegram
  benchmark. Next compare operator time to find a specific keyword and
  misclassification rate under identical stored data.

### Action log: find outcomes across the whole week (2026-12-04)

- The log searches the owner's recorded steps, not just the first 50
  loaded. It matches literal target, operation type, label or reason, and
  includes both `error` and `failed` in “Не удалось”. Exact page counts
  and rows come from one database statement. Offset pages still reflect a
  changing feed between requests; the UI avoids displaying repeated IDs.
- On 12,000 stored steps the first view with the same failure filter went
  from 0 to both matching failures. PG16 signed API, 3 warmups then 15
  requests: median response 12.16 → 3.47 ms for this selective filter
  (old returned 50 unrelated rows; not a general latency comparison).
  16 concurrent reads across two owners isolated identical search text.
- Native 44 px keyboard filters expose pressed state. A late search
  cannot overwrite the current query. Team lookup has its own retry and
  does not block the log. Production lazy Chromium at 320 dark, 390 light,
  1280 dark; 35 related tests with disposable PG, 3 optional skips.
  Total gzip 919,408 (<919,552), first open 187,221 (<187,392).
- Reproduce with `node deploy/scripts/check_action_evidence_dom.mjs`
  and `PYTHONPATH=. python deploy/scripts/check_action_evidence.py --pg-bin <pg-bin>`.
  On parent, copy the scripts and use `AL_BASELINE=1` or `--baseline`.
  No Telegram activity was started. [GitHub audit-log search](https://docs.github.com/en/organizations/keeping-your-organization-secure/managing-security-settings-for-your-organization/reviewing-the-audit-log-for-your-organization)
  is a workflow reference; comparative operator time is not measured.

### Project picker for a solo owner (2026-12-04)

- “Add node” lists resources not already linked to the selected project.
  Search and paging use the same owner-scoped query and exact total; a link in
  another project does not remove a candidate. Legacy group aliases count as
  linked. Manual ID entry remains available; no shared-access UI change.
- Fixture: of 83 owned channels, 47 were already linked. Before, first 30
  suggestions were already linked, with no next page. After, all 36 candidates
  are reachable (30+6); the last can be selected and attached with the exact
  64-bit ID. After attachment it disappears only from that project's picker.
- Production lazy Chromium at 320 dark, 390 light and 1280 dark: stale
  search response ignored, pagination via keyboard, 44 px rows, and exactly
  one attachment request with the selected ID. Signed disposable PG tested
  paging, project/owner boundaries, legacy group link and exact write.
  27 related tests passed (3 optional skips). Gzip 919,544 / 186,876.
- Reproduce `node deploy/scripts/check_project_picker_dom.mjs` and
  `PYTHONPATH=. python deploy/scripts/check_project_picker.py --pg-bin <pg-bin>`;
  use `PICKER_BASELINE=1` or `--baseline` from the parent checkout.
  No Telegram calls. [GitHub Projects' Add items](https://docs.github.com/en/issues/planning-and-tracking-with-projects/managing-items-in-your-project/adding-items-to-your-project)
  is a picker reference; compare operator time/items selected in the same
  scenario before making any comparative claim.

### 04.12: сверка из открытой сетки

- Сценарий: открыть одну свою сетку, взять список связанных ресурсов,
  скопировать при необходимости в редактируемый план и сравнить.
  Сверка не отправляет запросов, использует уже загруженный снимок проекта;
  если проект не загружен, доступ остаётся к ручному вводу.
- Синтетический снимок: 1241 из 1245 узлов вставлены одним нажатием вместо
  ручной выгрузки; четыре исключения показаны счётчиком. Проверены точные
  64-битные ключи, дубликат группы, недоступная запись, узел без привязки,
  отказ от замены черновика, смена сессии и отсутствие действий в Telegram.
- Схемы шириной 320 (тёмная), 390 (светлая) и 1280 (тёмная) проверяются
  `check_network_inventory_dom.mjs`; с `INVENTORY_BASELINE=1` на родителе
  импорт недоступен. Скриншоты по `INVENTORY_SHOTS`. Потолок отдельного
  скрипта 4 КиБ gzip сохранён. Не подмешиваем собственный неполный список
  к уже введённому, не проверяем Telegram в фоне и не запускаем создание.
- Следующий непокрытый путь: сохранение черновика плана как личного
  шаблона с названием и явным повторным выбором для другого проекта.

### Owner archive without leaving Telegram (2026-12-04)

- Settings → My data: prepare a short-lived path-bound ticket, then open
  Telegram's own ZIP download confirmation on a second tap. No external
  browser on supported Telegram versions; older clients are directed to the
  existing /my_data command. The normal web app uses an authenticated ZIP
  response. This flow never calls deletion.
- Chromium (production lazy, synthetic Telegram bridge), widths 320 dark,
  390 light and 1280 dark: baseline starts an external link; candidate calls
  the native download instead. The action stays keyboard-operable and 44 px
  high. Cancelled, started, and abandoned requests are distinct; a ticket
  resolving after navigation does not reopen a prompt. The native callback
  does not establish that the whole file arrived on the device.
- Signed ZIP route now serves the allowed Telegram web origin with existing
  private/no-store and attachment headers. Scope and auth were not widened.
  Reproduce via tests/test_my_data_and_region_live_in_settings.py and
  deploy/scripts/check_owner_archive_dom.mjs (ARCHIVE_BASELINE=1 and
  ARCHIVE_SOURCE to compare the old tree). No real Telegram action was made.
- Native contract: https://core.telegram.org/bots/webapps#initializing-mini-apps.
  Next: check completed ZIP and file visibility on a dedicated test Android
  client before claiming end-to-end device download.

## Network constructor: template to editable topology

The template shortcut now opens the same named form as “Новая сеть”, with the
chosen topology preselected. The owner can rename it, attach a description and
switch the template before the single save. A successful save opens the exact
ID returned by the API, not another scheme with the same label. The form does
not create Telegram resources; launching the existing verified plan remains
a separate action. Recoverable validation preserves the fields; transport
uncertainty prompts a read of the list instead of another write.

- Baseline shortcut posts the literal template key as name with no description
  and leaves selection empty. On the new path the operator makes zero manual
  searches/selections to reach the editor after saving, instead of at least one.
- Production lazy Chromium fixture: 320 dark, 390 light, 1280 dark; verified
  unsubmitted template selection, field validation, keyboard focus, exact ID
  with name twins, no stale navigation after closing, and zero launch calls.
  Real Telegram or Android device behavior was not exercised.
- Measured gzip: first page 186641 → 186870 (cap 187392), common full
  919518 → 919456 (cap 919552), optional form script 1509 bytes.
- Adjacent reference: [n8n separates saved and published workflows](https://docs.n8n.io/source-control-environments/create-environments/).
  No cross-product timing claim; measure time from template selection to an
  editable, correctly named saved topology on actual Telegram devices next.

From `tg-manager`: `node deploy/scripts/check_network_form_dom.mjs`.

### Мобильные карточки и разбор исключений

- «Мои боты»: подпись, статус и число подписчиков в компактной карточке,
  меню отдельно от аватара. Пауза осталась в меню с подтверждением.
  Фото запрашивается только для ботов владельца в видимых строках;
  при отсутствии фото или отказе остаются инициалы.
- Рабочий центр: сначала ближайшие действия и исключения парка, а не
  справочные панели. В среде без системной базы часовых поясов запрос с
  `Europe/Kiev` раньше давал 400; совместимое имя и установленная база
  `tzdata` проверены тем же HTTP-сценарием с PostgreSQL.
- На ширине 320 px сводка операций занимает 47 вместо 132 px, а выбор
  категории уведомлений 44 вместо 252 px. Скрытый текст не потерян:
  длинная запись раскрывается клавиатурой или касанием; действие,
  дата и непрочитанный статус сохраняются.
- Все замеры сделаны в Chromium на синтетических данных, дополнительно
  проверены 390 и 1280 px. Живой Telegram WebView не использовался.

### Возврат к развёртыванию проекта после обрыва

- До: принятый POST мог потерять ответ; пользователь видел только общий
  журнал проекта и должен был искать исходную операцию. После: отдельная
  кнопка ведёт прямо в исходный запуск, а повторный старт скрыт, пока он
  активен. Прямая ссылка восстанавливается и при повторном открытии проекта.
- В Chromium на 320/390/1280 px (тёмная и светлая темы) на один прерванный
  POST пришлось одно открытие именно нужного журнала, без второго POST.
  Ответ другого проекта, пришедший с опозданием, не перехватывает кнопку.
  PostgreSQL подтверждает изоляцию владельца и проекта, четыре нетерминальных
  состояния и строковый ID без потери точности. Обычный ответ и повтор ранее
  принятого запуска также возвращают точный ID для браузера.
- Изображения: синтетический экран до и после, живой Telegram не трогали.
  Ориентир: [n8n показывает список запусков проекта](https://docs.n8n.io/workflows/executions/all-executions/);
  независимого сравнительного замера восстановления после обрыва нет.
- Проверки из `tg-manager`: `node deploy/scripts/check_project_recovery_dom.mjs`
  и `node deploy/scripts/check_project_recovery_stale.mjs`, два обязательных
  бюджета gzip, `tests/test_network_deploy_truth.py`. Следующая задача:
  запоздалый ответ о журнале при переходе непосредственно между операциями.

### Гео-сеть: выбор источника, каталог и отдельная проверка

- Сначала видны источник и города. Раньше между заголовком и географией
  стояли 17 полей создания, теперь 0; ни одно не удалено из режима новых ресурсов.
- Для своих каналов данные создания скрыты. Поиск, выделение страницы и
  прогресс отделены от проверки «город → канал». Возврат к поиску сохраняет
  выбор; изменение плотности не срывает распределение. В списке теперь
  отдельные строки с названием и адресом, состояние выбора и явный фокус.
- Большая проверка показывает по 32 позиции, не выводит 500 сразу; сервер
  всё равно получает всю раскладку. Одноимённые города не теряют регион и
  номер строки. Сохранение возможно только из экрана проверки, после
  подтверждения, без запросов создания/запуска Telegram.
- Chromium 320/390/1280, светлая и тёмная темы: два этапа, возврат без потери
  выбора, точные ID, одна запись существующего плана, ноль запусков. Проверен
  полный ленивый интерфейс и отдельный модуль; оба бюджета не увеличены.
- Ориентир: [проверка и публикация процесса в n8n](https://docs.n8n.io/source-control-environments/create-environments/).
  Равного замера с другим продуктом нет; следующий замер — время и ошибки
  при распределении 100 каналов в живом мобильном интерфейсе.

### Гео-сеть: один план для своих и новых каналов

- Явный режим «Свои + новые» объединяет раскладки, а не заставляет
  сохранять два разных плана. В проверке места разделяются на «оставить
  свой канал» и «создать новый». Только отдельный запуск после сохранения
  ставит создание в очередь. Названия, адреса и настройки своих каналов
  не меняются.
- В production lazy Chromium 320/390/1280: выбор своих каналов сохраняется
  между режимами, отмена и устаревшая раскладка ничего не записывают, явное
  подтверждение сохраняет один план и не запускает Telegram.
- HTTP + PostgreSQL: в синтетическом плане 250 своих и 250 новых мест,
  все 500 адресов уникальны, повтор с другим порядком строк возвращает
  прежний план, запись создаёт 0 операций. Один замер сохранения 73 мс
  на локальном стенде; не прогноз времени работы Telegram.
- На синтетическом исполнителе проверены принятый запуск и его повтор:
  один новый канал обработан один раз, тестовый свой канал не изменён.
  Преимущество над конкурентами не измерено.

### Состояние системы: восстановление одной недоступной проверки

- Если не ответила база, очередь, активность или сводка аккаунтов, экран
  называет источник. Кнопка в верхней сводке повторяет только недоступные
  проверки; уже полученные предупреждения и рабочие ссылки остаются видимыми.
  Отдельное «Обновить» по-прежнему сверяет все четыре источника.
- В локальном Chromium (320/390/1280 px, светлая и тёмная темы), при одном
  недоступном источнике повтор сделал 1 запрос вместо 4. Запоздалый ответ
  прежней сессии не попал в новую; фокус после Enter остался на сводке.
  Проверка: `node deploy/scripts/check_diagnostics_partial.mjs` на ленивой сборке.
- Ориентир: [Atlassian Statuspage разделяет состояние по компонентам](https://support.atlassian.com/statuspage/docs/show-service-status-with-components/).
  Сопоставимого замера нет. Следующая проверка: время восстановления на
  медленной сети в живом Telegram WebView, без записей в Telegram.

### Проекты: доступ при отказе главной сводки

- При первом отказе сводки секция не исчезает: прямо на главной можно
  повторить запрос или открыть полный список через отдельный маршрут.
  Если доступ отозван либо обзоры отключены, секция скрывается, а остаток
  старой сессии не отображается. При временном сбое уже видимые карточки
  и прямой переход к журналу остаются.
- Синтетический Chromium 320/390/1280, тёмная и светлая темы: при первом
  HTTP 500 было 0 видимых путей из секции, стало 2. Пока сводка
  недоступна, из полного списка открыт точный проект; после восстановления
  ответов «Повторить» снова показал карточку. Проверены клавиатура, длинное
  имя без горизонтального переполнения и запоздалый успешный ответ после
  запрета. Команда: `node deploy/scripts/check_home_projects_dom.mjs`.
- Ориентир: [GitHub Projects показывает общий список отдельно](https://docs.github.com/en/issues/planning-and-tracking-with-projects/finding-your-projects).
  Сопоставимого замера при отказе нет; следующий замер — время до проекта
  на реальном мобильном соединении с частично недоступной сводкой.

### Редактор: проверка черновика без сохранения правил

- Предпросмотр использует правила в открытой форме и историю выбранного
  канала. Если своих правил нет, форма сразу показывает наследуемые.
  Порог, уже сохранённый с десятыми долями процента, не округляется до
  другого варианта. Предпросмотр не сохраняет правила и не публикует пост.
- До/после на подписанном HTTP и PostgreSQL: несохранённое запретное слово
  не обнаруживалось → обнаруживается; совпадение с соседним каналом
  100% → 0%, а внутри нужного канала осталось 100%. Чужой канал 200 → 404;
  сбой чтения истории 200 с ложным «нет замечаний» → 503 с возможностью
  повторить из формы. Создано 0 операций и 0 новых политик.
- Chromium, 320/390/1280 px, две темы: клавиатурный запуск, результат не
  переносится на изменённый текст или другой канал, повтор сохраняет текст.
  Скрипт: `node deploy/scripts/check_editorial_scope_dom.mjs`.
- Ориентир: [предпросмотр текущих правок в WordPress](https://wordpress.org/documentation/article/how-to-use-the-preview-function/).
  Сопоставимого теста проверки правил Telegram нет. Следующий тест:
  время, за которое редактор обнаруживает лишние запреты на пяти черновиках
  до публикации, без изменения активного канала.

### Гео-сеть: смена недоступной экосистемы в сохранённом плане

- Вместо кнопки запуска при недоступном назначении карточка объясняет
  проблему и предлагает выбрать другую свою экосистему или явно снять
  привязку. Список постраничный; архивные экосистемы не предлагаются.
  Ошибка списка показана на месте, не уводит с плана.
- Сохраняется та же запись плана, города, действующие каналы и цели.
  Смена назначения ничего не запускает. Первый запуск сверяет показанное
  назначение под тем же замком, два разных параллельных выбора не затирают
  друг друга. После принятия запуска назначение не меняется, старый
  ответ восстанавливает исходную квитанцию.
- До/после на ленивой сборке Chromium: 0 → 1 путь восстановления прямо в
  карточке. На 320/390/1280 px в двух темах проверены клавиатура, отмена,
  переход на следующую страницу, длинное имя без горизонтальной прокрутки
  и задержанный список при открытии другого плана. Проверка:
  `node deploy/scripts/check_geo_repair_dom.mjs`.
- Подписанный HTTP + PostgreSQL: все 500 строк целей остались неизменны,
  шесть повторов одного изменения не создают второго плана или задания.
  Устаревшее подтверждение ставит 0 заданий; новое ставит ровно 1 в
  синтетическую очередь. Telegram не вызывался.
- Полный gzip 919516 → 917076 байт благодаря удалению пробелов рядом
  с операторами с сохранением границ токенов. Оба лимита не изменены;
  парсер TypeScript проверяет равенство синтаксического дерева.
- [Ориентир Jira](https://support.atlassian.com/jira-software-cloud/docs/edit-multiple-issues-at-the-same-time/)
  даёт способ изменить проект у рабочего элемента; сравнения времени нет.
  Следующий замер: выбор из большого списка экосистем в мобильном WebView.

### Гео-сеть: выбрать нужную экосистему из большого каталога

- При новом и смешанном плане каталог не блокирует открытие черновика.
  Одно и то же окно поиска работает при создании и восстановлении
  назначения сохранённого плана. Ищет среди всех своих активных
  экосистем по названию, региону или точному ID, а не среди открытой
  страницы. Похожие названия различаются по региону и ID.
- Поле подтверждения и оба запроса записи сохраняют исходный ID строкой.
  Закрытие окна или смена поиска не применяют устаревший ответ. Навигация
  Telegram закрывает окно выбора до ухода с экрана; выбор не запускает
  создание ресурсов. Временно недоступный каталог можно перечитать.
- Подписанный HTTP + PostgreSQL: назначение после тысячи более свежих
  записей отсутствовало в старой выдаче из 300, но нашлось одним поиском.
  Проверены точный BIGINT выше 2^53, чужие и архивные строки, регистр
  кириллицы даже с C locale и буквальные знаки % и _. Сохранился ровно
  выбранный ID; заданий Telegram не создано.
- [Поиск проектов GitLab](https://docs.gitlab.com/user/search/) показывает
  аналог выбора в большом списке, но это не прямое сравнение. Следующий
  замер: время выбора в настоящем Android WebView при медленной связи.

### Уведомления: продолжение истории без пропусков

- «Загрузить ещё» начинает после последнего показанного события (точное
  время и ID), а не после изменяемого количества непрочитанных строк.
  Поэтому новые события сверху или прочитанные с другого устройства
  не сдвигают границу истории. Точные ID из BIGINT передаются строками,
  соседние события с одинаковым временем не объединяются и не путаются.
- На стенде из 1 200 событий после восьми отметок и двух новых событий
  старый экран пропустил шесть строк из ожидаемой страницы. Новый пошёл
  дальше без пропусков по всем 1 170 более ранним строкам; чужая лента и
  отметка чужой строки не доступны. Старые клиенты могут использовать
  прежний offset, миграция не нужна.
- В Chromium 320/390/1280 раскрытое событие не закрывается при подгрузке.
  Кнопка обновления рядом с фильтрами показывает новое с начала ленты.
  Активный прогресс может переместиться вверх после обновления сервером;
  его положение не фиксируется в старой странице.
- [Принцип курсоров GitHub](https://docs.github.com/en/graphql/guides/using-pagination-in-the-graphql-api)
  служит ориентиром, не сравнением продуктов. Следующий замер:
  стабильность прокрутки длинной истории на Android WebView.

### CRM: полный предпросмотр восстановления

- Вместо короткого системного окна Telegram, рассчитанного на 256 знаков,
  откат открывает прокручиваемое сравнение «Сейчас / После восстановления».
  Видны полные значения изменённых полей, включая переносы строк и массивы.
  Текущее состояние сохраняется в истории. Telegram Back и Escape закрывают
  сравнение без записи, фокус возвращается к версии. При двойном нажатии
  отправляется только один запрос предпросмотра.
- На стенде с заметкой длиной 2 568 знаков прежнее окно в модели Telegram
  отвергалось даже после обрезки полей. Chromium 320/390/1280 показал весь
  текст без горизонтальной прокрутки; кнопки остаются доступны, HTML из
  заметки выводится как текст. Между просмотром и подтверждением свежая
  правка не перезаписалась: запрос получил 412, новый просмотр был обязателен.
  Реальный Android WebView не проверялся.
  Общие стили текстовых полей сохранили ширину, отступы и цвета; весь
  пакет Mini App занимает 919 450 из разрешённых 919 552 байт gzip.
- [Ограничение Telegram](https://core.telegram.org/bots/webapps#popupparams).
  [Google Contacts](https://support.google.com/contacts/answer/7280886)
  описывает восстановление по времени и отдельный просмотр истории;
  сквозное сравнение с конкурентами и реальный замер времени ещё не выполнены.

### Фабрика: отдельные черновики обычного канала и чата

- Название, описание, шаблон @, режим имён, количество, точный адрес,
  первый пост и закреп сохраняются раздельно при переключении типа и
  возвращении на экран в том же сеансе Mini App. Чат не наследует поля канала.
  Очистка с подтверждением затрагивает только текущий черновик.
- Не сохраняются выбранные аккаунты и настройки дополнительных действий:
  после возврата их нужно проверить заново. Черновик не отправляется на
  сервер и не переживает перезагрузку страницы. Никаких изменений в правилах
  создания или проверках прав нет.
- Старый сценарий в Chromium терял 2 поля при возврате и переносил шаблон
  @ из канала в чат. Новый восстанавливает 8 полей на 320/390/1280 px.
  Устаревшие предпросмотр и подтверждение не применяются после переключения,
  а медленная загрузка не открывает фабрику после нажатия «Назад».
  Проверка продолжения черновика не создала ни одного ресурса.
- Сравнительный ориентир: [раздельные черновики Buffer](https://support.buffer.com/en-us/articles/saving-and-scheduling-draft-posts-CBLXg1yFXp).
  Сравнение с другими фабриками не проведено; следующий замер на телефоне:
  время возврата к форме после открытия Гео-сети или карточки ресурса.

### Свои Telegram-ресурсы: поиск по публичной ссылке и @имени

- Из «Поиска по своему» можно открыть карточку своего канала, группы,
  бота или аккаунта по точному @имени либо публичной ссылке Telegram.
  Ссылка на публичный пост ведёт к карточке канала. Для дополнительного
  имени бота требуется подтверждённая привязка. Приватные приглашения не
  отправляются на сервер; параметры запуска не передаются и не выполняются.
  Telegram не вызывается. Обычный поиск по названию сохранён; его переход
  в канал теперь использует Telegram ID, а не номер записи в базе.
- На подписанном HTTP и PostgreSQL: нужная карточка среди 1 000 похожих
  каналов, 0 точных находок → 1; переход из текстового поиска 404 → 200.
  Проверены изоляция двух владельцев, удалённый бот, неподтверждённый
  алиас, отсутствие прав и точная передача BIGINT выше 2^53.
- Chromium 320/390/1280: Enter открывает результат; кнопка Telegram
  «Назад» возвращает в поиск; задержанный первый ответ не подменяет
  вторую карточку. В истории только @имя, без параметров ссылки.
  Сквозной тест: `node deploy/scripts/check_find_resource_dom.mjs`.
- Сжатый пакет 919 522 → 917 517 байт gzip, холодный старт по весу
  187 952 → 187 829 байт. Лимиты не изменены. Тест сводит дерево
  TypeScript, типы нод и точные токены исходников с минифицированными;
  отдельно проверены ASI, шаблонные литералы и изменённые идентификаторы.
- [Документация Telegram о публичных ссылках](https://core.telegram.org/api/links#public-username-links).
  [GitLab CLI принимает полный URL репозитория](https://docs.gitlab.com/cli/repo/search/):
  это ориентир прямого поиска, не конкурентный замер. Следующий замер
  на телефоне: время от скопированной ссылки до нужной карточки.

### Гео-сеть: точный поиск внутри плана

- В карточке плана поиск по городу, названию и фактическому @адресу
  работает по всем целям, не только по загруженной странице. Его можно
  сочетать с фильтром связей: «Без связи», «Недоступные», «В экосистеме».
  Счётчик целей относится к выдаче, а сводка связей по-прежнему ко всему
  плану. Поиск не запускает работу и ничего не записывает.
- Подписанный HTTP с PostgreSQL: на плане из 507 целей запрос к старой
  версии возвращал нефильтрованный список; нужной цели не было на первой
  странице. Новый ответ содержит одну цель и не требует догружать
  остальные. Проверены регистр украинских букв, буквальный поиск %/_, смена
  запланированного @ на фактический, отсутствие доступа к чужому плану
  и переход из «Без связи» в «В экосистеме» после подтверждения.
- Chromium 320/390/1280: Enter, смена фильтра, пустой результат, ответ
  устаревшего поиска, сброс при переходе к другому плану. Доступность
  запуска не зависит от того, скрывает ли поиск ожидающие цели.
  Повтор: `node deploy/scripts/check_geo_membership_dom.mjs`.
- [Поиск и фильтры в GitHub Issues](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/filtering-and-searching-issues-and-pull-requests)
  служат ориентиром, не сравнительным замером. Следующий замер: время
  от открытия плана до находки на реальном Android.

### Серия приватных каналов: очередь, подтверждение и время

- До подтверждения показывается только точная суммарная пауза между партиями:
  у 1 000 целей (20 партий) это 19 минут, а не оценка завершения.
  Паузы внутри партий, оформление и задержки Telegram сюда не входят.
- После запуска счётчик очереди и число подтверждённых каналов разделены.
  Подтверждение требует уникального результата и заказанного оформления.
  Повторившийся ID или неприменённый аватар не увеличивают счётчик.
- По состоянию последней операции видна разница между очередью, выполнением,
  отложенной работой, паузой владельца, нормальным промежутком между
  партиями и неполным результатом. Время «не раньше» считается на сервере
  от результата операции и записанного времени следующей проверки.
  Открывается та же операция по точному ID без поиска по журналу.
- Снимок не запускает операции. На подписанном стенде 12 одновременных
  чтений готовой к проверке партии не поставили дубль в очередь. У записанных
  50 строк дублированный ID и отсутствующий обязательный аватар дали 48
  подтверждённых результатов; серия осталась на текущей партии.
- `tests/test_geo_channel_series_postgres.py` и
  `node deploy/scripts/check_geo_channel_rollout_dom.mjs` (320/390/1280).
  Выигрыш относительно прежнего Infragram: виден фактический результат,
  а не только квитанция очереди. Живые каналы не создавались.

### Обычная Фабрика: из подтверждения сразу в точную операцию

- Раньше успешное подтверждение было коротким уведомлением с номером, без
  прямого перехода. Теперь рядом с кнопкой запуска остаётся «Открыть
  операцию»: одно действие вместо возврата в раздел операций и поиска номера.
  После проверки ответа, потерянного в сети, Фабрика не закрывает форму
  сама: виден результат проверки, и клавиатурный фокус на кнопке.
- После перезагрузки на том же устройстве хранится только последний
  подтверждённый ID, отдельно для пользователя и формы. Незавершённая
  проверка важнее старой квитанции. Повтор проверки и переход не создают
  ресурсы. Неверный ID не открывает карточку; крупный ID, переданный
  строкой, не округляется. Сервер ведёт прежнюю проверку владельца.
- До/после на снимках 320/390/1280. Производственная lazy-сборка Chromium
  прошла 18 сценариев (3 пути × 3 ширины × 2 темы): обычный запуск,
  потерянный ответ с найденной записью, некорректная квитанция с безопасным
  закрытием. Проверены фокус, 44 px, смена владельца, отсутствие повторных
  записей при открытии. Холодный gzip 187 929 B (без изменения), полный
  919 458 B из бюджета 919 552 B.
- `node deploy/scripts/check_factory_launch_receipt_browser.mjs`.
  [GitHub Actions: точный запуск и результат](https://docs.github.com/en/actions/how-tos/monitor-workflows/view-workflow-run-history)
  служит ориентиром, не сравнительным замером. Следующий замер:
  время от подтверждения до первого статуса на Android.

### Журнал: разбор нескольких записей без возвращения к списку

- В карточке записи доступны «Предыдущая» и «Следующая» по уже загруженному
  срезу, с номером и явным указанием, что это не весь журнал. Для трёх
  причин в одном срезе на стенде требовалось 5 действий (не считая фильтра
  и финального закрытия), теперь 3. Смена операции закрывает старую карточку.
- Причину можно скопировать целиком без CSV, включая переносы строк. Если
  браузер запрещает копирование, интерфейс выделяет текст и показывает
  понятное действие. Запись без причины не выдаёт текст заглушки за ошибку.
- Нативные кнопки и диалог: Enter открывает запись, Esc закрывает, фокус
  возвращается к исходной строке. На 320/390/1280 px в обеих темах проверены
  перенос длинного текста, навигация, фокус, недоступный буфер, ошибочная
  загрузка журнала и смена операции. Браузерный сценарий не пишет в API.
- `node deploy/scripts/check_operation_journal_dom.mjs`; сравнимый старый
  экран через `REVIEW_BEFORE=1 OP_VIEW_SOURCE=…`. Холодный gzip 188 007 B,
  ядро 919 544 B, ниже действующих бюджетов. Следующий замер: время разбора
  20 записей на телефоне, включая переход на ещё не загруженную страницу.
  [Sentry — переход между соседними событиями](https://docs.sentry.io/api/events/retrieve-an-event-for-a-project/)
  служит ориентиром, результат сравнения не измерен.

### Рабочий центр: ресурсы впереди настроек

- Запрос, тип и проверка «Требуют внимания» видны сразу. Роль,
  сохранённые фильтры, план описаний и пояснение реестра собраны в
  закрываемую секцию. Активный фильтр роли виден рядом с результатами.
- Название открывает карточку напрямую. Тип, короткая причина и @адрес
  читаются без раскрытия. ID, полная причина, привязка, экосистемы,
  роль и открытие в Telegram остались в сведениях конкретного ресурса.
  Пустые напоминания не занимают три лишние вкладки.
- На собранной Mini App, 390 CSS px, одна и та же выборка из 50
  синтетических ресурсов: от заголовка открытого парка до первой
  строки было 450 px, стало 256 px; высота первой закрытой строки
  196 → 76 px. Проверены 320/390/1280 px в обеих темах, клавиатура,
  прямое открытие карточек, прежние фильтры и следующее/предыдущее
  перелистывание. Не замер времени реального пользователя.

### Календарь: открыть проблему, не прокручивая будущие публикации

- «Запланировано» разделено на даты, текущую работу, историю и проблемы.
  В календаре день считается по времени устройства. Пауза в отдельной
  группе и не выглядит как работа. Проблемы включают ошибку, пропуск
  и частичный результат; успешные и добровольно отменённые исключены.
- Представления используют один ответ, переключаются без повторного
  обращения к серверу; подтверждённые номера открывают точную запись.
  Поздний ответ предыдущей загрузки не заменяет свежий, а повтор после
  ошибки сохраняет выбранное представление. Границы загруженной выборки
  видны, лимит истории не превращается в кнопку без новых результатов.
- Chromium в собранной Mini App, 320/390/1280 px и обе темы, синтетические
  49 ближайших записей и 3 загруженных итога: на 390 px частичный итог
  раньше лежал примерно в 6,4 тыс. px от шапки; теперь на 172 px после
  одного нажатия. Проверены местная дата, клавиатура, прежние параметры
  редактора, точная карточка, возврат, догрузка и повтор запроса.
  `deploy/scripts/check_planner_agenda_dom.mjs`. Сервер расписания,
  запись и Telegram-действия не менялись.
- [Zapier документирует отбор запусков по времени и статусу](https://help.zapier.com/hc/en-us/articles/8496291148685-View-and-manage-your-Zap-history).
  Следующий замер: время от открытия одинаковых загруженных списков
  до разбора нужного сбоя. Сопоставимого замера пока нет.

### Мои сетки: найти и открыть точный собственный проект

- Список теперь ищет по названию, описанию и точному номеру (одинаковые
  имена не мешают); счётчик и переход между страницами показывают весь
  полученный каталог. Фильтр работает в браузере, не обращается к API на
  каждую букву. Шаблоны доступны одним раскрытием над списком, обычная
  кнопка создания по-прежнему в верхней панели.
- На 390 px со 120 синтетическими проектами на первом экране списка
  создаётся 12 строк вместо 120; после одного поиска последний проект
  находится в 317 px от начала сводки вместо 7 965 px прокрутки. Выбор
  переводит фокус к точной открытой схеме. Прежнее контекстное меню
  отделено от открытия строки; клавиатура и длинный текст проверены.
- Сбой базы больше не выдаётся за отсутствие своих проектов; повтор
  сохраняет поиск, ответ старого сеанса не замещает новый, неверный
  ответ не открывает действия схемы. Один прежний запрос только для
  владельца. Проверки: Chromium 320/390/1280, светлая/тёмная темы,
  прежние сценарии создания из шаблона и просмотра плана; 27 тестов
  подписанного маршрута и смежных сценариев на PostgreSQL/статике.
  Холодная сборка 188 331 B, ядро 918 567 B gzip; поиск грузится при входе.
- Ориентир смежной категории: [GitLab — список и действия проектов](https://docs.gitlab.com/user/project/working_with_projects/#manage-projects-with-the-actions-menu).
  Прямого сравнительного замера нет. Следующий критерий: скорость
  первого открытия собственного каталога на слабом Android с тысячей
  проектов; объём серверного ответа в этом проходе не уменьшался.

### Вебхук собственного бота: понятный ответ и проверяемое отключение

- Статус настройки, очередь и последняя ошибка Telegram видны отдельно.
  Дата ошибки отличает историю от текущего состояния. Если Telegram
  не подтвердил данные, экран не говорит «вебхук не установлен» и не
  рисует нулевую очередь. Одна кнопка повторяет чтение без смены экрана.
- По умолчанию виден только хост. Полный адрес открывается отдельно с
  предупреждением и не остаётся в разметке закрытого блока. Адрес из
  текста ошибки скрыт. Ответ предыдущего бота не меняет текущую карточку.
- Отключение требует нативного подтверждения с именем и номером бота.
  Команда не запрашивает очистку очереди; после ответа выполняется
  отдельное чтение. Неуспешный ответ больше не выдаётся за отключение,
  повторного удаления без нового решения нет.
- Chromium на 320/390/1280 px в обеих темах: три дефекта старого экрана
  воспроизведены в 6 из 6 комбинаций; на новой сборке все 6 прошли.
  Проверены клавиатура, точное копирование по запросу, длинное имя,
  переключение бота во время запроса и очередь 9 до/после отключения.
  20 смежных тестов с PostgreSQL и подменой Telegram. Холодный gzip
  188 334 B, ядро 918 427 B; отдельный экран подгружается при входе.
- Ориентир диагностики событий: [история запусков n8n](https://docs.n8n.io/workflows/executions/all-executions/).
  Сравнительного замера ещё нет. Следующий критерий: время до
  правильного решения при разборе проблем нескольких своих ботов.

### Облако: поиск по всему личному каталогу и карточка до скачивания

- Поле «Имя файла» ищет буквальный фрагмент во всех собственных файлах, а
  не только в первой пачке. Регистр кириллицы и латиницы не меняет
  результат; `%` и `_` не считаются шаблоном. Запрос только по нажатию,
  имя не отправляется в URL. Старые клиенты могут использовать прежний GET.
- Список по 20 строк, с точным счётчиком и переходом фокуса после смены
  страницы. Выбранный файл открывает карточку по своему ID без загрузки
  содержимого. Предпросмотр медиа, скачивание и удаление раздельны.
  Удаление требует подтверждения с именем выбранного файла.
- Сбой чтения сохраняет фразу и предлагает повтор. Нет совпадений,
  непроверенные копии и недоступная часть файла различаются. Запоздалый
  ответ предыдущей страницы или сеанса не меняет текущий.
- Синтетический каталог 241 файл. В Chromium 320/390/1280, обе темы:
  200 → 20 строк на первой странице; старый файл найден одним запросом
  после ввода имени; открытие карточки PDF: 1 → 0 загрузок содержимого.
  Длинное имя, клавиатура, повтор, границы страниц, отмена удаления
  и контрольные скриншоты в `deploy/scripts/check_cloud_catalog_dom.mjs`.
  21 тест в целевой группе PostgreSQL, включая изоляцию имён владельцев.
- Ориентир: [поиск файлов Google Drive](https://support.google.com/drive/answer/2375114).
  Сопоставимого замера нет. Следом измерить задержку поиска по имени
  на десятках тысяч личных файлов и на слабом Android.

### Итог операции: к причинам без прокрутки параметров

- Под итогом завершённой операции появились кнопки «Ошибки», «Таймауты» и
  «Ожидание Telegram», только когда такие записи найдены в журнале.
  Это число записей, не число уникальных целей. Кнопка открывает исходный
  серверный срез, переводит фокус к нему и ничего не запускает повторно.
- Уже включённые поиск или срез по аккаунту не выдаются за весь журнал.
  Сбой загрузки, отсутствие записей и истёкший срок хранения видны отдельно.
  Чужой или поздний ответ не может заменить причины в открытой карточке.
- Синтетическая проверка своих ресурсов, 4 000 записей и 70 параметров:
  на 390 px путь к кнопке ошибок сократился с 4 534 до 174 CSS px от
  заголовка и одного нажатия. Автоматических запросов сверх прежней
  загрузки журнала нет. Действующие фильтры, строки и их диалоги сохранены.
- `node deploy/scripts/check_operation_review_dom.mjs` и смежный
  `check_operation_journal_dom.mjs` на production lazy build, 320/390/1280
  в обеих темах; снимки до/после, клавиатура, прерванная загрузка, истечение
  срока и пустой журнал. Холодный gzip 188 336 B, ядро 918 997 B.
- Ориентир: [разбор ошибок в Sentry](https://docs.sentry.io/product/issues/issue-details/).
  Сопоставимого замера нет. Следом измерить время разбора в длинном журнале
  по нескольким целям; число записей не заменяет такую оценку.
