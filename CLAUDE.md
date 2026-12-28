# Infragram (Pablo)

The product is `tg-manager/` (Telegram bot + Mini App, Postgres). Its rules for agents are in
`tg-manager/CLAUDE.md` and `tg-manager/docs/AGENT_PROTOCOL.md`; read them before changing anything there.
`assistant/` is the owner's personal bot, started next to tg-manager by `start-all.sh` in the same container.

The default branch `claude/telegram-bot-services-xfAh6` deploys to Railway on every push, so a red check there
reaches production. Its tests workflow only runs on `tg-manager/**` changes; `check.yml` runs on every PR.

You're done when `bash scripts/check.sh` passes and you've followed `.claude/skills/verify/SKILL.md`. Put both
outputs in your report or PR. The full suite (~20 minutes with Postgres) runs in CI; tg-manager/CLAUDE.md asks
not to run it locally. If you couldn't run something, say it's unverified instead of reporting a pass.

The repo's Claude settings live in two places: `.claude/settings.json` here (cloud sessions start at the repo
root) and `tg-manager/.claude/settings.json` with the workspace guard hooks (sessions started inside tg-manager).

Real Telegram accounts, sessions (`*.session`) and `.env` files hold credentials; tests use synthetic data and the
stub pool from `tg-manager/tests/conftest.py`.

Owner's top requirement (25.12.2026): read `tg-manager/docs/OWNER_REQUIREMENTS.md` before any work.
