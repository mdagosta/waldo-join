# The relay in epiphyte

`relay.py` runs as its own script: a `ThreadingHTTPServer`, a sqlite file and a local clone of the
runs repo. In production it moves into epiphyte, which already has the deploys, logs and the
rest of a service's upkeep, and its sqlite goes to the DigitalOcean managed Postgres, whose backups
cover it. One relay on one machine stays the design: it commits through its own clone.

The join protocol doesn't change; joiners and the runs repo can't tell the difference. The
standalone relay stays too, on sqlite by default, for anyone trying it from a fresh clone.

## What it keeps today

- **sqlite** (`<state>/queue.sqlite`, `Relay`, relay.py:294):
  - `queue`: signed records accepted (201) but not yet committed; emptied after each batch
    commit. This is the one table whose loss loses work: a record the relay said yes to.
  - `segments`: a row per segment (series, number, run, state, `ends_after`).
  - `series`: a row per series (the organizer's key, the highest plan version seen).
- **The runs repo clone** (`<state>`): every commit and roll goes through it. It can be cloned
  again from GitHub, so it needs no backup.
- **Packages** (`Directory`, `<state>/packages`): uploads up to 2 GiB each, by sha256. Local disk
  in a first cut; the open question below.
- **The GitHub App key** (`--key`): a secret, in epiphyte's own secret store.

## The shape

`Relay` already holds the logic, apart from `Handler`, which only routes. So:
1. Both databases: sqlite stays the default, so a fresh clone runs a relay with nothing to set up;
   `--database postgresql://...` picks Postgres, which production uses. `Relay` takes a connection;
   the queries that differ get one version per database: `INSERT OR REPLACE` against
   `ON CONFLICT ... DO UPDATE`, the `PRAGMA table_info` check against a migration, `ORDER BY rowid`
   against a serial `id`. The tests run on both (Postgres in a container on Colima).
2. The `threading.Lock` stays for one process; if epiphyte runs several, a Postgres advisory lock
   around the batch commit and a roll, so only one commits.
3. epiphyte's handlers for `GET /runs/...`, `GET /packages/<sha256>`, `POST /records`,
   `/requests` and `/packages/<sha256>`, calling `Relay` as `Handler` does. Git and GitHub calls
   block: they go to a thread pool. `Relay.run`, the batch loop, becomes a periodic task.
4. The organizer's commands (`announce`, `start`, `next`, `finish`) run against the same database,
   as epiphyte commands or still from relay.py with a `--database` URL.

## Steps

- [ ] relay.py: `Relay` takes a connection; tests pass on sqlite as they do now.
- [ ] Postgres beside it (`--database`), and the same tests against a local Postgres (a container
  on Colima).
- [ ] How epiphyte takes the code: import waldo-join's relay at a pinned commit, not a copy, so a
  fix lands in both.
- [ ] epiphyte's handlers and the periodic task; tests/test_endpoints.py run against it.
- [ ] A log file and a health endpoint, which epiphyte likely gives for free (the log file is
  under Found in STATUS.md).
- [ ] Move a series off the sqlite relay: drain the queue (a batch commit with nothing left), copy
  `segments` and `series` into Postgres, point joiners at the new URL.

## Open

- Packages: a volume on the machine, or DigitalOcean Spaces. Spaces makes them backed up and
  lets `GET /packages` redirect rather than stream 2 GiB through epiphyte.
- relay.py is a uv script (`pyjwt`, `pyyaml`); epiphyte imports it as a module, so it may need to
  become one (`relay/` with `__init__.py`), with the script a thin wrapper.
