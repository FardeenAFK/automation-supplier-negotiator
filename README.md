# Supplier negotiator

Negotiates the small supplier contracts nobody has time for, inside limits you set, and hands the hard ones to a person.

![The tool running on its sample data](docs/demo.gif)

## Why this is useful

**Who it is for.** Companies with many small suppliers that nobody has time to renegotiate.

**What goes wrong by hand.** Buyers spend their time on the biggest contracts. The hundreds of small ones are never reviewed, because each is too small to be worth weeks of emails, so the business overpays on all of them.

**What changes.** Each small supplier gets an offer inside limits you set, and the tool trades the terms that cost you least, such as faster payment or a longer contract, for a better price. Deals that fit the policy are agreed with a full transcript. Important suppliers and anything outside the limits are handed to a person.

Walmart and Pactum reported in 2023 that their negotiation chatbot closed deals with about 68% of the suppliers it approached, with an average saving of 3%. That figure is theirs, from what they have published, not a promise about your business.

![Three jobs done by hand become outputs made automatically](docs/how-it-works.svg)

## Try it in one minute

```bash
python3 app.py
```

Your browser opens a page with the sample data on the left. Change anything, press **Run the automation**, and the files it makes appear on the right. Nothing leaves your computer.

Or run it in the terminal with `python3 run.py`. It needs Python 3.9 or newer and nothing else. It reads `sample/` and writes to `out/`.

## What you get

- `out/negotiations.html`: one page with the headline numbers (suppliers approached, deals agreed with the percentage, average saving on agreed deals, net annual saving after concessions), a bar chart of the saving per supplier, and a card per supplier with the outcome, the terms agreed and the full message transcript.
- `out/agreements.csv`: every deal agreed in principle, with the old and new price, the new payment days, contract length and volume guarantee, the price saving per year, the cost of the concessions and the net saving.
- `out/handoff.csv`: every supplier that needs a person and why, with the best offer so far and its terms.
- `out/offers/<supplier>.eml`: the opening email draft for each supplier approached. Nothing is sent.
- `out/problems.txt`: only when a row could not be used, for example a price that is not a number, with the reason.

## When the data is messy

- A supplier row with a price that is not a number, an unknown importance, no usable email address, or a supplier listed twice is skipped and listed in `out/problems.txt` with its row number. The other suppliers are still negotiated.
- Numbers typed as `$18.40` or `12,000` are read correctly.
- A supplier with no entry in `supplier-replies.json` is not approached and is listed in `out/problems.txt`.
- A broken `policy.json` ends the run with one plain sentence, and no half-finished results are written.
- A supplier that cannot go below today's price is handed to a person, never signed up to a worse deal; no agreement goes past a policy limit or below the target after concessions.
- Supplier and item names are shown as text in the report and made safe for file names; they can never run as code.

## Sending the emails

Emails are saved as drafts (`.eml` files you can open in any mail app). `python3 send.py --dry-run` lists what would be sent. To send from your own mail account, set `SMTP_HOST`, `SMTP_USER`, `SMTP_PASS` and `SMTP_FROM` (see the top of `send.py`) and run `python3 send.py`. Without those, nothing is ever sent.

## Check that it works

```bash
python3 -m unittest discover tests
```

## To use it for real

Replace `sample/suppliers.csv` with your own supplier list and set your limits in `sample/policy.json`: the target saving, the most you may concede on each lever, what each lever costs you, and the number of rounds. In this demo the suppliers' side comes from `sample/supplier-replies.json`; live, that file is replaced by the real replies from each supplier. A person signs every agreement before anything changes.

## Where the idea comes from

This is my own working build of the kind of automation Walmart described publicly with the company Pactum, where a chatbot negotiated contracts with suppliers of equipment; they reported in 2023 that it closed deals with about 68% of suppliers approached, with an average saving of 3%. [Read their announcement](https://www.businesswire.com/news/home/20230111005148/en).

I did not build their system and have not worked with them. The sample data here is made up, and in this demo the suppliers' replies are simulated.

More automations: [afk-automations](https://github.com/FardeenAFK/afk-automations)
