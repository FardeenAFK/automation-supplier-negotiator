"""Supplier negotiator: negotiates the small supplier contracts nobody has time for, inside limits you set, and hands the hard ones to a person.

Run:  python3 run.py     (reads sample/suppliers.csv, sample/policy.json and sample/supplier-replies.json, writes to out/)

For each supplier it opens by asking for more than the target saving, then moves round by round. When the supplier
refuses and says what it values (faster payment, a longer contract, a volume commitment), that lever is traded first,
cheapest for the buyer first, never past the limits in policy.json. Every offer still nets the buyer at least the
target after the cost of what was given. It stops and hands over to a person, with the transcript and the best offer so
far, when the rounds run out, the supplier will not move, or the target would need a concession outside the policy.

In this demo the supplier's side is simulated from supplier-replies.json. Nothing is sent and nothing is signed.
"""
import csv, html, io, math, os
from email.message import EmailMessage

from common import IN, OUT, Problems, number, one_line, read_json, read_rows, slug, stop, write

LEVERS = ("faster_payment", "longer_contract", "volume_commitment")
HOLDS_BACK = (0.5, 0.25)              # simulated supplier: its first counter-offers keep back this share of its room
EPS = 1e-9


# ---- reading the inputs -----------------------------------------------------------------------------------------------
def read_policy(path):
    try:
        raw = read_json(path)
    except OSError:
        stop("The policy file (policy.json) is missing, so there are no limits to negotiate inside.")
    except ValueError:
        stop("The policy file (policy.json) could not be read: check it for a missing bracket, quote or comma.")
    if not isinstance(raw, dict):
        stop("The policy file (policy.json) must be one block in curly brackets with your limits in it.")
    try:
        p = {"buyer": one_line(raw.get("buyer")) or "Our company", "buyer_email": one_line(raw.get("buyer_email")) or "purchasing@example.com",
             "currency": one_line(raw.get("currency"))[:3], "target": number(raw.get("target_saving_percent"), "target_saving_percent"),
             "extra": number(raw.get("opening_extra_percent", 3), "opening_extra_percent"),
             "rounds": number(raw.get("max_rounds", 4), "max_rounds"),
             "shortest": number(raw.get("shortest_payment_days", 0), "shortest_payment_days"),
             "high_to_person": raw.get("high_importance_always_to_a_person", True) is not False, "limit": {}, "cost": {}}
        levers = raw.get("levers") if isinstance(raw.get("levers"), dict) else {}
        for name in LEVERS:
            entry = levers.get(name) if isinstance(levers.get(name), dict) else {}
            p["limit"][name] = int(number(entry.get("most_you_may_concede", 0), f"{name} most_you_may_concede"))
            p["cost"][name] = number(entry.get("cost_percent_of_annual_spend_per_unit", 0), f"{name} cost")
    except ValueError as e:
        stop(f"The policy file (policy.json) has a value that is not a number: {e}.")
    if p["rounds"] != int(p["rounds"]) or not 1 <= p["rounds"] <= 20:
        stop("In policy.json, max_rounds must be a whole number from 1 to 20.")
    p["rounds"] = int(p["rounds"])
    if p["target"] < 0 or p["extra"] < 0 or p["target"] + p["extra"] >= 100:
        stop("In policy.json, the target saving and the opening extra must be percentages from 0 up, adding to less than 100.")
    if p["shortest"] < 0 or any(v < 0 for v in p["limit"].values()) or any(v < 0 for v in p["cost"].values()):
        stop("In policy.json, limits and costs cannot be negative.")
    p["limit"]["volume_commitment"] = min(p["limit"]["volume_commitment"], 100)
    return p


def read_replies(path):
    try:
        raw = read_json(path)
    except OSError:
        stop("The demo replies file (supplier-replies.json) is missing, so there is nobody to negotiate with.")
    except ValueError:
        stop("The demo replies file (supplier-replies.json) could not be read: check it for a missing bracket, quote or comma.")
    if not isinstance(raw, dict) or not isinstance(raw.get("suppliers"), dict):
        stop("The demo replies file (supplier-replies.json) needs a 'suppliers' block with one entry per supplier.")
    worth = raw.get("lever_worth_percent_per_unit") if isinstance(raw.get("lever_worth_percent_per_unit"), dict) else {}
    sim = {"worth": {}, "second": 0.5, "suppliers": {}}
    try:
        for name in LEVERS:
            sim["worth"][name] = max(0.0, number(worth.get(name, 0), name))
        sim["second"] = min(1.0, max(0.0, number(raw.get("second_lever_counts_for", 0.5), "second_lever_counts_for")))
    except ValueError as e:
        stop(f"The demo replies file (supplier-replies.json) has a value that is not a number: {e}.")
    for name, entry in raw["suppliers"].items():
        sim["suppliers"][key(name)] = entry
    return sim


def key(name):
    return one_line(name).lower()


def read_suppliers(path, problems):
    if not os.path.exists(path):
        stop("The supplier list (suppliers.csv) is missing.")
    rows, seen = [], set()
    for n, r in enumerate(read_rows(path), 2):
        label = f"suppliers.csv row {n}" + (f" ({one_line(r.get('supplier'))})" if one_line(r.get("supplier")) else "")
        try:
            name = one_line(r.get("supplier"))
            if not name:
                raise ValueError("no supplier name")
            if key(name) in seen:
                raise ValueError("this supplier is listed twice; the first row was kept")
            s = {"supplier": name, "item": one_line(r.get("item")) or "your product",
                 "price": number(r.get("current_price"), "current_price"), "volume": number(r.get("annual_volume"), "annual_volume"),
                 "pay_days": int(number(r.get("payment_days"), "payment_days")),
                 "months": int(number(r.get("contract_months_left"), "contract_months_left")),
                 "importance": one_line(r.get("importance")).lower(), "email": one_line(r.get("contact_email"))}
            if s["price"] <= 0 or s["volume"] <= 0:
                raise ValueError("price and volume must be more than zero")
            if s["pay_days"] < 0 or s["months"] < 0:
                raise ValueError("payment days and contract months cannot be negative")
            if s["importance"] not in ("low", "medium", "high"):
                raise ValueError(f"importance '{s['importance']}' is not low, medium or high")
            if "@" not in s["email"] or " " in s["email"]:
                raise ValueError(f"contact_email '{s['email']}' is not an email address")
        except ValueError as e:
            problems.add(label, str(e))
            continue
        seen.add(key(name))
        s["spend"] = s["price"] * s["volume"]
        s["dp"] = 2 if s["price"] >= 1 else 4
        rows.append(s)
    return rows


def reply_for(s, sim):
    """The simulated supplier's position, checked. Raises ValueError with a plain reason."""
    entry = sim["suppliers"].get(key(s["supplier"]))
    if not isinstance(entry, dict):
        raise ValueError("there is no entry for this supplier in supplier-replies.json, so it was not approached")
    lowest = number(entry.get("lowest_price"), "lowest_price")
    if lowest <= 0:
        raise ValueError("lowest_price must be more than zero")
    most, also = one_line(entry.get("values_most") or "none").lower(), one_line(entry.get("also_values") or "none").lower()
    for v in (most, also):
        if v not in LEVERS + ("none",):
            raise ValueError(f"'{v}' is not a lever (use faster_payment, longer_contract, volume_commitment or none)")
    weight = {name: 0.0 for name in LEVERS}
    if most != "none":
        weight[most] = 1.0
    if also != "none" and also != most:
        weight[also] = sim["second"]
    return {"lowest": lowest, "weight": weight}


# ---- money and wording ------------------------------------------------------------------------------------------------
def down(x, dp):
    return math.floor(x * 10 ** dp + EPS) / 10 ** dp


def up(x, dp):
    return math.ceil(x * 10 ** dp - EPS) / 10 ** dp


def concession_cost(s, given, policy):
    """What the levers given cost the buyer in a year, in money."""
    return sum(given[name] * policy["cost"][name] for name in LEVERS) / 100 * s["spend"]


def net_value(s, price, given, policy):
    """The true annual value of a deal: price saving times volume, minus the cost of the concessions."""
    return (s["price"] - price) * s["volume"] - concession_cost(s, given, policy)


def money(policy, x, dp=0):
    return f"{'-' if x < 0 else ''}{policy['currency']}{abs(x):,.{dp}f}"


def short_money(policy, x):
    """Money for a headline card: $72,151, or $1.27M once it would no longer fit."""
    return money(policy, x) if abs(x) < 1e6 else f"{'-' if x < 0 else ''}{policy['currency']}{abs(x) / 1e6:,.2f}M"


def terms_list(s, given):
    out = []
    if given["faster_payment"]:
        out.append(f"payment in {s['pay_days'] - given['faster_payment']} days instead of {s['pay_days']}")
    if given["longer_contract"]:
        out.append(f"contract extended by {given['longer_contract']} months (to {s['months'] + given['longer_contract']} months)")
    if given["volume_commitment"]:
        out.append(f"{given['volume_commitment']}% of this year's volume guaranteed")
    return out


def terms_text(s, given):
    return "; ".join(terms_list(s, given)) or "no change to payment, contract length or volume"


WANTS = {"faster_payment": "being paid sooner", "longer_contract": "a longer contract", "volume_commitment": "a guaranteed volume"}
OFFER = {"faster_payment": lambda s, g: f"pay in {s['pay_days'] - g} days instead of {s['pay_days']}",
         "longer_contract": lambda s, g: f"extend the contract by {g} months",
         "volume_commitment": lambda s, g: f"guarantee {g}% of this year's volume"}


# ---- one negotiation --------------------------------------------------------------------------------------------------
def negotiate(s, policy, reply, sim):
    """Round-by-round talk with one supplier. Returns the outcome, the terms, the transcript and the best offer so far."""
    rounds, target = policy["rounds"], policy["target"]
    opening = target + policy["extra"]
    price_text = lambda p: money(policy, p, s["dp"])
    ask = lambda r: opening if rounds == 1 else opening - (opening - target) * (r - 1) / (rounds - 1)   # the net saving asked for in round r
    cap = {"faster_payment": min(policy["limit"]["faster_payment"], max(0, int(s["pay_days"] - policy["shortest"]))),
           "longer_contract": policy["limit"]["longer_contract"], "volume_commitment": policy["limit"]["volume_commitment"]}
    given = {name: 0 for name in LEVERS}
    floor = lambda g: reply["lowest"] * (1 - sum(g[n] * sim["worth"][n] * reply["weight"][n] for n in LEVERS) / 100)
    net_percent = lambda p, g: 100 * net_value(s, p, g, policy) / s["spend"]
    # levers the supplier asks about, in the order that costs the buyer least for what the supplier values most
    named = sorted((n for n in LEVERS if reply["weight"][n] > 0), key=lambda n: (cap[n] * policy["cost"][n] / reply["weight"][n], LEVERS.index(n)))
    usable = [n for n in named if cap[n] > 0]
    talk, best, stuck, known = [], None, 0, False
    say = lambda who, text: talk.append((who, text))
    done = lambda outcome, **more: dict({"outcome": outcome, "talk": talk, "given": dict(given), "best": best}, **more)

    for r in range(1, rounds + 1):
        if r > 1 and known:
            for n in usable:                                    # one step of the next lever that is not yet at its limit
                if given[n] < cap[n]:
                    given[n] = min(cap[n], given[n] + math.ceil(cap[n] / 2))
                    break
        price = down(s["price"] * (1 - (ask(r) + 100 * concession_cost(s, given, policy) / s["spend"]) / 100), s["dp"])
        cut = 100 * (s["price"] - price) / s["price"]
        sweet = [OFFER[n](s, given[n]) for n in LEVERS if given[n]]
        if r == 1:
            say("buyer", f"Hello, we are reviewing our agreement for {s['item']}. We pay {price_text(s['price'])} per unit today. "
                         f"Could you supply at {price_text(price)} ({cut:.1f}% less) from the next order, with everything else unchanged?")
        elif sweet:
            say("buyer", f"Understood. If we {' and '.join(sweet)}, could you do {price_text(price)} ({cut:.1f}% less)?")
        else:
            say("buyer", f"Understood. Could you meet us at {price_text(price)} ({cut:.1f}% less)?")
        low = floor(given)
        if price >= low - EPS:
            say("supplier", f"Yes, we can do {price_text(price)} per unit on those terms. Please send the paperwork.")
            say("buyer", "Thank you. A colleague will check and sign the agreement before anything changes.")
            return done("agreed", price=price, rounds=r, how="the supplier accepted our offer")
        hold = HOLDS_BACK[r - 1] if r <= len(HOLDS_BACK) else 0.0
        counter = min(s["price"], up(low + hold * (s["price"] - low), s["dp"])) if low < s["price"] else s["price"]
        hint = ""
        if not known:
            known = True
            hint = (" What would help us most is " + WANTS[named[0]] + (", and " + WANTS[named[1]] + " would help a little" if len(named) > 1 else "") + "."
                    if named else " There is nothing in the payment or contract terms that would change that for us.")
        if counter >= s["price"]:
            stuck += 1
            say("supplier", f"We cannot go below today's price of {price_text(s['price'])} on those terms.{hint}")
        else:
            stuck = 0
            say("supplier", f"We cannot do {price_text(price)}. The best we can offer on those terms is {price_text(counter)}.{hint}")
            if best is None or counter < best["price"] - EPS:
                best = {"price": counter, "given": dict(given), "net": net_value(s, counter, given, policy)}
            if net_percent(counter, given) >= (ask(r + 1) if r < rounds else target) - EPS:     # as good as what we would ask next anyway
                say("buyer", f"We can accept {price_text(counter)} on those terms. A colleague will check and sign the agreement before anything changes.")
                return done("agreed", price=counter, rounds=r, how="we accepted the supplier's counter-offer")
        if stuck >= 2 and not any(given[n] < cap[n] for n in usable):
            say("buyer", "Thank you for being clear. I am passing this to a colleague, who will be in touch.")
            return done("handoff", rounds=r, reason=f"The supplier will not move: it refused twice and held today's price of {price_text(s['price'])}.")
    say("buyer", "Thank you for your time. I am passing this to a colleague, who will be in touch.")
    if any(given[n] < cap[n] for n in usable):
        reason = f"The rounds ran out ({rounds} of {rounds} used) before every lever the supplier asked about could be offered in full."
    elif best:
        reason = (f"Reaching the {target:g}% target would need a concession outside the policy limits: "
                  f"the supplier's best offer nets {100 * best['net'] / s['spend']:.1f}% after concessions.")
    else:
        reason = f"Reaching the {target:g}% target would need a concession outside the policy limits: the supplier offered nothing below today's price."
    return done("handoff", rounds=rounds, reason=reason)


def opening_email(s, policy, first_message, rel):
    mail = EmailMessage()
    mail["To"], mail["From"] = one_line(s["email"]), one_line(policy["buyer_email"])
    mail["Subject"] = one_line(f"Your agreement with {policy['buyer']}: {s['item']}")[:200]
    mail["X-Status"] = "Draft - not sent"
    mail.set_content(f"{first_message}\n\nIf that price does not work, tell us what would help: paying you sooner, a longer contract "
                     f"or a guaranteed volume are all things we can talk about.\n\nKind regards,\nPurchasing team\n{policy['buyer']}\n", cte="8bit")
    path = os.path.join(OUT, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(bytes(mail))


# ---- the report page --------------------------------------------------------------------------------------------------
CSS = """
:root{--bg:#f5f5f7;--ink:#1d1d1f;--dim:#6e6e73;--card:rgba(255,255,255,.72);--inner:rgba(255,255,255,.6);--line:rgba(0,0,0,.1);
--accent:#0071e3;--link:#0066cc;--chip:rgba(0,0,0,.06);--tint:rgba(0,113,227,.1);--w1:rgba(0,113,227,.2);--w2:rgba(142,142,160,.22)}
@media (prefers-color-scheme:dark){:root{--bg:#0a0a0c;--ink:#f5f5f7;--dim:#a1a1a6;--card:rgba(30,30,34,.66);--inner:rgba(255,255,255,.05);
--line:rgba(255,255,255,.14);--link:#4aa8ff;--chip:rgba(255,255,255,.1);--tint:rgba(41,151,255,.18);--w1:rgba(0,113,227,.3);--w2:rgba(120,120,150,.2)}}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",Inter,system-ui,sans-serif;
font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased}
body::before{content:"";position:fixed;inset:-80px;z-index:-1;filter:blur(40px);background:radial-gradient(42% 36% at 12% 4%,var(--w1),transparent 72%),
radial-gradient(40% 34% at 92% 10%,var(--w2),transparent 72%),radial-gradient(46% 40% at 60% 100%,var(--w1),transparent 74%)}
.wrap{max-width:1100px;margin:0 auto;padding:32px 16px 48px}
h1{font-size:28px;line-height:1.15;letter-spacing:-.02em;margin:0 0 8px;font-weight:700}
h2{font-size:20px;letter-spacing:-.01em;margin:32px 0 12px;font-weight:600}
h3{font-size:15px;margin:0;font-weight:600;overflow-wrap:anywhere}
p{margin:0}.dim{color:var(--dim)}.small{font-size:13px}
.glass{background:var(--card);border:1px solid var(--line);border-radius:16px;-webkit-backdrop-filter:blur(24px) saturate(1.6);
backdrop-filter:blur(24px) saturate(1.6);box-shadow:0 1px 2px rgba(0,0,0,.04),0 8px 24px rgba(0,0,0,.05)}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:24px 0 12px}
.kpi{padding:16px;min-width:0}.kpi b{display:block;font-size:28px;line-height:1.1;letter-spacing:-.02em;font-weight:700;white-space:nowrap}
.kpi span{display:block;font-size:13px;margin-top:4px}.kpi small{display:block;font-size:12px;color:var(--dim);margin-top:2px}
.kpi.lead b{color:var(--link)}
.note{padding:12px 16px;margin-top:12px;font-size:13px;color:var(--dim)}
.chart{padding:16px}.chart svg{display:block;width:100%;max-width:760px;height:auto}
.chart text{font:13px -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",Inter,system-ui,sans-serif;fill:var(--ink);font-variant-numeric:tabular-nums}
.chart text.dim{fill:var(--dim)}.chart .bar{fill:var(--accent)}.chart .base{stroke:var(--line);stroke-width:1}.chart .stub{fill:var(--chip)}
.case{padding:16px;margin-bottom:16px}
.top{display:flex;gap:12px;align-items:flex-start;justify-content:space-between;flex-wrap:wrap}
.chips{display:flex;gap:8px;flex-wrap:wrap}
.chip{font-size:12px;font-weight:600;padding:4px 10px;border-radius:999px;background:var(--chip);white-space:nowrap}
.chip.tint{background:var(--tint);color:var(--link)}.chip.line{background:none;border:1px solid var(--line);color:var(--dim)}
.facts{display:grid;grid-template-columns:repeat(4,1fr);gap:12px 16px;margin:16px 0 0}
.facts div{min-width:0}.facts dt{font-size:12px;color:var(--dim)}.facts dd{margin:2px 0 0;font-weight:600;overflow-wrap:anywhere}
.facts dd small{display:block;font-weight:400;color:var(--dim);font-size:12px}
.why{margin-top:16px;padding-top:12px;border-top:1px solid var(--line);font-size:14px}.why b{font-weight:600}
details{margin-top:12px}summary{cursor:pointer;color:var(--link);font-weight:600;font-size:13px}
.talk{display:flex;flex-direction:column;gap:8px;margin-top:12px}
.msg{max-width:86%;padding:8px 12px;border-radius:14px;border:1px solid var(--line);background:var(--inner);font-size:14px;overflow-wrap:anywhere}
.msg b{display:block;font-size:12px;font-weight:600;color:var(--dim);margin-bottom:2px}
.msg.buyer{align-self:flex-end;background:var(--tint);border-color:transparent}
ul.plain{margin:0;padding:12px 16px 12px 32px}ul.plain li{margin:4px 0;overflow-wrap:anywhere}
@media (max-width:760px){.facts{grid-template-columns:repeat(2,1fr)}}
@media (max-width:700px){.kpis{gap:8px}.kpi{padding:12px}.kpi b{font-size:22px}}
@media (max-width:480px){.kpis{grid-template-columns:repeat(2,1fr)}h1{font-size:24px}}
"""


def chart(results, policy):
    """Horizontal bars in inline SVG: net saving per year for each supplier, biggest first."""
    e = html.escape
    rows = sorted(results, key=lambda x: (-(x["net"] if x["outcome"] == "agreed" else -1), x["s"]["supplier"].lower()))
    top = max([x["net"] for x in rows if x["outcome"] == "agreed"] + [1])
    left, span, step = 220, 300, 28
    height = len(rows) * step + 8
    parts = [f"<svg viewBox='0 0 640 {height}' role='img' aria-label='Net saving per year for each supplier'>",
             f"<line class='base' x1='{left}' y1='0' x2='{left}' y2='{height - 8}'/>"]
    for i, x in enumerate(rows):
        y = i * step + 4
        name = x["s"]["supplier"]
        name = name if len(name) <= 29 else name[:28].rstrip() + "…"
        parts.append(f"<g><title>{e(x['s']['supplier'])}: {e(x['label'])}</title><text x='{left - 12}' y='{y + 15}' text-anchor='end'>{e(name)}</text>")
        if x["outcome"] == "agreed":
            w = max(3, round(span * max(0, x["net"]) / top, 1))
            parts.append(f"<path class='bar' d='M{left} {y}h{max(0, w - 4)}a4 4 0 0 1 4 4v12a4 4 0 0 1 -4 4h-{max(0, w - 4)}z'/>"
                         f"<text x='{left + w + 8}' y='{y + 15}'>{e(money(policy, x['net']))}</text></g>")
        else:
            parts.append(f"<rect class='stub' x='{left}' y='{y}' width='3' height='20'/><text class='dim' x='{left + 11}' y='{y + 15}'>Handed to a person</text></g>")
    return "".join(parts) + "</svg>"


def card(x, policy):
    e, s = html.escape, x["s"]
    agreed = x["outcome"] == "agreed"
    chip = "<span class='chip tint'>Agreed</span>" if agreed else "<span class='chip line'>Handed to a person</span>"
    head = (f"<article class='glass case'><div class='top'><div><h3>{e(s['supplier'])}</h3><p class='small dim'>{e(s['item'])} &middot; "
            f"{e(money(policy, s['spend']))} a year &middot; {e(s['importance'])} importance</p></div><div class='chips'>{chip}</div></div>")
    if agreed:
        facts = ("<dl class='facts'>"
                 f"<div><dt>Price per unit</dt><dd>{e(money(policy, x['price'], s['dp']))} <small>was {e(money(policy, s['price'], s['dp']))}, {x['cut']:.1f}% less</small></dd></div>"
                 f"<div><dt>Terms agreed</dt><dd>{e(terms_text(s, x['given']).capitalize())}</dd></div>"
                 f"<div><dt>Net saving a year</dt><dd>{e(money(policy, x['net']))} <small>{e(money(policy, x['gross']))} on price, less {e(money(policy, x['cost']))} for concessions</small></dd></div>"
                 f"<div><dt>Rounds</dt><dd>{x['rounds']} of {policy['rounds']} <small>{e(x['how'])}</small></dd></div></dl>"
                 "<p class='why'><b>Next:</b> agreed in principle. A person checks and signs before anything changes.</p>")
    else:
        b = x.get("best")
        offer = (f"{e(money(policy, b['price'], s['dp']))} <small>{100 * (s['price'] - b['price']) / s['price']:.1f}% less, with {e(terms_text(s, b['given']))}</small>"
                 if b else "None below today's price")
        facts = ("<dl class='facts'>"
                 f"<div><dt>Price per unit today</dt><dd>{e(money(policy, s['price'], s['dp']))}</dd></div>"
                 f"<div><dt>Best offer so far</dt><dd>{offer}</dd></div>"
                 f"<div><dt>Worth if it reaches target</dt><dd>{e(money(policy, s['spend'] * policy['target'] / 100))} <small>a year at {policy['target']:g}%</small></dd></div>"
                 f"<div><dt>Rounds</dt><dd>{x['rounds']} of {policy['rounds']}</dd></div></dl>"
                 f"<p class='why'><b>Why a person:</b> {e(x['reason'])}</p>")
    talk = ""
    if x["talk"]:
        who = {"buyer": policy["buyer"] + " (this tool)", "supplier": s["supplier"]}
        msgs = "".join(f"<div class='msg {w}'><b>{e(who[w])}</b>{e(t)}</div>" for w, t in x["talk"])
        talk = f"<details{'' if agreed else ' open'}><summary>Transcript, {len(x['talk'])} messages</summary><div class='talk'>{msgs}</div></details>"
    return head + facts + talk + "</article>"


def page(results, problems, totals, policy):
    e = html.escape
    kpis = ("<section class='kpis' aria-label='Headline numbers'>"
            f"<div class='glass kpi'><b>{totals['approached']}</b><span>Suppliers approached</span><small>{totals['direct']} more went straight to a person</small></div>"
            f"<div class='glass kpi'><b>{totals['agreed']}</b><span>Deals agreed</span><small>{totals['rate']}% of those approached</small></div>"
            f"<div class='glass kpi'><b>{totals['average']:.1f}%</b><span>Average saving</span><small>price cut on agreed deals</small></div>"
            f"<div class='glass kpi lead'><b>{e(short_money(policy, totals['net']))}</b><span>Net annual saving</span><small>after {e(money(policy, totals['cost']))} of concessions</small></div></section>")
    agreed = sorted((x for x in results if x["outcome"] == "agreed"), key=lambda x: (-x["net"], x["s"]["supplier"].lower()))
    handed = sorted((x for x in results if x["outcome"] != "agreed"), key=lambda x: (not x["talk"], -x["s"]["spend"], x["s"]["supplier"].lower()))
    body = ""
    if results:
        body += f"<h2>Net saving a year, by supplier</h2><div class='glass chart'>{chart(results, policy)}</div>"
    if agreed:
        body += f"<h2>Agreed ({len(agreed)})</h2>" + "".join(card(x, policy) for x in agreed)
    if handed:
        body += f"<h2>Handed to a person ({len(handed)})</h2>" + "".join(card(x, policy) for x in handed)
    if not results:
        body += "<p class='glass note'>No supplier could be read from suppliers.csv.</p>"
    if problems.items:
        items = "".join(f"<li><b>{e(w)}</b> <span class='dim'>{e(y)}</span></li>" for w, y in problems.items)
        body += f"<h2>Could not be used ({len(problems.items)})</h2><div class='glass'><ul class='plain'>{items}</ul></div>"
    limits = (f"Limits used: at least {policy['target']:g}% net saving, up to {policy['limit']['faster_payment']} days faster payment, "
              f"{policy['limit']['longer_contract']} extra contract months, {policy['limit']['volume_commitment']}% of volume guaranteed, {policy['rounds']} rounds.")
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>Supplier negotiations</title><style>{CSS}</style></head><body><main class='wrap'>"
            f"<h1>Supplier negotiations</h1><p class='dim'>{e(policy['buyer'])}. {e(limits)}</p>{kpis}"
            "<p class='glass note'>In this demo the supplier's replies are simulated from the sample file. Live, it would exchange real messages "
            f"with each supplier, and a person signs every agreement.</p>{body}</main></body></html>")


def cell(value):
    """A spreadsheet cell that can never be read as a formula."""
    s = one_line(value)
    return "'" + s if s and s[0] in "=+@" else s


def sheet(header, rows):
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow([cell(v) for v in r])
    return out.getvalue()


def main():
    problems = Problems()
    policy = read_policy(os.path.join(IN, "policy.json"))
    sim = read_replies(os.path.join(IN, "supplier-replies.json"))
    suppliers = read_suppliers(os.path.join(IN, "suppliers.csv"), problems)

    folder = os.path.join(OUT, "offers")                        # drafts from an earlier run never linger
    if os.path.isdir(folder):
        for old in os.listdir(folder):
            if old.endswith(".eml"):
                os.remove(os.path.join(folder, old))
    results, used = [], set()
    for s in suppliers:
        if s["importance"] == "high" and policy["high_to_person"]:
            results.append({"s": s, "outcome": "handoff", "talk": [], "rounds": 0, "best": None, "given": {n: 0 for n in LEVERS}, "direct": True,
                            "reason": "High-importance supplier: the policy says a person always leads these.", "label": "handed to a person"})
            continue
        try:
            reply = reply_for(s, sim)
        except ValueError as e:
            problems.add(s["supplier"], str(e))
            continue
        x = dict(negotiate(s, policy, reply, sim), s=s)
        name = slug(s["supplier"], "supplier")
        while name in used:
            name += "-2"
        used.add(name)
        x["offer_file"] = f"offers/{name}.eml"
        opening_email(s, policy, x["talk"][0][1], x["offer_file"])
        if x["outcome"] == "agreed":
            x["gross"] = (s["price"] - x["price"]) * s["volume"]
            x["cost"] = concession_cost(s, x["given"], policy)
            x["net"] = net_value(s, x["price"], x["given"], policy)
            x["cut"] = 100 * (s["price"] - x["price"]) / s["price"]
            x["label"] = f"net saving {money(policy, x['net'])} a year"
        else:
            x["label"] = "handed to a person"
        results.append(x)

    agreed = [x for x in results if x["outcome"] == "agreed"]
    handed = [x for x in results if x["outcome"] != "agreed"]
    approached = [x for x in results if not x.get("direct")]
    totals = {"approached": len(approached), "direct": len(results) - len(approached), "agreed": len(agreed),
              "rate": round(100 * len(agreed) / len(approached)) if approached else 0,
              "average": sum(x["cut"] for x in agreed) / len(agreed) if agreed else 0.0,
              "net": sum(x["net"] for x in agreed), "cost": sum(x["cost"] for x in agreed)}

    write(os.path.join(OUT, "agreements.csv"), sheet(
        ["supplier", "item", "current_price", "agreed_price", "saving_percent", "annual_volume", "price_saving_per_year", "payment_days",
         "contract_months", "volume_guaranteed_percent", "concession_cost_per_year", "net_saving_per_year", "net_saving_percent", "rounds", "status"],
        [[x["s"]["supplier"], x["s"]["item"], f"{x['s']['price']:.{x['s']['dp']}f}", f"{x['price']:.{x['s']['dp']}f}", f"{x['cut']:.2f}", f"{x['s']['volume']:g}",
          f"{x['gross']:.2f}", x["s"]["pay_days"] - x["given"]["faster_payment"], x["s"]["months"] + x["given"]["longer_contract"],
          x["given"]["volume_commitment"], f"{x['cost']:.2f}", f"{x['net']:.2f}", f"{100 * x['net'] / x['s']['spend']:.2f}", x["rounds"],
          "agreed in principle, needs a signature"] for x in agreed]))
    write(os.path.join(OUT, "handoff.csv"), sheet(
        ["supplier", "item", "importance", "contact_email", "annual_spend", "reason", "rounds", "best_offer_price", "best_offer_saving_percent", "best_offer_terms"],
        [[x["s"]["supplier"], x["s"]["item"], x["s"]["importance"], x["s"]["email"], f"{x['s']['spend']:.2f}", x["reason"], x["rounds"],
          f"{x['best']['price']:.{x['s']['dp']}f}" if x["best"] else "", f"{100 * (x['s']['price'] - x['best']['price']) / x['s']['price']:.2f}" if x["best"] else "",
          terms_text(x["s"], x["best"]["given"]) if x["best"] else ""] for x in handed]))
    write(os.path.join(OUT, "negotiations.html"), page(results, problems, totals, policy))
    problems.save()
    print(f"Approached {totals['approached']} suppliers: {totals['agreed']} deals agreed ({totals['rate']}%), average saving {totals['average']:.1f}%, "
          f"net saving {money(policy, totals['net'])} a year after concessions; {len(handed)} handed to a person.{problems.tail()}")


if __name__ == "__main__":
    main()
