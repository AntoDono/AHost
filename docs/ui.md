# Web UI

## Stack

- **Bun** as package manager and script runner
- **Nuxt, SPA mode** (`ssr: false`), built with `bun run generate` to static files that the AHost API serves:
  one process, one port, no Node server in production
- **Nuxt UI** (Tailwind v4 components: tables, forms, modals, toasts, command palette)
- **@nuxt/icon** with Iconify sets **lucide** (interface) and **simple-icons** (runtime logos: Python, Node, Django,
  FastAPI…), installed locally (`@iconify-json/lucide`, `@iconify-json/simple-icons`) so icons work offline
- **@nuxt/fonts**, self-hosted, so there are no third-party font requests at runtime
- API types generated from the FastAPI OpenAPI schema (`openapi-typescript`), so UI and backend can't drift
- Live logs and status over Server-Sent Events

```bash
cd ui
bun install
bun run dev         # proxies /api to the dev API on 127.0.0.1:9900
bun run generate    # -> .output/public, served by ahost
bun run lint        # eslint: Vue, TypeScript and CSS, no comments allowed
bun run typecheck   # vue-tsc; older pages still have errors, so CI doesn't run it
```

Scripts run Nuxt on Bun's runtime (`bun --bun nuxt ...`): Nuxt 4's tooling `require()`s ES modules, which Node only
supports from 22.12. `deploy/install.sh` builds the UI as the invoking user and installs only the static output
(root-owned) to `/opt/ahost/ui`.

## Pages

**Dashboard** (the rack) · **App** (drawer: overview · logs · config · history) · **GPUs** · **Metrics** · **Ports** ·
**Create hosting** · **Settings** (users, server config, observed units).

## Design direction: "patch bay"

**Subject:** a control panel for one operator running a dozen or more web and GPU apps on one server.
**The page's job:** show at a glance what's up, what's where, and what's using which card, and make fixing it one click.

The pain AHost removes is never knowing *which port goes where*, so the UI is modeled on a **rack patch bay**:
each app is a strip of equipment, and each strip shows its wiring.

**Signature element: the routing strip.** Each app row reads left to right as the path a request takes:

```
 ● blog-api       api.example.com ──▶ :10003 ──▶ ahost@blog-api ──▶ —          ▮▮▮▯ 2m ago
 ● whisper        asr.example.com ──▶ :10007 ──▶ ahost@whisper  ──▶ [RTX 3090]  ▮▮▮▮
 ○ discord-bot    (no domain)                    ahost@discord-bot              ▮▮▯▯
```

Domain → port → service → GPU, drawn as thin "patch cables" in the app's cable color. Hovering a port lights its cable
across the page. The Ports view shows every cable in the range, plus listeners AHost doesn't manage. This is the one
bold element; everything around it stays quiet.

**Palette:** steel and signal, light-first.

| Token | Hex | Use |
|---|---|---|
| `steel` | `#DCE1E5` | page ground (powder-coated rack) |
| `panel` | `#F5F7F8` | strips, cards |
| `ink` | `#1B232C` | text |
| `cable` | `#2D6BD8` | primary actions, links, active cables |
| `signal` | `#E8A400` | amber LED: starting, attention, pending apply |
| `fault` | `#D0433F` | failed, health check down |

Running = a small green LED `#2EA043` with a soft glow, the only skeuomorphic touch.
Dark: ground `#15191E`, panel `#1E242B`, same signal colors.

**Type**
- Labels and section heads: **Barlow Condensed**, uppercase, +6% tracking, like silkscreened equipment labels. Used sparingly.
- Body/UI: **Instrument Sans**
- Data (ports, domains, PIDs, logs, diffs): **IBM Plex Mono**

**Layout:** narrow left rail; the main area is the rack of strips. Clicking a strip opens a right-side drawer, so you
never lose the rack.

**Motion:** two moments only: a cable lights on hover, and the LED pulses while a service is starting. Both are off
under `prefers-reduced-motion`.

**Copy:** plain verbs, sentence case. Buttons say what happens ("Restart service", "Apply changes",
"Remove from hosting"), and toasts reuse the verb ("Service restarted"). Errors say what failed and what to do next:
"nginx rejected the config: unknown directive 'proxy_bufer' on line 12. Nothing was changed."

**Quality floor:** works at phone width, visible keyboard focus, every status also has a text label (never color alone).

## Controls

Every strip, and the drawer header, has **Start**, **Stop**, **Restart** (`lucide:play`, `lucide:square`, `lucide:rotate-cw`),
enabled only when they make sense.
- **Stop** = stay stopped (stop + disable). It confirms and names what goes offline ("api.example.com will stop responding").
- **Start** = enable + start. **Restart** doesn't confirm.
- While running, the LED pulses amber. It turns green only when systemd reports *active* **and** the health check passes;
  red with the last log lines if it doesn't come up within the start timeout.
  Toasts: "Service restarted" / "Restart failed: health check /healthz returned 502".
- Multi-process apps: buttons act on the whole app; the drawer has per-process restart.
- Bulk: select strips to restart or stop them together.
- Every action lands in the app's History tab.
- Observed units show the buttons disabled, with the tooltip "Managed outside AHost".

## Logs

Every strip has a **Logs** button (`lucide:scroll-text`, key `L`). It opens the drawer's Logs tab:
- live tail over SSE with a **Follow** toggle; scrolling up pauses it
- sources: **App** (journal) · **Web requests** (the app's nginx access log) · **Web errors** (its nginx error log)
- process picker for multi-process apps; each line tagged with its process
- filters: text search with highlighting, level (errors / warnings / all), time range (live, 15m, 1h, 24h, **since last restart**)
- lines colored by level; JSON lines expand on click
- **Download** the view as `.log`; **Copy** a selection
- a failing strip shows its last error line inline on the dashboard

## Create hosting

A multi-step form on the left, and a live **"what Apply will do"** preview on the right (mono, as a diff, the same output as
`ahost plan`).

1. **Basics:** name, project folder (picker limited to `allowed_roots`), type: app / static site / app + static
2. **Runtime:** auto-detected (`.venv`, `venv/`, `uv.lock`, `environment.yml`, `package.json`); start command with `$PORT`
3. **Port:** auto, or manual (checked live against the registry and listeners: "used by X")
4. **Domains:** live DNS check (resolves here ✓ / not yet), HTTPS toggle (issued on apply once DNS is ✓)
5. **Routing:** WebSocket ✓, streaming ✓, timeout, max upload, static folders, extra processes/routes
6. **GPUs:** card picker by name and bus ID with live memory and current users; stored as UUIDs
7. **Environment:** key/value editor, env file picker, masked secrets
8. **Isolation:** sandbox level, writable paths, shared caches, memory/CPU limits
9. **Health & restart:** health path, restart policy, depends on (postgres, redis…)

**Apply** streams progress step by step. **Remove from hosting** (in the drawer) removes everything AHost generated and
frees the port; it keeps the project folder, its data and the certificate (with a checkbox to delete the cert).
You confirm by typing the app name.

## GPU view

Each card is a horizontal bar sized by its VRAM, so a 32 GB card is visibly longer than a 12 GB one. It's filled with
segments colored by the app using that memory, including services AHost only observes.

## Machines and Queue

- **Machines** (`pages/machines.vue`): what `ahost top` shows, live, for every machine, with the queue under it. See
  [below](#live-machines).
- **Queue** (`pages/queue.vue`): the job queue that AHost runs on Nomad, polled every 2.5 s while the tab is visible.
  With jobs turned off it says so and shows nothing else. Submit a job by manifest name, filter runs by state, cancel (asks first) or retry.
  A run opens a drawer with its details and its stdout or stderr, refreshed every 4 s while it runs. Logs are the last
  1 MiB. `/queue?run=<run id>` opens that run once. A job manifest that can't be loaded is listed with its error.

The routes are in `src/ahost/api/jobs.py`. Reads use `src/ahost/jobs/service.py`; the `POST` routes call the root helper
through `src/ahost/jobs/actions.py`:

| Route | Answer |
|---|---|
| `GET /api/live?since=<time>` | the Machines page: readings, history and queue |
| `GET /api/machines` | `{machines}` |
| `GET /api/jobs` | `{runs, specs, invalid, enabled}` |
| `GET /api/jobs/{run_id}` | the run |
| `GET /api/jobs/{run_id}/logs?kind=stdout` or `stderr` | `{text}` |
| `POST /api/jobs` with `{name}` | the new run |
| `POST /api/jobs/{run_id}/cancel` | `{ok}` |
| `POST /api/jobs/{run_id}/retry` | the new run |

Errors carry a plain `detail`: 404 for an unknown run or manifest, 409 when the run is in the wrong state, no GPU can
serve it, its manifest is invalid, the helper refuses the setup or jobs are off, 503 when Nomad is unreachable, refuses AHost's tokens or fails, 502
when it rejects a request. With jobs off, the two list routes answer with empty lists.

### Live machines

`src/ahost/api/live.py` runs the readers of `ahost top` (`top/monitor.py`, imported and never changed) in one
background thread of the dashboard, so ten open tabs cost as much as one.

- **Pace:** once a second while someone has the page open, and until 15 s after. Otherwise once in about 11 s,
  and once a minute after 10 minutes without a viewer, which is enough for the charts to be filled when the page opens. App manifests are read at most every 5 s and Nomad's nodes and
  queue at most every 2 s.
- **History:** at most 375 samples in memory, and an answer carries the last 5 minutes. Nothing is written to disk. The
  page sends the time of its newest sample as `since` and gets only what came after it.
- **Queue:** at most 50 active and 10 finished runs per answer. `counts` covers all of them.
- **A machine that doesn't answer** is a state (`offline` or `stale`, with a note), never an error. It leaves a gap in
  its charts. When Nomad is down, this server still shows.
- **Not reported by Nomad:** network, disk traffic, load and swap of the other machines. Their panel has no network
  cell instead of an empty one.
- **CPU:** the System page and this thread share one pair of `/proc/stat` readings, so `take_cpu_turn` keeps them at
  least 0.4 s apart. Closer than that, a reading would be noise. A page waits at most 1.5 s for its turn, then reads anyway.
- **A disk that hangs** can't hold anything up: the reading of this machine gets 3 s. After that the machine shows
  "a local disk does not answer" and no new reading starts until the stuck one ends.
- **Polling, not a stream:** each request goes through the normal sign-in check, so signing out ends it at once.

The page:

- `DotChart.vue` draws on a canvas: a dot grid, dots lit up to the value and a line on top. A column is the mean of its
  few seconds and keeps its place in time, so nothing jumps between readings. It redraws only when it would move by a
  pixel, once a second under `prefers-reduced-motion`. Pointing at it shows the time and value.
- Network draws up above and down below one line, on one scale.
- One color per kind of reading (`--ah-cpu`, `--ah-mem`, `--ah-net`, `--ah-disk`, `--ah-gpu`), used for its heading and
  its marks. Numbers stay in the text color, except amber from 75% or 70 °C and red from 90% or 85 °C.
- **Full screen** hides the menu, scales the type with the screen and puts the queue at the side. `/machines?kiosk=1`
  opens that way, for a wall monitor. Escape leaves it.
- `tools/demo_server.py` serves made-up machines, `--idle` quiet ones.

## Code notes

The UI code carries no comments (`ui/eslint/no-comments.js` rejects `//`, `/* */`, `<!-- -->` and CSS comments);
what they said lives here.

- `useApi`: every API call is same origin with the session cookie and sends the `X-AHost` header the server requires
  on changes.
- `useOverview`: one live overview shared by every page, polled every 5 s while the tab is visible.
- Patch-cable colors (`utils/format.ts`): every app and service on the page gets its own color, assigned in name order
  from the overview, so neighbours in a GPU bar never share one. Names the overview does not know yet get a hash
  color.
- `AppStrip`: a click anywhere on the strip opens the app, except on its own buttons and links, and not while text
  is selected (so domains and ports can be copied).
- Landing page (`pages/index.vue`): it is on the open internet, so it must not show anything about the server; its
  routing strip uses example data only. The cables light up one after another, like a request travelling the path.
- Router page: one shared domain, one path per app. Paths can be reserved first and assigned later; each change edits
  a copy, PUTs the whole router and is made live in one step (nginx -t and reload, undone on failure). Removing a
  path needs a second click. The domain is drawn as a trunk line with each path branching off it; a reserved path
  is an unplugged, dashed lead.
- Create hosting: "Host a new app here" on the Router page opens `/new?router=<name>&path=/reserved`. Reserved paths
  can be used as they are; "New path" makes one on the spot.
- System page: 16 core columns, one cell per hardware thread (threads of a core share a column). Load heat runs
  steel, cable blue, signal amber, fault red; text is white on mid and dark blue and on red, dark on pale cells and
  on amber.
- `/gpus` redirects to `/system`, where the GPU view now lives.
- `nuxt.config.ts` bundles the icons in use so the dashboard never fetches from a CDN and the CSP stays `'self'`.
- Theme tokens in `main.css`: "cable" is the primary blue (#2D6BD8 at 600), "signal" an amber LED (#E8A400 at 500);
  rack tokens (steel and signal) are defined light first. The silkscreened label style is used sparingly and the
  status LED is the only skeuomorphic touch.
