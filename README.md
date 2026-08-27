# Consecon Quoting Engine

Tube-laser quoting tool: upload a STEP file for a welded tube frame, get a
part breakdown, a nested cut plan against 20' stock, and priced quotes
(ready to hand-key or CSV-import into QuickBooks Online) -- for as many
order quantities ("5 sets", "10 sets", etc.) as you want, in one run.

This is meant to sit next to [Scheduler](https://github.com/ConseconInc/Scheduler)
as the next piece of the shop's tool stack (quoting engine -> scheduler ->
QuickBooks -> CRM, eventually all reading the same data).

## What's in here

| File | Purpose |
|---|---|
| `tube_laser_program.py` | The core engine: reads STEP geometry, groups parts, nests onto 20' bars. No web/Flask code -- usable standalone from the command line too. |
| `pricing.py` | Material price table, backed by JSONBin (same pattern as the Scheduler) so prices update from a web form instead of editing code. Falls back to a local `prices.json` if JSONBin isn't configured yet. |
| `app.py` | The Flask web app: upload page, quote results page, admin price-editor page. |
| `templates/` | HTML pages. |
| `requirements.txt`, `Dockerfile` | Deployment. |

## Why a STEP file needs a real backend (not a static site like the Scheduler)

The Scheduler is a static site because it doesn't need to *understand*
geometry -- it just moves job cards around and talks to JSONBin. This app
has to actually parse 3D solid geometry out of a STEP file, which needs a
real CAD kernel (`cadquery-ocp` / OCP, the same engine behind FreeCAD).
That's ~150MB of native code -- too heavy for a browser or a lightweight
serverless function, so this needs an always-on Python host (Render,
Railway, Fly.io, or your own server), not Netlify.

## Local setup

```bash
git clone https://github.com/ConseconInc/QuotingEngine.git
cd QuotingEngine
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # fill in JSONBIN_API_KEY / JSONBIN_BIN_ID once you have a bin
export $(cat .env | xargs)  # or use python-dotenv / your own env loading
python3 app.py
```

Visit http://localhost:5000

If you skip the JSONBin setup, prices are stored in a local `prices.json`
seeded with the two profiles from the AQ76695 job ($91/$95 per 20' bar) --
fine for trying it out, but set up JSONBin (below) before relying on it,
since a local file won't survive a redeploy on most hosts.

## Setting up the shared price table (JSONBin)

1. Go to https://jsonbin.io, sign in (or reuse whatever account the
   Scheduler's bin lives under), and create a new bin.
2. Paste this starter JSON into it and save:
   ```json
   {
     "profiles": [
       {"label": "1\" x 1\" x 0.0625\" wall SQ tube (steel)", "width_in": 1.0, "height_in": 1.0, "wall_in": 0.0625, "material": "steel", "price_per_bar": 91.00, "stock_len_in": 240.0, "updated_at": "2026-08-27T00:00:00Z", "updated_by": "seed"},
       {"label": "1\" x 1.5\" x 0.0625\" wall RECT tube (steel)", "width_in": 1.0, "height_in": 1.5, "wall_in": 0.0625, "material": "steel", "price_per_bar": 95.00, "stock_len_in": 240.0, "updated_at": "2026-08-27T00:00:00Z", "updated_by": "seed"}
     ],
     "markup_pct": 0.15,
     "cut_cost_each": 1.00,
     "chuck_loss_in": 3.5,
     "trim_cut_in": 0.125,
     "gap_in": 0.125
   }
   ```
3. Copy the Bin ID (shown after saving) and your X-Master-Key (Account ->
   API Keys) into `JSONBIN_BIN_ID` / `JSONBIN_API_KEY`.
4. From then on, use the app's **Prices** page to add/update material
   costs whenever your supplier requotes -- no code or redeploy needed.
   Any price untouched for 14+ days shows a warning banner on both the
   Prices page and the quote screen, so a stale number doesn't quietly go
   out in a quote.

## Pushing this to GitHub

```bash
cd QuotingEngine
git init
git add .
git commit -m "Initial quoting engine"
git branch -M main
git remote add origin https://github.com/ConseconInc/QuotingEngine.git
git push -u origin main
```
(Create the empty `QuotingEngine` repo under the ConseconInc org on
GitHub first, same as `Scheduler`, then run the above.)

## Deploying (Render, recommended)

1. On https://render.com, **New -> Web Service**, connect the
   `ConseconInc/QuotingEngine` repo.
2. Choose **Docker** as the environment (Render will find the `Dockerfile`
   automatically) rather than the Python buildpack -- the Docker path
   installs more reliably given the size of the CAD dependency.
3. Add environment variables in the Render dashboard: `FLASK_SECRET_KEY`,
   `JSONBIN_API_KEY`, `JSONBIN_BIN_ID`.
4. Because of the OCP/vtk dependency, the free instance type may be slow to
   build or tight on memory -- if the first deploy struggles, bump to the
   cheapest paid instance type for the build; you can drop back down after
   confirming it runs.
5. Once deployed you'll have a URL like `quoting-engine.onrender.com` --
   bookmark it the same way you access the Scheduler.

## Roadmap notes (not built yet)

- **QuickBooks direct integration**: right now this exports a CSV in QBO's
  Invoice-import format. QBO doesn't support importing *Estimates* at all
  (confirmed as of this writing), so for now estimates still get hand-keyed
  from the quote screen; invoices can use the CSV import. A real QBO API
  integration (via Intuit's OAuth + Estimate/Invoice endpoints) would
  remove this step entirely and is the natural next upgrade.
- **CRM / Scheduler tie-in**: once a quote is accepted, the natural next
  step is pushing the part list straight into the Scheduler's job queue
  instead of re-entering it -- doable since both this app and the Scheduler
  can read/write the same kind of JSONBin-backed data.
- **Aluminum + other materials**: the price table already supports a
  `material` field per profile, so adding aluminum tube is just adding more
  rows on the Prices page -- no code change needed.
