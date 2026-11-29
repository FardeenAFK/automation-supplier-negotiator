"""End-to-end checks. Run:  python3 -m unittest discover tests"""
import json, os, shutil, subprocess, sys, tempfile, threading, unittest, urllib.error, urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
EXPECT = ["negotiations.html", "agreements.csv", "handoff.csv", "offers/alder-finch-packaging.eml"]
BOM = b"\xef\xbb\xbf"


class ToolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.inp, self.out = os.path.join(self.tmp, "in"), os.path.join(self.tmp, "out")
        shutil.copytree(os.path.join(ROOT, "sample"), self.inp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_tool(self, *args):
        return subprocess.run([sys.executable, os.path.join(ROOT, "run.py"), *args], capture_output=True, text=True,
                              env=dict(os.environ, AFK_INPUT=self.inp, AFK_OUT=self.out))

    def edit(self, name, change):
        p = os.path.join(self.inp, name)
        text = change(open(p, encoding="utf-8").read())
        open(p, "w", encoding="utf-8").write(text)

    def outside(self):
        """Files written anywhere in the temp folder other than the input and output folders."""
        return [n for n in os.listdir(self.tmp) if n not in ("in", "out")]

    def test_makes_every_output(self):
        r = self.run_tool()
        self.assertEqual(r.returncode, 0, r.stderr)
        for f in EXPECT:
            p = os.path.join(self.out, f)
            self.assertTrue(os.path.isfile(p), f + " was not made")
            self.assertGreater(os.path.getsize(p), 20, f + " is empty")

    def test_second_run_is_safe(self):
        self.assertEqual(self.run_tool().returncode, 0)
        r = self.run_tool()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_excel_export_with_hidden_marker(self):
        for d, _, names in os.walk(self.inp):
            for n in names:
                p = os.path.join(d, n)
                data = open(p, "rb").read()
                open(p, "wb").write(BOM + data.replace(b"\n", b"\r\n"))
        r = self.run_tool()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for f in EXPECT:
            self.assertTrue(os.path.isfile(os.path.join(self.out, f)), f + " was not made from an Excel-style file")

    def test_never_shows_a_wall_of_code(self):
        for d, _, names in os.walk(self.inp):                    # cut every input file in half
            for n in names:
                p = os.path.join(d, n)
                data = open(p, "rb").read()
                open(p, "wb").write(data[:len(data) // 2])
        r = self.run_tool()
        self.assertNotIn("Traceback", r.stdout + r.stderr)
        self.assertEqual(self.outside(), [])

    def test_nothing_is_sent_without_a_mail_account(self):
        self.run_tool()
        env = {k: v for k, v in os.environ.items() if not k.startswith("SMTP_")}
        r = subprocess.run([sys.executable, os.path.join(ROOT, "send.py")], capture_output=True, text=True, env=dict(env, AFK_OUT=self.out))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("emails sent", r.stdout)

    def test_screen_runs_the_tool(self):
        import ui
        ui.reset()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), ui.make_handler({"title": "t", "tagline": "g", "steps": []}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        try:
            self.assertIn(b"Run the automation", urllib.request.urlopen(base + "/").read())
            self.assertTrue(json.load(urllib.request.urlopen(base + "/api/state"))["inputs"])
            res = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/run", data=b"{}", method="POST")))
            self.assertTrue(res["ok"], res["log"])
            made = [x["path"] for x in res["files"]]
            for f in EXPECT:
                self.assertIn(f, made)
            with self.assertRaises(urllib.error.HTTPError):                 # the screen only serves its own results
                urllib.request.urlopen(base + "/out/%2e%2e/%2e%2e/run.py")
            with self.assertRaises(urllib.error.HTTPError):                 # another website may not press Run
                urllib.request.urlopen(urllib.request.Request(base + "/api/run", data=b"{}", method="POST", headers={"Origin": "https://evil.example"}))
        finally:
            srv.shutdown()
            srv.server_close()
            shutil.rmtree(os.path.join(ROOT, "work"), ignore_errors=True)

    # ---- what this tool must get right ----
    def table(self, name):
        import csv
        with open(os.path.join(self.out, name), encoding="utf-8", newline="") as f:
            return {row["supplier"]: row for row in csv.DictReader(f)}

    def results(self):
        r = self.run_tool()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return self.table("agreements.csv"), self.table("handoff.csv"), r.stdout.strip().splitlines()[-1]

    def source(self):
        import csv
        with open(os.path.join(self.inp, "suppliers.csv"), encoding="utf-8", newline="") as f:
            return {row["supplier"]: row for row in csv.DictReader(f)}

    def policy(self, **change):
        def edit(text):
            p = json.loads(text)
            for k, v in change.items():
                if k in p["levers"]:
                    p["levers"][k]["most_you_may_concede"] = v
                else:
                    p[k] = v
            return json.dumps(p)
        self.edit("policy.json", edit)

    def reply(self, supplier, **change):
        def edit(text):
            d = json.loads(text)
            if change.get("remove"):
                del d["suppliers"][supplier]
            else:
                d["suppliers"][supplier].update(change)
            return json.dumps(d)
        self.edit("supplier-replies.json", edit)

    def within_limits(self, agreed, days=20, months=12, volume=80, shortest=10, target=3.0):
        src = self.source()
        self.assertTrue(agreed)
        for name, a in agreed.items():
            s = src[name]
            self.assertLess(float(a["agreed_price"]), float(s["current_price"]), name)
            self.assertGreaterEqual(int(a["payment_days"]), int(s["payment_days"]) - days, name)
            self.assertGreaterEqual(int(a["payment_days"]), min(shortest, int(s["payment_days"])), name)
            self.assertLessEqual(int(a["contract_months"]), int(s["contract_months_left"]) + months, name)
            self.assertGreaterEqual(int(a["contract_months"]), int(s["contract_months_left"]), name)
            self.assertLessEqual(int(a["volume_guaranteed_percent"]), volume, name)
            self.assertGreaterEqual(float(a["net_saving_percent"]), target, name)      # never a deal below the target after concessions
            self.assertGreater(float(a["net_saving_per_year"]), 0, name)

    def test_sample_headline_numbers(self):
        agreed, handed, last = self.results()
        self.assertEqual(last, "Approached 13 suppliers: 9 deals agreed (69%), average saving 4.8%, net saving $72,151 a year after concessions; 7 handed to a person.")
        self.assertEqual((len(agreed), len(handed)), (9, 7))
        self.assertAlmostEqual(sum(float(a["net_saving_per_year"]) for a in agreed.values()), 72151.0, places=2)
        self.assertAlmostEqual(sum(float(a["saving_percent"]) for a in agreed.values()) / 9, 4.8, places=1)
        page = open(os.path.join(self.out, "negotiations.html"), encoding="utf-8").read()
        for card in ("<b>13</b><span>Suppliers approached</span>", "<b>9</b><span>Deals agreed</span><small>69% of those approached</small>",
                     "<b>4.8%</b><span>Average saving</span>", "<b>$72,151</b><span>Net annual saving</span>"):
            self.assertIn(card, page)
        self.assertEqual(page.count("the supplier's replies are simulated from the sample file"), 1)
        self.assertIn("a person signs every agreement", page)
        self.assertIn("<svg", page)
        self.assertNotIn("<script", page.lower())
        self.assertFalse(os.path.exists(os.path.join(self.out, "problems.txt")))

    def test_no_agreement_ever_breaks_a_policy_limit(self):
        agreed, handed, _ = self.results()
        self.within_limits(agreed)
        # a supplier already paid in 14 days is never offered less than the 10-day floor
        self.assertEqual(handed["Oakhurst Janitorial"]["best_offer_terms"], "payment in 10 days instead of 14")
        self.assertIn("outside the policy limits", handed["Oakhurst Janitorial"]["reason"])
        # tighter limits, and every supplier wanting everything: still inside them
        self.policy(faster_payment=5, longer_contract=3, volume_commitment=20)
        for name in list(self.source()):
            self.reply(name, values_most="longer_contract", also_values="faster_payment")
        tight, _, _ = self.results()
        self.within_limits(tight, days=5, months=3, volume=20)
        self.assertLessEqual(len(tight), len(agreed))

    def test_net_saving_is_right_for_hand_checked_suppliers(self):
        agreed, _, _ = self.results()
        a = agreed["Alder & Finch Packaging"]                 # 6% off 18.40 is 17.296, rounded down to 17.29; nothing conceded
        self.assertEqual((a["agreed_price"], a["price_saving_per_year"], a["concession_cost_per_year"], a["net_saving_per_year"], a["rounds"]),
                         ("17.29", "13320.00", "0.00", "13320.00", "1"))                 # (18.40 - 17.29) x 12,000
        b = agreed["Larkfield Waste Services"]                # round 2: 6 extra months cost 6 x 0.05% of 102,000 = 306
        self.assertEqual((b["agreed_price"], b["contract_months"], b["price_saving_per_year"], b["concession_cost_per_year"], b["net_saving_per_year"]),
                         ("80.49", "9", "5412.00", "306.00", "5106.00"))                 # (85.00 - 80.49) x 1,200 = 5,412
        c = agreed["Brightwell Cleaning Supplies"]            # round 2: paid 10 days sooner costs 10 x 0.02% of 294,000 = 588
        self.assertEqual((c["agreed_price"], c["payment_days"], c["price_saving_per_year"], c["concession_cost_per_year"], c["net_saving_per_year"]),
                         ("9.29", "50", "15300.00", "588.00", "14712.00"))               # (9.80 - 9.29) x 30,000 = 15,300
        d = agreed["Marlow Scales & Weighing"]                # we took the supplier's counter-offer: its lowest price exactly
        self.assertEqual((d["agreed_price"], d["net_saving_per_year"]), ("115.90", "1435.00"))

    def test_a_high_importance_supplier_always_goes_to_a_person(self):
        agreed, handed, _ = self.results()
        for name in ("Fennick Trolley Co", "Hollin Refrigeration Parts", "Norcott Security Tags"):
            self.assertNotIn(name, agreed)
            self.assertIn("High-importance", handed[name]["reason"])
            self.assertEqual(handed[name]["rounds"], "0")
        self.assertFalse(os.path.exists(os.path.join(self.out, "offers", "fennick-trolley-co.eml")))
        # the easiest deal in the sample, marked high, is not negotiated either
        self.edit("suppliers.csv", lambda t: t.replace("45,8,low,sales@alderfinch", "45,8, HIGH ,sales@alderfinch"))
        agreed, handed, last = self.results()
        self.assertNotIn("Alder & Finch Packaging", agreed)
        self.assertIn("High-importance", handed["Alder & Finch Packaging"]["reason"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "offers", "alder-finch-packaging.eml")))
        self.assertIn("Approached 12 suppliers", last)

    def test_a_supplier_whose_lowest_price_is_above_today_is_handed_over(self):
        self.reply("Alder & Finch Packaging", lowest_price=30)
        self.reply("Kestrel Batteries", lowest_price=19.6)       # a little above today's 19.00, and it values levers
        agreed, handed, _ = self.results()
        for name in ("Alder & Finch Packaging", "Kestrel Batteries", "Garrow Pest Control"):
            self.assertNotIn(name, agreed)
            self.assertIn(name, handed)
        self.assertIn("will not move", handed["Alder & Finch Packaging"]["reason"])
        self.assertEqual(handed["Alder & Finch Packaging"]["best_offer_price"], "")
        self.assertIn("will not move", handed["Garrow Pest Control"]["reason"])
        self.within_limits(agreed)

    def test_rounds_never_exceed_the_maximum(self):
        counts = {}
        for most in (4, 2, 1, 7):
            self.policy(max_rounds=most)
            agreed, handed, _ = self.results()
            for row in list(agreed.values()) + list(handed.values()):
                self.assertLessEqual(int(row["rounds"]), most, row["supplier"])
            page = open(os.path.join(self.out, "negotiations.html"), encoding="utf-8").read()
            for card in page.split("<article")[1:]:               # in the transcript too: one "could you" per round
                self.assertLessEqual(card.lower().count("could you"), most)
            self.within_limits(agreed)
            counts[most] = len(agreed)
        self.assertEqual(counts[4], 9)
        self.assertLess(counts[1], counts[4])
        self.policy(max_rounds=4)
        _, handed, _ = self.results()
        self.assertIn("rounds ran out (4 of 4 used)", handed["Jessop Signage"]["reason"])
        self.assertEqual(handed["Jessop Signage"]["rounds"], "4")

    def test_a_price_that_is_not_a_number_is_listed_in_problems(self):
        self.edit("suppliers.csv", lambda t: t.replace("Pallet wrap roll,18.40", "Pallet wrap roll,eighteen")
                  .replace("30,10,low,orders@corvidprint", "30,10,vital,orders@corvidprint")
                  .replace("hello@eastlake.example.com", "call us")
                  + "Penrose Pallets,Timber pallet,9.10,26000,45,9,medium,yard@penrose.example.com\n")
        agreed, handed, last = self.results()
        problems = open(os.path.join(self.out, "problems.txt"), encoding="utf-8").read()
        self.assertIn("suppliers.csv row 2 (Alder & Finch Packaging): current_price 'eighteen' is not a number", problems)
        self.assertIn("importance 'vital' is not low, medium or high", problems)
        self.assertIn("'call us' is not an email address", problems)
        self.assertIn("suppliers.csv row 18 (Penrose Pallets): this supplier is listed twice", problems)
        for name in ("Alder & Finch Packaging", "Corvid Print", "Eastlake Lighting"):
            self.assertNotIn(name, agreed)
            self.assertNotIn(name, handed)
        self.assertIn("Penrose Pallets", agreed)
        self.assertIn("Approached 10 suppliers: 6 deals agreed", last)
        self.assertIn("4 skipped, see problems.txt", last)

    def test_changing_the_target_changes_the_outcomes(self):
        base, _, _ = self.results()
        self.policy(target_saving_percent=1)
        easy, _, _ = self.results()
        self.within_limits(easy, target=1.0)
        self.policy(target_saving_percent=6)
        hard, hard_handed, _ = self.results()
        self.within_limits(hard, target=6.0)
        self.assertGreater(len(easy), len(base))                 # asking for less closes more deals ...
        self.assertIn("Ivel Paper", easy)
        self.assertLess(len(hard), len(base))                    # ... asking for more closes fewer
        self.assertIn("6% target", hard_handed["Eastlake Lighting"]["reason"])
        mean = lambda rows: sum(float(a["saving_percent"]) for a in rows.values()) / len(rows)
        self.assertLess(mean(easy), mean(base))                  # and the deals that do close are bigger when the target is higher
        self.assertLess(mean(base), mean(hard))

    def test_one_opening_draft_for_each_supplier_approached(self):
        from email import message_from_bytes
        agreed, handed, _ = self.results()
        names = sorted(os.listdir(os.path.join(self.out, "offers")))
        self.assertEqual(len(names), 13)
        src = self.source()
        to = set()
        for n in names:
            self.assertRegex(n, r"^[a-z0-9-]+\.eml$")
            with open(os.path.join(self.out, "offers", n), "rb") as f:
                m = message_from_bytes(f.read())
            to.add(m["To"])
            self.assertNotIn("\n", m["Subject"])
            self.assertIn("Could you supply at", m.get_payload(decode=True).decode("utf-8"))
        self.assertEqual(to, {s["contact_email"] for s in src.values() if s["importance"] != "high"})
        self.reply("Dunmore Workwear", remove=True)              # nobody to talk to in the demo file: listed, not approached
        agreed, handed, last = self.results()
        self.assertNotIn("Dunmore Workwear", agreed)
        self.assertNotIn("Dunmore Workwear", handed)
        self.assertFalse(os.path.exists(os.path.join(self.out, "offers", "dunmore-workwear.eml")))     # the old draft does not linger
        self.assertIn("Dunmore Workwear: there is no entry for this supplier", open(os.path.join(self.out, "problems.txt"), encoding="utf-8").read())

    def test_numbers_typed_the_way_people_type(self):
        before, _, first = self.results()
        self.edit("suppliers.csv", lambda t: t.replace("Pallet wrap roll,18.40,12000", 'Pallet wrap roll,$18.40,"12,000"'))
        after, _, second = self.results()
        self.assertEqual(first, second)
        self.assertEqual(before["Alder & Finch Packaging"], after["Alder & Finch Packaging"])

    def test_a_broken_policy_ends_with_one_plain_sentence(self):
        for bad in ('{"target_saving_percent": 3,', '{"target_saving_percent": "lots"}', '{"target_saving_percent": 3, "max_rounds": 0}', "[]"):
            shutil.rmtree(self.out, ignore_errors=True)
            self.edit("policy.json", lambda t: bad)
            r = self.run_tool()
            self.assertEqual(r.returncode, 1, bad)
            self.assertNotIn("Traceback", r.stdout + r.stderr)
            self.assertEqual(len(r.stdout.strip().splitlines()), 1, bad)
            self.assertIn("policy.json", r.stdout)
            self.assertFalse(os.path.exists(os.path.join(self.out, "agreements.csv")))    # no half-finished results

    def test_text_in_the_supplier_list_can_never_run_as_code(self):
        self.edit("suppliers.csv", lambda t: t.replace("Alder & Finch Packaging", "Alder <script>alert(1)</script> ../../x")
                  .replace("Pallet wrap roll", "<img src=x onerror=alert(2)>"))
        self.edit("supplier-replies.json", lambda t: t.replace("Alder & Finch Packaging", "Alder <script>alert(1)</script> ../../x"))
        r = self.run_tool()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        page = open(os.path.join(self.out, "negotiations.html"), encoding="utf-8").read()
        self.assertNotIn("<script", page.lower())
        self.assertNotIn("<img", page.lower())
        self.assertIn("Alder &lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertTrue(os.path.isfile(os.path.join(self.out, "offers", "alder-script-alert-1-script-x.eml")))
        self.assertEqual(self.outside(), [])

    def test_same_input_gives_the_same_files(self):
        self.run_tool()
        names = ("negotiations.html", "agreements.csv", "handoff.csv", "offers/ivel-paper.eml")
        first = {n: open(os.path.join(self.out, n), "rb").read() for n in names}
        self.run_tool()
        for n, data in first.items():
            self.assertEqual(open(os.path.join(self.out, n), "rb").read(), data, n)

if __name__ == "__main__":
    unittest.main()
