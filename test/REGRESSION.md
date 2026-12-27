# Regression checks

Run these commands from a clean checkout with Python 3.10 and Node.js 24.
The GitHub workflow uses hosted runners with read-only repository access.

## Every branch push and pull request

```sh
python scripts/regression.py quick
```

This checks Python and JavaScript syntax, runs the Node test files and runs
the small standard-library Python suite. It needs no application dependencies.

## Local image codecs

Run `python scripts/regression.py native` with Wand and an AVIF-capable
ImageMagick 7 installation. These two codec checks require the native
dependencies and fail if skipped. The other replacement, navigation and
external catalog checks run in the regular PR suite.

## Pull requests

Use a fresh virtual environment with Google Chrome installed.

```sh
python -m pip install -r test/requirements-ci.txt
python -m pip check
python -m playwright install webkit
python scripts/regression.py pr
```

On Linux, use `python -m playwright install --with-deps webkit`.
The PR suite runs after the quick checks. It exercises search, reader settings,
login, shelves, maintenance, database recovery and browser interactions with
synthetic fixtures. The thumbnail script has its own argument parser and runs
separately. An empty required module or a skipped required Python test fails
the run. Add new required modules to `PR` in `scripts/regression.py`. Optional
hardware benchmarks and the rest of the test directory run separately.

## Before deploying reviewed code on the library host

Keep the config, queries, candidate lists and reference metrics in a private
directory outside Git tracking. Never run unreviewed PR code against a real
library. The private command refuses CI environments. Run it manually from
the reviewed checkout before updating the server, and stop on a nonzero exit.

```sh
python -B scripts/private_regression.py "$LOCAL_REGRESSION_CONFIG"
```

The JSON config uses paths relative to the config file or absolute paths.

| Key | Meaning |
| --- | --- |
| `metadata` | Calibre metadata SQLite file, opened read-only |
| `cases` | JSON array of `[group, query, relevant_book_ids]` rows |
| `candidates` | JSON Lines, one ordered list of distinct candidate book IDs per case |
| `ranking_only` | Optional array of groups without verified relevance labels |
| `books`, `queries`, `scored`, `hits`, `sha256` | Approved reference values |
| `max_p95_ms` | Local time budget for the 95th percentile, in milliseconds |

For a new reference, first run the same command on a trusted baseline with
`--measure` and only the input paths and group selection. Review its metrics,
copy the five reference fields into the private config and set a positive
latency budget. Measurement mode never approves a deployment. Review a changed
fixture or ranking before replacing its reference.

The digest includes every input and the entire ordered result for every case.
Only labeled groups contribute to Top-5 hits. The timer covers candidate
supplementation and local reranking across the catalog. Live retrieval,
embedding inference, account visibility and page rendering are outside this
measurement. No private data is needed by the GitHub workflow.
