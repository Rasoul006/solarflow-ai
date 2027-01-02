# Running SolarFlow online

`src/serve.py` runs the factory controller, the dashboard, and the Telegram bot
as one service. The `Dockerfile` starts it. The same command works on a laptop.

## Settings

| Variable | What it is |
|---|---|
| `ANTHROPIC_API_KEY` | Anthropic API key (needs credit) |
| `TELEGRAM_BOT_TOKEN` | Bot token from @BotFather |
| `MANAGER_USER_ID` | Numeric Telegram ID; only this person can use the bot. The bot tells anyone it refuses their own ID |
| `DASHBOARD_PASSWORD` | At least 10 characters. Anyone can look at the dashboard; every change asks for this password (any user name) |
| `DATA_DIR` | Folder on the persistent disk, for example `/data` |

Set by the start script unless you choose otherwise: `MANAGER_KEY` (random),
`TZ` (Asia/Amman),
`REAL_CLOCK=1`, `SOLARFLOW_DB` and `FACTORY_STATE_FILE` (both in `DATA_DIR`), and
on Railway `DASHBOARD_URL` from the public domain.

## What is different online

- The factory clock moves one hour with every real hour. Jumping ahead on the
  dashboard still works, and the clock goes on from there. **Reset** returns to
  the real hour.
- The queue, approvals, machine stops, and history survive a restart. Hours that
  passed while the service was off are caught up.
- On the very first start the 8 sample orders are added.

## Railway

1. New project, deploy from this GitHub repository (it uses the `Dockerfile`).
2. Add a volume mounted at `/data`, and set `DATA_DIR=/data`.
3. Set the variables above. Generate a public domain under Networking.
4. Keep one replica: the factory state lives in one process.

Only one copy of the bot can run per token. Stop the online service before
running the bot on a laptop with the same token.

## Before an update, and going back

Do this in the Railway service's **Console** before deploying new code. It
copies the orders, plans, and chat (`online.db`) and the factory's clock,
queue, weather, and machine stops (`factory_state.json`):

```
python - <<'PY'
import shutil, sqlite3, time
tag = time.strftime("%Y%m%d-%H%M")
src, dst = sqlite3.connect("/data/online.db"), sqlite3.connect(f"/data/backup-{tag}.db")
src.backup(dst); dst.close(); src.close()
shutil.copy2("/data/factory_state.json", f"/data/backup-{tag}.json")
print("saved", tag)
PY
```

**Going back to the old code:** revert the merge on GitHub and deploy `main`
again. The stored data has the same format before and after, so the code can go
back without touching the data.

**Going back to the old data too:** put the two backup files of the same tag
over `/data/online.db` and `/data/factory_state.json`, then restart the service
straight away, because the running controller writes its state again every time
something changes:

```
python - <<'PY'
import shutil, sqlite3
tag = "20270102-1200"  # the tag printed by the backup
src, dst = sqlite3.connect(f"/data/backup-{tag}.db"), sqlite3.connect("/data/online.db")
src.backup(dst); dst.close(); src.close()
shutil.copy2(f"/data/backup-{tag}.json", "/data/factory_state.json")
print("restored", tag)
PY
```
