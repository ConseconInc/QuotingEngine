"""
app.py -- Consecon Tube Laser Quoting Engine

Routes:
  GET  /                upload a STEP file, pick set quantities -> quote
  POST /quote            runs the engine, shows results, offers downloads
  GET  /download/<id>/<kind>   xlsx or csv download for a prior quote (session-scoped)
  GET  /admin/prices      view current price table + staleness warnings
  POST /admin/prices/save     add/update one profile's price
  POST /admin/prices/delete   remove a profile

Run locally:
    pip install -r requirements.txt
    export FLASK_SECRET_KEY=devkey
    python3 app.py

Deploy: see README.md (Render, Docker).
"""
from __future__ import annotations

import io
import os
import uuid
import tempfile
import datetime

from flask import (
    Flask, request, render_template, redirect, url_for, send_file, flash, abort
)
from werkzeug.utils import secure_filename

from tube_laser_program import analyze_step, group_parts, nest_all, PriceBook, price_nesting
import pricing

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-key-change-me")

UPLOAD_DIR = tempfile.mkdtemp(prefix="quoting_uploads_")
RESULT_DIR = tempfile.mkdtemp(prefix="quoting_results_")

ALLOWED_EXT = {".step", ".stp"}


# ---------------------------------------------------------------------
# Home / upload
# ---------------------------------------------------------------------
@app.route("/", methods=["GET"])
def index():
    data = pricing.load_prices()
    stale = pricing.stale_profiles(data)
    return render_template("index.html", stale=stale)


# ---------------------------------------------------------------------
# Run a quote
# ---------------------------------------------------------------------
@app.route("/quote", methods=["POST"])
def quote():
    f = request.files.get("step_file")
    if not f or f.filename == "":
        flash("Choose a STEP file first.")
        return redirect(url_for("index"))
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in ALLOWED_EXT:
        flash("File must be a .step or .stp file.")
        return redirect(url_for("index"))

    sets_raw = request.form.get("sets", "5,10")
    try:
        set_qtys = sorted({int(s.strip()) for s in sets_raw.split(",") if s.strip()})
        if not set_qtys:
            raise ValueError
    except ValueError:
        flash("Set quantities must be a comma-separated list of whole numbers, e.g. 5,10")
        return redirect(url_for("index"))

    job_name = request.form.get("job_name", "").strip() or os.path.splitext(f.filename)[0]

    job_id = uuid.uuid4().hex[:10]
    saved_path = os.path.join(UPLOAD_DIR, f"{job_id}_{secure_filename(f.filename)}")
    f.save(saved_path)

    try:
        parts = analyze_step(saved_path)
    except Exception as e:
        flash(f"Could not read that STEP file: {e}")
        return redirect(url_for("index"))

    groups = group_parts(parts)
    price_data = pricing.load_prices()
    material_map = pricing.material_cost_map(price_data)
    stock_len = price_data["profiles"][0]["stock_len_in"] if price_data["profiles"] else 240.0
    eff_chuck = price_data["chuck_loss_in"] + price_data["trim_cut_in"]

    quotes = {}
    for sets in set_qtys:
        nest = nest_all(groups, sets, stock_len, eff_chuck, price_data["gap_in"])
        missing = [prof for prof in nest.keys() if prof not in material_map]
        nest_priced = {k: v for k, v in nest.items() if k in material_map}
        pb = PriceBook(
            material_cost_per_bar=material_map,
            markup_pct=price_data["markup_pct"],
            cut_cost_each=price_data["cut_cost_each"],
            trim_cut_in=price_data["trim_cut_in"],
        )
        priced = price_nesting(groups, nest_priced, pb)
        quotes[sets] = {"priced": priced, "missing": missing, "nest": nest}

    # build downloadable files now, stash under job_id for later download
    xlsx_path = os.path.join(RESULT_DIR, f"{job_id}.xlsx")
    _build_workbook(job_name, groups, quotes, xlsx_path)
    csv_paths = {}
    for sets in set_qtys:
        p = os.path.join(RESULT_DIR, f"{job_id}_{sets}sets.csv")
        _build_qbo_csv(job_name, groups, quotes[sets], sets, p)
        csv_paths[sets] = p

    return render_template(
        "quote.html",
        job_id=job_id, job_name=job_name, groups=groups, quotes=quotes,
        set_qtys=set_qtys, stale=pricing.stale_profiles(price_data),
    )


@app.route("/download/<job_id>/xlsx")
def download_xlsx(job_id):
    path = os.path.join(RESULT_DIR, f"{job_id}.xlsx")
    if not os.path.exists(path):
        abort(404)
    return send_file(path, as_attachment=True, download_name=f"quote_{job_id}.xlsx")


@app.route("/download/<job_id>/csv/<int:sets>")
def download_csv(job_id, sets):
    path = os.path.join(RESULT_DIR, f"{job_id}_{sets}sets.csv")
    if not os.path.exists(path):
        abort(404)
    return send_file(path, as_attachment=True, download_name=f"quote_{job_id}_{sets}sets_qbo.csv")


# ---------------------------------------------------------------------
# Admin: price table
# ---------------------------------------------------------------------
@app.route("/admin/prices", methods=["GET"])
def admin_prices():
    data = pricing.load_prices()
    stale = set(pricing.stale_profiles(data))
    return render_template("admin.html", data=data, stale=stale, stale_days=pricing.STALE_AFTER_DAYS)


@app.route("/admin/prices/save", methods=["POST"])
def admin_prices_save():
    data = pricing.load_prices()
    try:
        profile = {
            "label": request.form["label"].strip(),
            "width_in": float(request.form["width_in"]),
            "height_in": float(request.form["height_in"]),
            "wall_in": float(request.form["wall_in"]),
            "material": request.form.get("material", "steel").strip(),
            "price_per_bar": float(request.form["price_per_bar"]),
            "stock_len_in": float(request.form.get("stock_len_in", 240.0)),
        }
    except (KeyError, ValueError):
        flash("Couldn't save that row -- check the numbers.")
        return redirect(url_for("admin_prices"))

    data = pricing.upsert_profile(data, profile, updated_by=request.form.get("updated_by", ""))

    for key in ("markup_pct", "cut_cost_each", "chuck_loss_in", "trim_cut_in", "gap_in"):
        if request.form.get(key):
            try:
                data[key] = float(request.form[key])
            except ValueError:
                pass

    pricing.save_prices(data)
    flash(f"Saved price for {profile['label']}.")
    return redirect(url_for("admin_prices"))


@app.route("/admin/prices/delete", methods=["POST"])
def admin_prices_delete():
    data = pricing.load_prices()
    data = pricing.delete_profile(
        data,
        float(request.form["width_in"]),
        float(request.form["height_in"]),
        float(request.form["wall_in"]),
    )
    pricing.save_prices(data)
    flash("Removed.")
    return redirect(url_for("admin_prices"))


# ---------------------------------------------------------------------
# Output builders (same logic as the standalone scripts used to build
# AQ76695's deliverables)
# ---------------------------------------------------------------------
FONT_NAME = "Arial"


def _build_workbook(job_name, groups, quotes, out_path):
    wb = Workbook()
    wb.remove(wb.active)
    header_fill = PatternFill("solid", fgColor="1F3864")
    header_font = Font(name=FONT_NAME, bold=True, color="FFFFFF", size=10)
    title_font = Font(name=FONT_NAME, bold=True, size=14)
    sub_font = Font(name=FONT_NAME, italic=True, size=10, color="555555")
    bold = Font(name=FONT_NAME, bold=True, size=10)
    normal = Font(name=FONT_NAME, size=10)
    warn_fill = PatternFill("solid", fgColor="FFF2CC")
    warn_font = Font(name=FONT_NAME, size=10, color="9C6500")
    thin = Side(style="thin", color="CCCCCC")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center")
    left = Alignment(horizontal="left", vertical="center")
    money = '$#,##0.00'

    tag_desc = {}
    for g in groups:
        kind = "SOLID BAR" if g.is_solid_bar else "sq/rect tube"
        tag_desc[g.tag] = f'{g.width_in:g}"x{g.height_in:g}" {kind}, {g.length_in:.3f}" long'

    for sets, qd in quotes.items():
        priced = qd["priced"]
        ws = wb.create_sheet(f"Quote - {sets} Sets")
        ws["A1"] = f"{job_name} -- Quote for {sets} Set(s)"
        ws["A1"].font = title_font
        ws["A2"] = f"Generated {datetime.date.today().isoformat()} by the Consecon Quoting Engine"
        ws["A2"].font = sub_font

        headers = ["Tag", "Description", "Qty", "Unit Price", "Material $", "Cutting $", "Line Total"]
        hr = 4
        for c, h in enumerate(headers, start=1):
            ws.cell(row=hr, column=c, value=h)
        for c in range(1, len(headers) + 1):
            cell = ws.cell(row=hr, column=c)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = center
            cell.border = border

        r = hr + 1
        for g in groups:
            if g.tag not in priced or priced[g.tag]["qty"] == 0:
                continue
            d = priced[g.tag]
            vals = [g.tag, tag_desc[g.tag], d["qty"], round(d["unit_$"], 2),
                    round(d["material_$"], 2), round(d["cut_$"], 2), round(d["total_$"], 2)]
            for c, v in enumerate(vals, start=1):
                cell = ws.cell(row=r, column=c, value=v)
                cell.font = normal
                cell.border = border
                if c in (4, 5, 6, 7):
                    cell.number_format = money
                    cell.alignment = center
                elif c == 3:
                    cell.alignment = center
                else:
                    cell.alignment = left
            r += 1

        for prof in qd["missing"]:
            for g in groups:
                if g.profile_key == prof:
                    qty = g.qty_per_set * sets
                    vals = [g.tag, tag_desc[g.tag] + "  -- NO PRICE ON FILE, PRICE MANUALLY",
                            qty, 0, 0, 0, 0]
                    for c, v in enumerate(vals, start=1):
                        cell = ws.cell(row=r, column=c, value=v)
                        cell.font = warn_font
                        cell.fill = warn_fill
                        cell.border = border
                        cell.alignment = center if c != 2 else left
                        if c in (4, 5, 6, 7):
                            cell.number_format = money
                    r += 1

        r += 1
        tot = priced.get("_TOTALS", {"material_$": 0, "cut_$": 0, "total_$": 0, "bars": 0})
        ws.cell(row=r, column=1, value="TOTAL").font = bold
        ws.cell(row=r, column=5, value=round(tot["material_$"], 2)).font = bold
        ws.cell(row=r, column=5).number_format = money
        ws.cell(row=r, column=6, value=round(tot["cut_$"], 2)).font = bold
        ws.cell(row=r, column=6).number_format = money
        ws.cell(row=r, column=7, value=round(tot["total_$"], 2)).font = bold
        ws.cell(row=r, column=7).number_format = money

        widths = [7, 32, 7, 13, 20, 18, 14]
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "A5"

    wb.save(out_path)


def _build_qbo_csv(job_name, groups, qd, sets, out_path):
    import csv
    QBO_HEADERS = ["Invoice No.", "Customer", "Invoice Date", "Due Date", "Terms",
                   "Item(Product/Service)", "Item Description", "Item Quantity",
                   "Item Rate", "Item Amount", "Item Tax Code"]
    today = datetime.date.today()
    due = today + datetime.timedelta(days=30)
    inv_no = f"{job_name.replace(' ', '')[:20]}-{sets}SET"
    priced = qd["priced"]

    tag_desc = {}
    for g in groups:
        kind = "SOLID BAR" if g.is_solid_bar else "sq/rect tube"
        tag_desc[g.tag] = f'{g.tag} - {g.width_in:g}"x{g.height_in:g}" {kind}, {g.length_in:.3f}" long ({job_name})'

    with open(out_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(QBO_HEADERS)
        for g in groups:
            if g.tag not in priced or priced[g.tag]["qty"] == 0:
                continue
            d = priced[g.tag]
            w.writerow([inv_no, "", today.isoformat(), due.isoformat(), "Net 30",
                        g.tag, tag_desc[g.tag], d["qty"], round(d["unit_$"], 2),
                        round(d["total_$"], 2), ""])
        for prof in qd["missing"]:
            for g in groups:
                if g.profile_key == prof:
                    qty = g.qty_per_set * sets
                    w.writerow([inv_no, "", today.isoformat(), due.isoformat(), "Net 30",
                                g.tag, tag_desc[g.tag] + " *** NO PRICE ON FILE - PRICE MANUALLY ***",
                                qty, 0, 0, ""])


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=True)
