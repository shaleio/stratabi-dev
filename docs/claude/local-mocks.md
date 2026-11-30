# Local mocks: Docker, and Athena-style SQL without Athena

CLAUDE.md section 6 runs an S3 mock inside `samples/mock-aws/serve.py`. This guide covers the
two things developers ask for next: the mock in a container, and tiles whose data would come from
Athena SQL in a real install.

## The S3 mock in Docker

A container keeps the mock running between commands and processes (the in-process mock disappears
when `serve.py` stops). Any S3 mock that accepts any credentials works; moto's image is the
smallest step from section 6:

```bash
docker run --rm -d -p 5000:5000 --name stratabi-mock-s3 motoserver/moto    # pin a tag for repeatable runs
python samples/mock-aws/serve.py --endpoint-url http://127.0.0.1:5000        # seed it, serve the app
python samples/mock-aws/serve.py --endpoint-url http://127.0.0.1:5000 --check --dashboards ./my-dashboards
docker stop stratabi-mock-s3                                                  # the data goes with it
```

`--endpoint-url` makes `serve.py` seed and use that endpoint instead of starting its own. Without
Docker, a `serve.py` already running in the background works the same way: point a second command at
its port (`--endpoint-url http://127.0.0.1:5055`). If Docker is installed but not running, start
Docker Desktop (or the daemon) and wait until `docker info` answers.

LocalStack also works (`docker run -d -p 4566:4566 localstack/localstack`, then
`--endpoint-url http://127.0.0.1:4566`). Its free edition has no Athena, so the SQL pattern below
applies there too.

## Athena-style tiles, run locally

There is no local Athena. Keep the production shape and swap only the executor:

1. **Write each tile's SQL once**, in `sql/<tile_id>.sql`, in Athena's dialect (Trino), returning
   exactly the columns the tile binds (`stratabi design guide`, section 4b).
2. **Run it locally with DuckDB** (`python -m pip install duckdb`) over local CSV or parquet files
   that have the same columns as the Athena tables, writing one result per tile:

   ```python
   import duckdb, pathlib
   con = duckdb.connect()
   con.execute("CREATE VIEW orders AS SELECT * FROM read_csv_auto('raw/orders.csv')")
   for sql_file in sorted(pathlib.Path("sql").glob("*.sql")):
       out = f"my-data/{sql_file.stem}.parquet"
       con.execute(f"COPY ({sql_file.read_text()}) TO '{out}' (FORMAT parquet)")
   ```

   Name the views after the Athena tables so the SQL runs unchanged. DuckDB reads most Trino SQL
   as is; where they differ, keep the Athena text in `sql/` and put the local variant beside it
   (`<tile_id>.duckdb.sql`), for example `date_add('day', -30, current_date)` (Trino) against
   `current_date - INTERVAL 30 DAY` (DuckDB), or `approx_percentile(x, 0.95)` against
   `quantile_cont(x, 0.95)`.
3. **Stand-in tiles read the results**: in the local dashboard, each such tile has
   `"exec": {"type": "cache", "cache_s3_uri": "s3://stratabi-mock/data/<tile_id>.parquet"}` and the
   block it will keep in production. Serve or check with `--data ./my-data`.
4. **For AWS**, the same tile gets `"exec": {"type": "athena", "database": "<db>"}` and
   `"query": {"sql": <the file's text>, "params": {...}}`; nothing else changes. Keep two files
   (`dashboard.local.json`, `dashboard.json`) or generate the local one from the real one with a
   small script that swaps `exec`.

What the local run cannot show: inputs re-running SQL with new `:params` (a cache read takes no
parameters; render one result per value you care about), Athena's cost and speed (bytes scanned),
and async runs. Say so when you report.

## Lambda-style tiles

A module function is plain Python: run its handler against the mock and read the result with a
stand-in tile. See `modules.md`.
