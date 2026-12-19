# Review instructions

Failure in this repo means a mass operation (broadcast, join, report, factory run) acts on real Telegram accounts
or people twice, on the wrong owner's resources, or without the owner's confirmation; an account or session gets
banned or leaked; or one customer sees another's data. That's always Important.

- A claim about behavior needs a file and a line as evidence.
- If a bug is part of a pattern, say so, so every case gets fixed.
- Mutating executors are idempotent and stoppable; a renamed idempotency door is still in the registry the
  `tests/test_every_*.py` ratchets read.
- Every query and route is scoped to the owner; Mini App routes check Telegram `initData` on the server.
- Settings are read in `config.py`, not with `os.getenv` elsewhere (the quality gate checks added lines).
- User-facing text is Russian.
- A test deleted, skipped or loosened to get green is Important.
- Skip `schema_v*.sql` history, lockfiles, generated code and anything CI already checks.
- Style and naming are a Nit. Report five of those at most.
- On a new round, review only what changed since your last review.
