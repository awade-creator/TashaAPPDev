from flask import Flask, render_template, request, jsonify, url_for
from datetime import datetime
import secrets

app = Flask(__name__)

# Phase 1: simple "Count Me In" participation hits
visits = []

# Phase 2: link-based digital dollar chains
chain_visits = []

ALLOWED_RACES = ("Black", "Non-Black", "Prefer not to say")


@app.route("/")
def index():
    """Landing page with Count Me In button (Phase 1)."""
    return render_template("index.html")


@app.route("/stats")
def stats():
    """Phase 1 stats page with map + table."""
    return render_template("stats.html")


@app.route("/dollar/<chain_id>/<int:step>")
def dollar_step(chain_id, step: int):
    """
    Phase 2 entry point.

    Example first link:
      /dollar/A001/1
    """
    if step < 1:
        step = 1
    return render_template("chain_step.html", chain_id=chain_id, step=step)


@app.route("/api/track", methods=["POST"])
def track():
    """
    Phase 1 tracker.

    Logs a single participation hit per IP.
    """
    data = request.get_json() or {}

    race = data.get("race")
    if race not in ALLOWED_RACES:
        return jsonify(
            {
                "status": "error",
                "message": "Race must be one of: Black, Non-Black, or Prefer not to say.",
            }
        ), 400

    lat = data.get("lat")
    lon = data.get("lon")
    city = data.get("city")
    region = data.get("region")
    country = data.get("country")

    ip = request.headers.get("X-Forwarded-For", request.remote_addr)

    # Only allow one visit per IP for this demo
    for v in visits:
        if v.get("ip") == ip:
            return jsonify(
                {
                    "status": "error",
                    "message": "This IP address has already recorded a visit.",
                }
            ), 400

    visit = {
        "ip": ip,
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "lat": lat,
        "lon": lon,
        "city": city,
        "region": region,
        "country": country,
        "race": race,
    }
    visits.append(visit)
    return jsonify({"status": "ok"})


@app.route("/api/hits")
def hits():
    """Expose Phase 1 data for the stats page."""
    return jsonify({"count": len(visits), "visits": visits})


@app.route("/api/chain/track", methods=["POST"])
def chain_track():
    """
    Phase 2 tracker.

    Logs each step of a digital dollar chain.
    The front end sends: chain_id, step, race, and optional geo info.
    """
    data = request.get_json() or {}

    chain_id = data.get("chain_id")
    step = data.get("step")
    race = data.get("race")

    if not chain_id:
        return jsonify({"status": "error", "message": "Missing chain_id."}), 400

    try:
        step = int(step)
        if step < 1:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "Invalid step value."}), 400

    if race not in ALLOWED_RACES:
        return jsonify(
            {
                "status": "error",
                "message": "Race must be one of: Black, Non-Black, or Prefer not to say.",
            }
        ), 400

    lat = data.get("lat")
    lon = data.get("lon")
    city = data.get("city")
    region = data.get("region")
    country = data.get("country")

    ip = request.headers.get("X-Forwarded-For", request.remote_addr)

    # Prevent the same IP from recording the same chain+step more than once
    for v in chain_visits:
        if v.get("ip") == ip and v.get("chain_id") == chain_id and v.get("step") == step:
            return jsonify(
                {
                    "status": "error",
                    "message": "This step has already been recorded from this IP.",
                }
            ), 400

    visit = {
        "ip": ip,
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "lat": lat,
        "lon": lon,
        "city": city,
        "region": region,
        "country": country,
        "race": race,
        "chain_id": chain_id,
        "step": step,
    }
    chain_visits.append(visit)

    next_step = step + 1
    next_url = url_for("dollar_step", chain_id=chain_id,
                       step=next_step, _external=True)

    return jsonify({"status": "ok", "next_step": next_step, "next_url": next_url})


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/project")
def project():
    return render_template("project.html")


@app.route("/thanks")
def thanks():
    return render_template("thanks.html")


@app.route("/api/chain/start", methods=["POST"])
def chain_start():
    # short readable chain id
    chain_id = secrets.token_hex(2).upper()  # e.g., "A1B2"
    first_url = url_for("dollar_step", chain_id=chain_id,
                        step=1, _external=True)
    return jsonify({"status": "ok", "chain_id": chain_id, "url": first_url})


# --- Chain Explorer (Phase 2 "better stats") -------------------------------

@app.route("/chains")
def chains():
    """Chain Explorer page (Phase 2) - shows chain paths/timelines."""
    return render_template("chains.html")


@app.route("/api/chain/summary")
def chain_summary():
    """
    Returns summary across all chains:
      - total chains
      - total steps
      - longest chain length
      - per-chain: length, first/last timestamps
    """
    by_chain = {}
    for v in chain_visits:
        cid = v.get("chain_id")
        if not cid:
            continue
        by_chain.setdefault(cid, []).append(v)

    chains = []
    longest = 0
    for cid, rows in by_chain.items():
        rows_sorted = sorted(rows, key=lambda r: (
            int(r.get("step", 0)), r.get("timestamp", "")))
        length = max([int(r.get("step", 0)) for r in rows_sorted] or [0])
        longest = max(longest, length)
        chains.append({
            "chain_id": cid,
            "length": length,
            "first_ts": rows_sorted[0].get("timestamp"),
            "last_ts": rows_sorted[-1].get("timestamp"),
            "count_rows": len(rows_sorted),
        })

    # Sort chains by length desc, then recency desc
    chains.sort(key=lambda c: (c["length"], c["last_ts"] or ""), reverse=True)

    return jsonify({
        "status": "ok",
        "total_chains": len(chains),
        "total_steps_logged": len(chain_visits),
        "longest_chain": longest,
        "chains": chains,
    })


@app.route("/api/chain/<chain_id>")
def chain_detail(chain_id):
    """Returns ordered steps for one chain id."""
    rows = [v for v in chain_visits if v.get("chain_id") == chain_id]
    rows.sort(key=lambda r: (int(r.get("step", 0)), r.get("timestamp", "")))

    # Normalize data for frontend safety
    out = []
    for r in rows:
        out.append({
            "chain_id": r.get("chain_id"),
            "step": int(r.get("step", 0) or 0),
            "timestamp": r.get("timestamp"),
            "race": r.get("race"),
            "lat": r.get("lat"),
            "lon": r.get("lon"),
            "city": r.get("city"),
            "region": r.get("region"),
            "country": r.get("country"),
        })

    return jsonify({"status": "ok", "chain_id": chain_id, "steps": out})


@app.route("/leaderboard")
def leaderboard():
    return render_template("leaderboard.html")


# DEV ONLY: reset all visits so you can retest from the same IP


@app.route("/api/reset", methods=["POST"])
def reset():
    visits.clear()
    chain_visits.clear()
    return jsonify({"status": "ok", "message": "All visits cleared"})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
