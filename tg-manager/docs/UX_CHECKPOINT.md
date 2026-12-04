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
