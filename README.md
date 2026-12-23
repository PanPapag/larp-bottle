# LARP bottle

A local web dashboard for a LARP smart bottle, over Bluetooth. It tracks what you drink, shows the
bottle live and runs the UV purifier. One Python server with a web page, a database and logs: no
account, no cloud, and the page only opens on your own computer.

## Setup

You need [uv](https://docs.astral.sh/uv/), Python 3.11 or newer and Bluetooth. Only tested on macOS,
with a 680 ml bottle.

```sh
git clone https://github.com/PanPapag/larp-bottle.git
cd larp-bottle
./larp start
```

Then open http://localhost:8737. The first time, it lists the LARP bottles nearby and asks which is
yours. It only ever connects to that one.

On macOS the terminal needs Bluetooth permission: System Settings > Privacy & Security > Bluetooth.

## Running it

```sh
./larp start      # run in the background
./larp stop
./larp restart
./larp status
./larp logs       # follow the log
```

It keeps running after you close the terminal. To have macOS start it every time you log in:

```sh
./larp autostart on     # also restarts it if it crashes
./larp autostart off    # stops it and removes the login item
```

If macOS asks for Bluetooth or Desktop access for Python, allow it. `./larp stop` still works, and
lasts until the next login. Run `./larp autostart on` again if you move the folder.

`uv run larp-bottle` runs it in the foreground, with these options:

| Option | Default | |
|---|---|---|
| `--port` | 8737 | `./larp` always uses 8737 |
| `--interval` | 120 | seconds between syncs |
| `--size` | reported by the bottle | 680 or 1000 ml, if the bottle reports the wrong size |
| `--data` | `data/` | folder for the database and log file |

## What it shows

- **Home**: daily goal, week strip, drinks through the day, streaks and a 30 day trend. Add drinks by
  hand, or leave a bottle reading out of the total if you poured the water away.
- **Bottle**: water level, cap, tilt, battery, activity, reminders, UV purification and filter life.
- **Logs**: what the server and the bottle have been doing, kept for 30 days.
- **Settings**: bottle name, goal, theme (system, light or dark), notifications, change bottle, CSV export.

The bottle keeps its own log, so drinks taken while it is out of range appear at the right time after
the next sync.

**Go live** keeps the connection open instead of syncing every two minutes. The cap and activity then
update within a second or two, and tilt every few seconds. The phone app may not be able to connect
meanwhile, and the bottle uses more battery.

### Notifications

On a Mac, the dashboard can tell you when:

- you are at least 10% of your goal (200 ml or more) behind an even pace. At most every 90 minutes,
  and not within 45 minutes of a drink.
- the level sensor has been blocked for an hour, so drinks aren't being counted. Reminders pause
  until it is clear.
- the battery is at 20% or less and not charging. Once per charge.

They come only during the bottle's reminder hours (7:00 to 22:00 if those are off) and only if the
bottle synced in the last 15 minutes. Click one to open the dashboard.
Turn them off in Settings.

`./larp start` builds a small app for this, in `data/`, with the bottle icon (from `mac/`). Allow **LARP bottle** when macOS asks. It needs Apple's command line tools
(`xcode-select --install`); without them, notifications are silent and come from Script Editor.

### Filter

Filter life follows the maker's ratings: 94 litres (Essential) or 151 litres (Advanced), or 2 months,
whichever comes first. Only drinks measured by the bottle count. There is no button for a new filter
yet, so record one with:

```sh
curl -X POST localhost:8737/api/filter -H 'Content-Type: application/json' -d '{"kind": "essential"}'
```

### UV safety

Keep the cap closed while a cycle runs: UV-C light can harm eyes and skin. A start is sent once and
never retried, so it can't fire later when the cap may be off. It is refused while the cap sensor says
open, and stopped if that changes mid-cycle, but treat that as a backstop only.

## Use it from an agent

`larp-mcp` is an [MCP](https://modelcontextprotocol.io) server, so an agent on the same computer can
answer "how much have I drunk today?" or "log a 300 ml coffee". To add it to Claude Code, from this
folder:

```sh
claude mcp add --scope user larp-bottle -- "$PWD/.venv/bin/larp-mcp"
```

Then open a new session. The dashboard must be running. If you move this folder, run
`claude mcp remove --scope user larp-bottle` and add it again.

It can read the status, drinks, daily totals and logs, log a drink, take a measurement, and start or
stop a UV cycle. To start one, the agent must first get your word that the cap is closed; the
dashboard then checks the cap sensor too. It has no tool for deleting drinks or changing settings. That limits these tools
only: an agent with access to your terminal could still call the dashboard's API itself.

What the agent reads is sent to whichever AI model it uses.

## Accuracy

Volumes are estimates from a distance sensor under the cap, and drinks are inferred from drops in
level. The curves were not calibrated with a filter fitted.

- Drops of 15 ml or less are held back until they add up.
- Nothing is measured while the cap is open, and a refill counts only once a second reading agrees.
- Echoes too weak for their distance are ignored. If something seems to be stuck on the sensor, the
  page keeps the last good level and asks you to dry it. If you really did refill, click
  **I refilled it**.
- The same button appears when a weak echo looks like a refill. With your word for it, two weak
  echoes that agree count as the refill. A weak echo never counts as a drink, so sips show up as
  one drink at the next clear reading.

## Your data

Everything is in `data/`, which git ignores: the SQLite database `larp.db` and the server log. Back
that folder up yourself, with the server stopped.

## Code

In `src/larp`:

- `protocol.py`: message encoding, and the allowlist of requests. The only command is starting or
  stopping a UV cycle. The app never changes a bottle setting or touches firmware.
- `bottle.py`: the Bluetooth connection.
- `monitor.py`: background syncs, live mode and UV cycles.
- `hydration.py`: distance to volume, and drink and refill detection.
- `diary.py`: daily totals, streaks, corrections and filter life.
- `store.py`: the database.
- `server.py`: the web API and page, on localhost only.
- `mcp.py`: the MCP server, which goes through that API.
- `static/`: the page, in plain HTML, CSS and JavaScript.

Run the tests with `uv run pytest`. They don't need a bottle.

## Credits

Protocol facts and volume curves come from the reverse-engineering notes of
[albi005/bottle](https://github.com/albi005/bottle), [rossvz/larq-tui](https://github.com/rossvz/larq-tui)
and [ijustbuildit/openbottle](https://github.com/ijustbuildit/openbottle). The code here is original.
Not affiliated with LARQ.
