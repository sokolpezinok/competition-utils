import csv
import io
import re
import unicodedata
from xml.etree import ElementTree as ET
import sys
from collections import defaultdict

assert len(sys.argv) >= 2

ET.register_namespace("", "http://www.orienteering.org/datastandard/3.0")
NS = {"iof": "http://www.orienteering.org/datastandard/3.0"}
tree = ET.parse(sys.argv[1])


def normalize(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def is_nereg(club_name):
    return "nereg" in club_name.lower()


def tokenize(s):
    """Split on whitespace and punctuation after normalizing."""
    return [w for w in re.split(r"[\s,.\-/()]+", normalize(s)) if w]


def score_name_vs_description(person_name, description):
    """Fraction of name words that match any token in description.
    Single-letter tokens are treated as initials."""
    name_words = tokenize(person_name)
    desc_words = tokenize(description)
    if not name_words or not desc_words:
        return 0.0

    def word_score(nw):
        if len(nw) < 3:
            return 0.0
        for pw in desc_words:
            if len(pw) >= 3:
                prefix_len = min(4, len(nw), len(pw))
                if nw[:prefix_len] == pw[:prefix_len]:
                    return 1.0  # strong match
        for pw in desc_words:
            if len(pw) == 1 and nw[0] == pw:
                return 0.5  # initial match (half weight — may be a conjunction)
        return 0.0

    return sum(word_score(nw) for nw in name_words) / len(name_words)


def assign_nereg_payments(nereg_entries, nereg_payments):
    """
    Phase 1: 1-to-1 — only when exactly one candidate scores 1.0.
    Phase 2: 1-to-many — when multiple candidates match and their total fee fits the payment.
    Modifies nereg_entries[i]["assigned"] in place.
    """
    # Phase 1: 1-to-1 — only when exactly one entry is a perfect match (score == 1.0)
    for p in nereg_payments:
        scored = [
            (score_name_vs_description(e["name"], p["description"]), e)
            for e in nereg_entries if e["assigned"] == 0
        ]
        perfect = [(s, e) for s, e in scored if s == 1.0]
        if len(perfect) == 1:
            _, e = perfect[0]
            e["assigned"] = min(e["fee"], p["amount"])
            p["matched"] = True

    # Phase 2
    for p in nereg_payments:
        if p["matched"]:
            continue
        candidates = [
            e for e in nereg_entries
            if e["assigned"] == 0 and score_name_vs_description(e["name"], p["description"]) >= 0.3
        ]
        if candidates and sum(e["fee"] for e in candidates) <= p["amount"]:
            for e in candidates:
                e["assigned"] = e["fee"]
            p["matched"] = True


payments = defaultdict(float)
nereg_payments = []

if len(sys.argv) >= 3:
    with open(sys.argv[2], newline="", encoding="utf-8-sig") as f:
        sample = f.read(2048)
        dialect = csv.Sniffer().sniff(sample)
        f.seek(0)
        for row in csv.DictReader(f, dialect=dialect):
            club = row["Názov klubu"]
            amount = float(row["Suma"].rstrip("€"))
            if is_nereg(club):
                nereg_payments.append({"amount": amount, "description": row["Popis"], "matched": False})
            else:
                payments[club] += amount

def entry_time(e):
    el = e.find("iof:EntryTime", NS)
    return el.text if el is not None else ""


def total_fee(person_entry):
    fee_el = person_entry.find("./iof:AssignedFee/iof:Fee/iof:Amount", NS)
    assert fee_el is not None
    total = float(fee_el.text)
    for sr_el in person_entry.findall("./iof:ServiceRequest/iof:AssignedFee/iof:Fee/iof:Amount", NS):
        total += float(sr_el.text)
    return total

entries = sorted(tree.getroot().findall("iof:PersonEntry", NS), key=entry_time)

nereg_entries = []
rows = []

for person_entry in entries:
    org = person_entry.find("iof:Organisation", NS)
    club_id_el = org.find("iof:Id", NS)
    club_id = club_id_el.text if club_id_el is not None else ""
    club_name = org.find("iof:Name", NS).text

    entry_id_el = person_entry.find("iof:Id", NS)
    entry_id = entry_id_el.text if entry_id_el is not None else ""

    raw_time = entry_time(person_entry)
    if raw_time:
        y, m, d = raw_time[:10].split("-")
        date_str = f"{d}.{m}.{y}"
    else:
        date_str = ""

    fee = total_fee(person_entry)

    person_name_el = person_entry.find("iof:Person/iof:Name", NS)
    given = person_name_el.find("iof:Given", NS).text if person_name_el is not None else ""
    family = person_name_el.find("iof:Family", NS).text if person_name_el is not None else ""
    full_name = f"{given} {family}".strip()

    if is_nereg(club_name):
        entry_record = {"id": entry_id, "name": full_name, "fee": fee, "assigned": 0.0}
        nereg_entries.append(entry_record)
        rows.append((entry_record, person_entry, [club_id, club_name, entry_id, date_str, None, full_name]))
    else:
        club_total = payments.get(club_name, 0.0)
        available = min(club_total, fee)
        payments[club_name] -= available
        rows.append((None, person_entry, [club_id, club_name, entry_id, date_str, f"{available:.2f}€", full_name]))

assign_nereg_payments(nereg_entries, nereg_payments)

stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8-sig", newline="")
writer = csv.writer(stdout, delimiter="\t")
writer.writerow(["ID klubu", "Názov klubu", "ID platby", "Dátum", "Suma", "Popis"])

club_fee_totals = defaultdict(float)   # club_name -> sum of all entry fees
club_paid_totals = defaultdict(float)  # club_name -> sum of covered amounts
nereg_owed = []                        # (name, fee, assigned) for nereg individuals

for entry_record, person_entry, row in rows:
    club_name = row[1]
    if entry_record is not None:
        available = entry_record["assigned"]
        fee = entry_record["fee"]
        row[4] = f"{available:.2f}€"
        class_el = person_entry.find("./iof:Class/iof:Name", NS)
        class_name = class_el.text if class_el is not None else ""
        nereg_owed.append((row[5], fee, available, class_name))
    else:
        available = float(row[4].rstrip("€"))
        fee = total_fee(person_entry)
        club_fee_totals[club_name] += fee
        club_paid_totals[club_name] += available
    fee_entry = person_entry.find("./iof:AssignedFee", NS)
    assert fee_entry is not None
    paid = ET.SubElement(fee_entry, "PaidAmount", {"currency": "EUR"})
    paid.text = str(available)
    writer.writerow(row)

unmatched_clubs = [(club, rem) for club, rem in payments.items() if rem > 0.001]
unmatched_nereg = [p for p in nereg_payments if not p["matched"]]

if unmatched_clubs or unmatched_nereg:
    writer.writerow([])
    writer.writerow(["", "Unmatched payments", "", "", "", ""])
    for club, remaining in unmatched_clubs:
        writer.writerow(["", club, "", "", f"{remaining:.2f}€", ""])
    for p in unmatched_nereg:
        writer.writerow(["", "nereg", "", "", f"{p['amount']:.2f}€", p["description"]])

writer.writerow([])
writer.writerow(["", "Still to pay", "", "", "", ""])
for club_name in sorted(club_fee_totals):
    owed = club_fee_totals[club_name] - club_paid_totals[club_name]
    if owed > 0.001:
        writer.writerow(["", club_name, "", "", f"{owed:.2f}€", ""])
for name, fee, assigned, class_name in nereg_owed:
    owed = fee - assigned
    if owed > 0.001:
        description = f"{name} - {class_name}" if class_name else name
        writer.writerow(["", "nereg", "", "", f"{owed:.2f}€", description])

if len(sys.argv) >= 4:
    ET.indent(tree)
    tree.write(sys.argv[3], encoding="UTF-8", xml_declaration=True)
