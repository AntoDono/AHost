# Job metrics

AHost can show how jobs are doing over time: which types are queued most, how long they wait and run, what fails, and
which machine and card do the work. The numbers come from a file of events that another program appends to, for example
the web app that queues the jobs. AHost only reads it.

![Metrics](images/metrics.png)

## Turn it on

```toml
[jobs]
events_file = "/var/lib/shop/job-events.jsonl"
```

Then restart the dashboard (`sudo systemctl restart ahost`). Without `events_file`, metrics are off. It works with
`[jobs] enabled = false` too, because nothing is read from Nomad.

The dashboard runs as the user `ahost`, so that user needs to read the file and list its folder. `ahost job metrics` reads
the file as you.

```bash
ahost job metrics           # tables with a column for 24 hours, 7 days, 30 days and all time
ahost job metrics --json    # the same numbers, and what the dashboard gets from /api/job-metrics
```

## Events

One JSON object per line, UTF-8, ending in a newline. Append each line with a single write.

```json
{"v":1,"event":"queued","at":"2026-12-26T04:00:00Z","ref":"9f2c4e1ab03d77c5","job_type":"text","size":"10-100MB"}
{"v":1,"event":"started","at":"2026-12-26T04:00:12Z","ref":"9f2c4e1ab03d77c5","job_type":"text","machine":"box","card":"RTX 3060"}
{"v":1,"event":"finished","at":"2026-12-26T04:03:40Z","ref":"9f2c4e1ab03d77c5","job_type":"text","ok":true,"code":"ok","machine":"box","card":"RTX 3060"}
{"v":1,"event":"local","at":"2026-12-26T04:05:00Z","job_type":"photos-resize","ok":true}
```

| Field | Value |
|---|---|
| `v` | `1` |
| `event` | `queued`, `started`, `finished`, or `local`: the work ran in a visitor's browser and never reached a server |
| `at` | time in UTC, `YYYY-MM-DDTHH:MM:SSZ`, optionally with a fraction of a second |
| `ref` | 16 lowercase hex characters that tie the events of one job together. Make it at random for this file alone |
| `job_type`, `code` | up to 40 lowercase letters, digits, `-` and `_` |
| `size` | `<10MB`, `10-100MB`, `100MB-1GB` or `>1GB`. Checked, not shown yet |
| `ok` | `true` or `false` |
| `machine` | up to 63 letters, digits, `.`, `-` and `_` |
| `card` | the card's model, up to 64 characters |

Each event has exactly the fields of its example. A line with a missing or unknown field, a value of another shape, or
more than 4096 bytes is skipped. The number of skipped lines is shown, their content never is.

### Only anonymous fields, and why

There is no field for a person, an account, an address, a file name, an order number or a message, and a line that
brings one is dropped whole. Everyone who can sign in to the dashboard sees the metrics, and the file may be kept for
years, so nothing in it should say who used the service or what they sent. A strict format also turns a mistake in the
program that writes the file into a count of skipped lines, instead of private data on a screen.

AHost can't check what the values mean. That part is up to the program that writes them:

- `ref` must not be an order id, or a hash of one, and nothing should record which order it belonged to.
- `code` and `job_type` come from a fixed list, never from a message or a file name.
- A skipped line stays in the file. If one holds something private, remove it there.

## What the numbers mean

- **Queued** counts jobs by when they were queued. **Wait** goes by when a job first started, **run time**, **failures**
  and **time per machine and card** by when it finished. So a job queued 25 hours ago that finished an hour ago counts
  as finished in the last 24 hours, not as queued.
- **Wait** is from queued to the first start. **Run time** is from the first start to the last finish, whether the job
  worked or not, so it includes any attempt in between.
- **Median and 95%**: half of the jobs took at most the median, and 95% took at most the other number.
- **Waiting** and **running** are now, whatever time span is picked.
- **Went silent** is a job that was queued or started over 24 hours ago with nothing heard since: a crash, or a lost
  event. It no longer counts as waiting or running. If it does finish, it counts as usual.
- Events may come in any order and more than once. If a job finished twice, the later result counts. `local` events have
  no `ref`, so a repeated one counts twice.
- Clocks of two machines can disagree. A wait or run time that would be below zero counts as zero.

## The file

- **Missing file**: the page says there are no events yet and picks it up when it appears.
- **Half-written last line**: left alone until its newline arrives.
- **Rotation**: rotated files next to it are read too, named `<file>.1` or `<file>-20261226`, with or without `.gz`. So
  "all time" is as far back as the files you keep. Both ways logrotate works, renaming and `copytruncate`, are fine.
  After a rotation everything is read again. A damaged `.gz` is reported as an error, not left out silently.
- **Size**: the dashboard keeps what it has read and then reads only new lines. The first read happens in slices of
  under half a second, with progress on the page, so other pages keep working. A million lines (122 MB) took about 4
  seconds and 90 MB of memory on an Apple silicon Mac; other requests took up to 0.4 s meanwhile. The numbers are
  worked out at most every 10 seconds, only while someone has the page open.

`uv run python tools/job_events.py events.jsonl --count 6000` writes a file of made-up events to try it with.
