# Local release evidence

Use a clean checkout of the **exact** candidate, after the collector itself is
committed. Set the full Git commit and its expected tree from the release
manifest or a separately verified Git ref; do not substitute a mutable branch
name. From the `tg-manager` directory:

```sh
python deploy/scripts/check_release_evidence.py \
  --commit "$CANDIDATE_SHA" --tree "$CANDIDATE_TREE" \
  --pg-bin /path/to/postgresql/bin > /tmp/pablo-release-evidence.json
```

Use the project's Python environment (including `asyncpg` and `aiohttp`) and
local PostgreSQL binaries. The collector calls the existing synthetic bulk
contact field gate on its disposable fixture database. It checks HEAD, tree and
clean checkout before and after running; staged, unstaged and untracked
changes fail the check. Keep the report outside the checkout.

Stdout is one versioned JSON object for a valid invocation; diagnostics from
the underlying gate remain on stderr. Exit 0 requires a matching, clean
snapshot and validated synthetic results. Exit 1 denotes a failed check;
argument errors use exit 2. The timing measurements are descriptive and are
not a production performance threshold.

`synthetic.status` describes only the local fixture. `railway.status` is always
`not_checked`; the collector never calls Railway or Telegram. To label a build
as deployed, separately obtain the Railway deployment ID, terminal status and
deployment commit from the correct environment/service. Require that commit
to match the SHA in this artifact and retain the Railway evidence alongside
it. Neither artifact proves the claims of the other.
