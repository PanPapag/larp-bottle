# LARP bottle

A local dashboard for a LARQ smart bottle (the caps that advertise as `LARQ_…`), over Bluetooth.
One Python server with a web page, a database and logs. No account or cloud.

```sh
./larp start      # run in the background, then open http://localhost:8737
./larp status     # also: stop, restart, logs
uv run pytest
```

`uv run larp-bottle` runs it in the foreground. Options: `--interval 120` (seconds between syncs),
`--size 680|1000` (if the bottle reports the wrong size), `--port`, `--data` (folder for the database
and log file). On macOS the terminal needs Bluetooth permission (System Settings > Privacy &
Security > Bluetooth).

- **Home**: daily goal, week strip, drinks through the day, streaks, 30 day trend. Add drinks by hand,
  or leave a bottle reading out of the total if you poured the water away.
- **Bottle**: level, cap, tilt, battery, activity, UV purification, and filter life.
- **Logs**: what the server and the bottle have been doing, kept for 30 days.
- **Settings**: bottle name, goal, change bottle, CSV export.

The first time, the page lists the LARQ bottles nearby and asks which is yours. It only ever connects
to that one.

## How it works

- `protocol.py`: message encoding, and the allowlist of requests. The only command is starting or
  stopping a UV cycle, and only when you click it. The app never changes a setting or touches
  firmware.
- `bottle.py`: the Bluetooth connection.
- `monitor.py`: background syncs, live mode and UV cycles.
- `hydration.py`: distance to volume, and drink/refill detection.
- `diary.py`: daily totals, streaks and corrections.
- `store.py`: the SQLite database, `data/larq.db` (git-ignored).
- `server.py`: the web API and page, on localhost only.

Each sync connects for a few seconds and disconnects, so the phone app can still use the bottle.
**Go live** keeps the connection open instead: the cap and what the bottle is doing update within a
second or two, tilt every few seconds, and a drink shows up a few seconds after you close the cap.
While live, the phone app may not be able to connect and the bottle uses more battery.

A UV start is sent once and never retried, so it can't fire later when the cap may be off. It is
refused while the cap sensor says open, and stopped if that changes mid-cycle. That is a backstop
only: keep the cap closed while it runs, because UV-C light can harm eyes and skin.

Volumes are estimates. Drinks are inferred from drops in level.

## Credits

Protocol facts and volume curves come from the reverse-engineering notes of
[albi005/bottle](https://github.com/albi005/bottle), [rossvz/larq-tui](https://github.com/rossvz/larq-tui)
and [ijustbuildit/openbottle](https://github.com/ijustbuildit/openbottle). The code here is original.
Not affiliated with LARQ.
