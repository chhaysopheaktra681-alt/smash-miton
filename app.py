import json
import os
import random
import tempfile
import threading

from flask import Flask, abort, flash, redirect, render_template, request, url_for

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = tempfile.gettempdir() if os.environ.get("VERCEL") else BASE_DIR
DATA_FILE = os.path.join(DATA_DIR, "tournament.json")
KO_FILE = os.path.join(DATA_DIR, "knockout.json")
_lock = threading.Lock()

MIN_TEAMS, MAX_TEAMS = 2, 12
MAX_SETS = 2

KO_MIN, KO_MAX = 4, 32
KO_MAX_SETS, KO_SETS_TO_WIN = 3, 2

SET_TARGET = 21
SET_CAP = 30
INTERVAL_AT = 11


def _read(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default
    for key, value in default.items():
        data.setdefault(key, value)
    return data


def _write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_data():
    return _read(DATA_FILE, {"teams": [], "matches": []})


def save_data(data):
    _write(DATA_FILE, data)


def load_ko():
    return _read(KO_FILE, {"teams": [], "matches": [], "size": 0, "rounds": 0,
                           "seeds": {}, "seed_count": 0})


def save_ko(data):
    _write(KO_FILE, data)


def set_finished(a, b):
    hi, lo = max(a, b), min(a, b)
    return (hi >= SET_TARGET and hi - lo >= 2) or hi >= SET_CAP


def play_state(m, max_sets, sets_to_win=None):
    """Work out a whole match from its rally log.

    sets_to_win=None  -> every set is played (round robin, 2 sets)
    sets_to_win=2     -> match ends when a side wins 2 sets (knockout, best of 3)
    """
    log = m.get("log", [])
    last = None
    finished = False

    def decided(sets):
        wa = sum(1 for s in sets if s["done"] and s["a"] > s["b"])
        wb = sum(1 for s in sets if s["done"] and s["b"] > s["a"])
        if sets_to_win:
            return max(wa, wb) >= sets_to_win
        return len(sets) >= max_sets

    sets = [{"a": 0, "b": 0, "done": False}]
    for side in log:
        cur = sets[-1]
        if cur["done"]:
            break
        cur[side] += 1
        last = side
        if set_finished(cur["a"], cur["b"]):
            cur["done"] = True
            if decided(sets):
                finished = True
            else:
                sets.append({"a": 0, "b": 0, "done": False})

    wins_a = sum(1 for s in sets if s["done"] and s["a"] > s["b"])
    wins_b = sum(1 for s in sets if s["done"] and s["b"] > s["a"])
    done_sets = [s for s in sets if s["done"]]
    cur = None if finished else sets[len(done_sets)]
    show = cur if cur else sets[-1]

    server = court = None
    set_point = {"a": False, "b": False}
    interval = change_ends = third_change = False
    if cur is not None:
        server = last or m.get("first_server", "a")
        score = cur[server]
        court = "right" if score % 2 == 0 else "left"
        set_point = {
            "a": set_finished(cur["a"] + 1, cur["b"]),
            "b": set_finished(cur["a"], cur["b"] + 1),
        }
        interval = max(cur["a"], cur["b"]) == INTERVAL_AT
        change_ends = bool(done_sets) and cur["a"] == 0 and cur["b"] == 0
        third_change = len(done_sets) == 2 and interval

    return {
        "sets": sets, "cur": cur, "show": show, "idx": len(done_sets),
        "finished": finished, "started": bool(log),
        "wins_a": wins_a, "wins_b": wins_b,
        "rally_a": sum(s["a"] for s in done_sets), "rally_b": sum(s["b"] for s in done_sets),
        "server": server, "court": court, "set_point": set_point,
        "interval": interval, "change_ends": change_ends, "third_change": third_change,
    }


def match_state(m):
    return play_state(m, MAX_SETS)


def match_points(wins_a, wins_b):
    if wins_a == 2:
        return 3, 0
    if wins_b == 2:
        return 0, 3
    return 1, 1


def read_teams(min_teams, max_teams):
    """Read the setup form. Returns a list of teams, or None after flashing an error."""
    names = request.form.getlist("name")
    m1s = request.form.getlist("member1")
    m2s = request.form.getlist("member2")

    teams = []
    for i, name in enumerate(names):
        name = name.strip()
        if not name:
            continue
        teams.append({
            "name": name[:40],
            "member1": (m1s[i] if i < len(m1s) else "").strip()[:40],
            "member2": (m2s[i] if i < len(m2s) else "").strip()[:40],
        })

    if not min_teams <= len(teams) <= max_teams:
        flash(f"Enter between {min_teams} and {max_teams} team names.", "error")
        return None
    lowered = [t["name"].lower() for t in teams]
    if len(set(lowered)) != len(lowered):
        flash("Team names must be different from each other.", "error")
        return None
    for i, t in enumerate(teams, start=1):
        t["id"] = i
    return teams


@app.template_filter("members")
def members_filter(m1, m2):
    return " & ".join(x for x in (m1, m2) if x)


def make_schedule(team_ids):
    """Random round-robin (circle method). Handles odd team counts with a bye."""
    teams = list(team_ids)
    random.shuffle(teams)
    if len(teams) % 2:
        teams.append(None)
    n = len(teams)
    rounds = []
    for _ in range(n - 1):
        pairs = []
        for i in range(n // 2):
            a, b = teams[i], teams[n - 1 - i]
            if a is None or b is None:
                continue
            if random.random() < 0.5:
                a, b = b, a
            pairs.append((a, b))
        random.shuffle(pairs)
        rounds.append(pairs)
        teams = [teams[0]] + [teams[-1]] + teams[1:-1]
    random.shuffle(rounds)
    return rounds


def build_matches(team_ids):
    matches, mid = [], 1
    for r, pairs in enumerate(make_schedule(team_ids), start=1):
        for c, (a, b) in enumerate(pairs, start=1):
            matches.append({"id": mid, "round": r, "court": c,
                            "team_a": a, "team_b": b,
                            "first_server": "a", "log": []})
            mid += 1
    return matches


def compute_standings(data):
    table = {}
    for t in data["teams"]:
        table[t["id"]] = {
            "id": t["id"], "name": t["name"],
            "members": " & ".join(x for x in (t["member1"], t["member2"]) if x),
            "played": 0, "won": 0, "drawn": 0, "lost": 0,
            "sets_for": 0, "sets_against": 0,
            "rally_for": 0, "rally_against": 0, "points": 0,
        }
    for m in data["matches"]:
        st = match_state(m)
        if not st["finished"]:
            continue
        pa, pb = match_points(st["wins_a"], st["wins_b"])
        sides = ((m["team_a"], st["wins_a"], st["wins_b"], st["rally_a"], st["rally_b"], pa),
                 (m["team_b"], st["wins_b"], st["wins_a"], st["rally_b"], st["rally_a"], pb))
        for tid, sf, sa, rf, ra, pts in sides:
            row = table[tid]
            row["played"] += 1
            row["sets_for"] += sf
            row["sets_against"] += sa
            row["rally_for"] += rf
            row["rally_against"] += ra
            row["points"] += pts
            row["won" if sf == 2 else "drawn" if sf == 1 else "lost"] += 1

    rows = list(table.values())
    for r in rows:
        r["diff"] = r["sets_for"] - r["sets_against"]
        r["rally_diff"] = r["rally_for"] - r["rally_against"]
    rows.sort(key=lambda r: (-r["points"], -r["diff"], -r["rally_diff"], r["name"].lower()))
    prev_key, rank = None, 0
    for i, r in enumerate(rows, start=1):
        key = (r["points"], r["diff"], r["rally_diff"])
        if key != prev_key:
            rank = i
        r["rank"] = rank
        prev_key = key
    return rows


def find_match(data, match_id):
    for m in data["matches"]:
        if m["id"] == match_id:
            return m
    abort(404)


@app.route("/")
def index():
    if load_data()["teams"]:
        return redirect(url_for("schedule"))
    return render_template(
        "setup.html", action=url_for("generate"), heading="Set up the round robin",
        intro="Enter each team and its two players. Every team plays every other team once, and the draw is random.",
        button="Draw the matches", min_teams=MIN_TEAMS, max_teams=MAX_TEAMS,
        default_rows=6, prefill=[], show_seeds=False,
        hint="Scoring: a 2\u20130 win is 3 points, a 1\u20131 split is 1 point each.")


@app.route("/generate", methods=["POST"])
def generate():
    teams = read_teams(MIN_TEAMS, MAX_TEAMS)
    if teams is None:
        return redirect(url_for("index"))
    with _lock:
        save_data({"teams": teams, "matches": build_matches([t["id"] for t in teams])})
    return redirect(url_for("schedule"))


@app.route("/schedule")
def schedule():
    data = load_data()
    if not data["teams"]:
        return redirect(url_for("index"))
    by_id = {t["id"]: t for t in data["teams"]}
    rounds, finished, live = {}, 0, 0
    for m in sorted(data["matches"], key=lambda m: (m["round"], m["court"])):
        a, b = by_id[m["team_a"]], by_id[m["team_b"]]
        st = match_state(m)
        finished += st["finished"]
        live += st["started"] and not st["finished"]
        rounds.setdefault(m["round"], []).append(dict(
            m, st=st,
            a_name=a["name"], a_m1=a["member1"], a_m2=a["member2"],
            b_name=b["name"], b_m1=b["member1"], b_m2=b["member2"]))
    return render_template("schedule.html", rounds=rounds, played=finished,
                           live=live, total=len(data["matches"]))


@app.route("/standings")
def standings():
    data = load_data()
    if not data["teams"]:
        return redirect(url_for("index"))
    rows = compute_standings(data)
    played = sum(1 for m in data["matches"] if match_state(m)["finished"])
    return render_template("standings.html", rows=rows, played=played,
                           total=len(data["matches"]))


@app.route("/reshuffle", methods=["POST"])
def reshuffle():
    with _lock:
        data = load_data()
        if data["teams"]:
            data["matches"] = build_matches([t["id"] for t in data["teams"]])
            save_data(data)
            flash("New random draw created. All scores were cleared.", "ok")
    return redirect(url_for("schedule"))


@app.route("/reset", methods=["POST"])
def reset():
    with _lock:
        save_data({"teams": [], "matches": []})
    return redirect(url_for("index"))


@app.route("/match/<int:match_id>")
def match_page(match_id):
    data = load_data()
    m = find_match(data, match_id)
    by_id = {t["id"]: t for t in data["teams"]}
    return render_template("match.html", m=m, a=by_id[m["team_a"]], b=by_id[m["team_b"]],
                           st=match_state(m), target=SET_TARGET, cap=SET_CAP)


def _update_match(match_id, change):
    with _lock:
        data = load_data()
        m = find_match(data, match_id)
        message = change(m)
        save_data(data)
    if message:
        flash(message, "error")
    if request.headers.get("X-Requested-With") == "fetch":
        return match_page(match_id)
    return redirect(url_for("match_page", match_id=match_id))


@app.route("/match/<int:match_id>/point", methods=["POST"])
def add_point(match_id):
    side = request.form.get("side")

    def change(m):
        if side not in ("a", "b"):
            return "Choose which side scored."
        st = match_state(m)
        if st["finished"]:
            return "This match is finished. Undo the last point or reset the match to change it."
        m.setdefault("log", []).append(side)

    return _update_match(match_id, change)


@app.route("/match/<int:match_id>/undo", methods=["POST"])
def undo_point(match_id):
    def change(m):
        if m.get("log"):
            m["log"].pop()

    return _update_match(match_id, change)


@app.route("/match/<int:match_id>/clear", methods=["POST"])
def clear_match(match_id):
    def change(m):
        m["log"] = []

    return _update_match(match_id, change)


@app.route("/match/<int:match_id>/server", methods=["POST"])
def first_server(match_id):
    side = request.form.get("side")

    def change(m):
        if side in ("a", "b") and not m.get("log"):
            m["first_server"] = side

    return _update_match(match_id, change)


def round_name(size, r):
    teams = size // (2 ** (r - 1))
    return {2: "Final", 4: "Semifinals", 8: "Quarterfinals"}.get(teams, f"Round of {teams}")


def seed_slots(size, seed_count):
    """Bracket slot for each seed: 1 on top, 2 at the bottom, 3-4 and 5-8 drawn into set places."""
    pos = {}
    if seed_count >= 1:
        pos[1] = 0
    if seed_count >= 2:
        pos[2] = size - 1
    if seed_count >= 4:
        s34 = [size // 2 - 1, size // 2]
        random.shuffle(s34)
        pos[3], pos[4] = s34
    if seed_count >= 8:
        eighth = size // 8
        spots = [1, 2, 5, 6]
        random.shuffle(spots)
        for seed, e in zip((5, 6, 7, 8), spots):
            pos[seed] = e * eighth + (eighth - 1 if e % 2 == 0 else 0)
    return pos


def max_seeds(size):
    return 2 if size <= 4 else 4 if size == 8 else 8


def build_knockout(teams, seed_count):
    """Teams are listed in seed order (team 1 = seed 1). Byes go to the top seeds."""
    n = len(teams)
    size = 1
    while size < n:
        size *= 2
    rounds = size.bit_length() - 1
    ids = [t["id"] for t in teams]

    slots = [None] * size
    seed_pos = seed_slots(size, seed_count)
    for seed, pos in seed_pos.items():
        slots[pos] = ids[seed - 1]

    left = size - n
    for seed in sorted(seed_pos):
        if left == 0:
            break
        slots[seed_pos[seed] ^ 1] = -1
        left -= 1
    if left:
        free = [p for p in range(0, size, 2) if slots[p] is None and slots[p + 1] is None]
        free = [p for p in range(0, size, 2) if slots[p] is None and slots[p + 1] is None]
        for p in random.sample(free, left):
            slots[p + random.randint(0, 1)] = -1

    rest = ids[seed_count:]
    random.shuffle(rest)
    it = iter(rest)
    for p in range(size):
        if slots[p] is None:
            slots[p] = next(it)

    matches, mid = [], 1
    for r in range(1, rounds + 1):
        for i in range(size // (2 ** r)):
            m = {"id": mid, "round": r, "index": i, "team_a": None, "team_b": None,
                 "first_server": "a", "log": []}
            if r == 1:
                a, b = slots[2 * i], slots[2 * i + 1]
                m["team_a"] = None if a == -1 else a
                m["team_b"] = None if b == -1 else b
            matches.append(m)
            mid += 1

    return {"teams": teams, "size": size, "rounds": rounds, "seed_count": seed_count,
            "seeds": {str(ids[s - 1]): s for s in range(1, seed_count + 1)},
            "matches": matches}


def resolve_bracket(k):
    """Work out who plays who in every round, from the results so far."""
    teams = {t["id"]: t for t in k["teams"]}
    seeds = k.get("seeds", {})
    views = {}
    for m in sorted(k["matches"], key=lambda m: (m["round"], m["index"])):
        r, i = m["round"], m["index"]
        if r == 1:
            a_id, b_id = m["team_a"], m["team_b"]
        else:
            a_id = views[(r - 1, 2 * i)]["winner_id"]
            b_id = views[(r - 1, 2 * i + 1)]["winner_id"]
        bye = r == 1 and (a_id is None or b_id is None)
        ready = bool(a_id and b_id)
        st = play_state(m if ready else {}, KO_MAX_SETS, KO_SETS_TO_WIN)
        winner = None
        if bye:
            winner = a_id or b_id
        elif ready and st["finished"]:
            winner = a_id if st["wins_a"] > st["wins_b"] else b_id
        views[(r, i)] = dict(
            m, a_id=a_id, b_id=b_id, a=teams.get(a_id), b=teams.get(b_id),
            a_seed=seeds.get(str(a_id)), b_seed=seeds.get(str(b_id)),
            bye=bye, ready=ready, st=st, winner_id=winner,
            round_name=round_name(k["size"], r))
    return views


def build_podium(k, views):
    final = views[(k["rounds"], 0)]
    if final["winner_id"] is None:
        return None
    champ_is_a = final["winner_id"] == final["a_id"]
    bronze = []
    for i in range(2):
        sf = views[(k["rounds"] - 1, i)]
        if sf["winner_id"] is not None and not sf["bye"]:
            bronze.append(sf["b"] if sf["winner_id"] == sf["a_id"] else sf["a"])
    return {"champion": final["a"] if champ_is_a else final["b"],
            "runner_up": final["b"] if champ_is_a else final["a"],
            "bronze": bronze}


def next_round_started(k, m):
    if m["round"] >= k["rounds"]:
        return False
    nxt = next(x for x in k["matches"]
               if x["round"] == m["round"] + 1 and x["index"] == m["index"] // 2)
    return bool(nxt.get("log"))


@app.route("/knockout")
def ko_index():
    k = load_ko()
    if not k["teams"]:
        prefill = [[t["name"], t["member1"], t["member2"]] for t in load_data()["teams"]]
        return render_template(
            "setup.html", action=url_for("ko_generate"), heading="Set up the knockout",
            intro="Teams play single-elimination rounds until one team is left. Every match is best of 3 sets.",
            button="Draw the bracket", min_teams=KO_MIN, max_teams=KO_MAX,
            default_rows=8, prefill=prefill, show_seeds=True,
            hint="List the strongest teams first: with seeding on, the first teams are seeds 1, 2, 3 and so on. "
                 "If the number of teams isn't 4, 8, 16 or 32, the top seeds get byes into round 2.")
    views = resolve_bracket(k)
    rounds = [{"name": round_name(k["size"], r),
               "matches": [views[(r, i)] for i in range(k["size"] // (2 ** r))]}
              for r in range(1, k["rounds"] + 1)]
    playable = [v for v in views.values() if not v["bye"]]
    finished = sum(1 for v in playable if v["st"]["finished"])
    live = sum(1 for v in playable if v["ready"] and v["st"]["started"] and not v["st"]["finished"])
    return render_template("knockout.html", rounds=rounds, k=k, played=finished, live=live,
                           total=len(playable), podium=build_podium(k, views))


@app.route("/knockout/generate", methods=["POST"])
def ko_generate():
    teams = read_teams(KO_MIN, KO_MAX)
    if teams is None:
        return redirect(url_for("ko_index"))
    try:
        wanted = int(request.form.get("seeds", 0))
    except ValueError:
        wanted = 0
    size = 1
    while size < len(teams):
        size *= 2
    limit = min(wanted, max_seeds(size), len(teams))
    seed_count = max([s for s in (0, 2, 4, 8) if s <= limit])
    if seed_count < wanted:
        flash(f"A draw of {size} teams has room for {seed_count or 'no'} seeds, so that many were used.", "ok")
    with _lock:
        save_ko(build_knockout(teams, seed_count))
    return redirect(url_for("ko_index"))


@app.route("/knockout/redraw", methods=["POST"])
def ko_redraw():
    with _lock:
        k = load_ko()
        if k["teams"]:
            save_ko(build_knockout(k["teams"], k.get("seed_count", 0)))
            flash("New random draw created. All scores were cleared.", "ok")
    return redirect(url_for("ko_index"))


@app.route("/knockout/reset", methods=["POST"])
def ko_reset():
    with _lock:
        save_ko({"teams": [], "matches": [], "size": 0, "rounds": 0, "seeds": {}, "seed_count": 0})
    return redirect(url_for("ko_index"))


@app.route("/knockout/match/<int:match_id>")
def ko_match(match_id):
    k = load_ko()
    m = find_match(k, match_id)
    v = resolve_bracket(k)[(m["round"], m["index"])]
    if v["bye"] or not v["ready"]:
        flash("That match isn't ready yet. It starts when both teams are known.", "error")
        return redirect(url_for("ko_index"))
    is_final = m["round"] == k["rounds"]
    next_name = None if is_final else round_name(k["size"], m["round"] + 1)
    return render_template("knockout_match.html", m=m, v=v, a=v["a"], b=v["b"], st=v["st"],
                           is_final=is_final, next_name=next_name,
                           target=SET_TARGET, cap=SET_CAP)


def _ko_update(match_id, change):
    with _lock:
        k = load_ko()
        m = find_match(k, match_id)
        v = resolve_bracket(k)[(m["round"], m["index"])]
        message = None
        if not v["ready"]:
            message = "That match isn't ready yet."
        else:
            message = change(k, m, v)
        if not message:
            save_ko(k)
    if message:
        flash(message, "error")
    if request.headers.get("X-Requested-With") == "fetch":
        return ko_match(match_id)
    return redirect(url_for("ko_match", match_id=match_id))


LOCKED = "The next round has already started. Reset that match first to change this result."


@app.route("/knockout/match/<int:match_id>/point", methods=["POST"])
def ko_point(match_id):
    side = request.form.get("side")

    def change(k, m, v):
        if side not in ("a", "b"):
            return "Choose which side scored."
        if v["st"]["finished"]:
            return "This match is finished. Undo the last point or reset the match to change it."
        m.setdefault("log", []).append(side)

    return _ko_update(match_id, change)


@app.route("/knockout/match/<int:match_id>/undo", methods=["POST"])
def ko_undo(match_id):
    def change(k, m, v):
        if m.get("log"):
            if v["st"]["finished"] and next_round_started(k, m):
                return LOCKED
            m["log"].pop()

    return _ko_update(match_id, change)


@app.route("/knockout/match/<int:match_id>/clear", methods=["POST"])
def ko_clear(match_id):
    def change(k, m, v):
        if v["st"]["finished"] and next_round_started(k, m):
            return LOCKED
        m["log"] = []

    return _ko_update(match_id, change)


@app.route("/knockout/match/<int:match_id>/server", methods=["POST"])
def ko_server(match_id):
    side = request.form.get("side")

    def change(k, m, v):
        if side in ("a", "b") and not m.get("log"):
            m["first_server"] = side

    return _ko_update(match_id, change)


if __name__ == "__main__":
    app.run(debug=True)
