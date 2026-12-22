# larq-webui

A local web dashboard for a LARQ smart bottle (the caps that advertise as `LARQ_…`): water level,
drinks per day, refills, battery, UV cleaning cycles and reminder settings, read over Bluetooth.
No account or cloud.

```sh
uv run larq-webui        # then open http://localhost:8737
uv run pytest
```

On macOS the terminal needs Bluetooth permission (System Settings > Privacy & Security > Bluetooth).

Options: `--interval 120` (seconds between syncs), `--size 680|1000` (if the bottle reports the
wrong size), `--port`, `--db`.

The first time, the page lists the LARQ bottles nearby and asks which is yours. It only ever connects
to that one. **Change bottle** goes back to the list.

## How it works

- `protocol.py`: message encoding, and the allowlist of requests. The only command is starting or
  stopping a UV cycle, and only when you click it. The app never changes a setting or touches
  firmware.
- `bottle.py`: the Bluetooth connection.
- `hydration.py`: distance to volume, and drink/refill detection.
- `store.py`: history in `data/larq.db` (git-ignored), kept after the bottle drops old entries.
- `server.py`: syncs in the background and serves the page on localhost only.

Each sync connects for a few seconds and disconnects, so the phone app can still use the bottle.
Routine syncs only read the bottle's own log. **Measure now** triggers the distance sensor, which
also adds an entry to that log.

**Go live** keeps the connection open instead: the cap (open or closed) and what the bottle is
doing update within a second or two, tilt every few seconds and a
drink shows up a few seconds after you close it. While live, the phone app may not be able to connect
and the bottle uses more battery.

A UV start is sent once and never retried, so it can't fire later when the cap may be off. Keep the
cap closed while it runs: UV-C light can harm eyes and skin.

Volumes are estimates. Drinks are inferred from drops in level, so pouring water out counts too.

## Credits

Protocol facts and volume curves come from the reverse-engineering notes of
[albi005/bottle](https://github.com/albi005/bottle), [rossvz/larq-tui](https://github.com/rossvz/larq-tui)
and [ijustbuildit/openbottle](https://github.com/ijustbuildit/openbottle). The code here is original.
Not affiliated with LARQ.
