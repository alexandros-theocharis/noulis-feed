#!/usr/bin/env python3
"""Convert Noulis BestPrice + Skroutz XML feeds into a ChatGPT Business Hub
product feed (.jsonl.gz), following developers.openai.com/commerce specs.
Optionally also writes a Google Merchant Center feed (tab-delimited .tsv)
and a Meta catalog feed (tab-delimited .tsv) from the same merged rows:
neither Google nor Meta accepts JSON, so the same catalog is emitted in
each channel's text-feed format. The Meta feed's id is the shop SKU, which
is exactly what the Meta Pixel sends as content_ids, so catalog items match
website events for Advantage+ catalog ads.

Merge rule: price / availability / images / title / brand / category come
ONLY from BestPrice. Description comes ONLY from Skroutz (its price_with_vat
is never used). Join on product URL first, then on MPN.

Standard library only. Usage (one line):
python xml_to_openai_feed.py https://noulis.gr/feeder/bestprice.xml --description-feed https://noulis.gr/feeder/skroutz.xml --seller-name "Noulis" -o chatgpt-products.jsonl.gz --google-output google-merchant.tsv --report report.json
"""

import argparse
import gzip
import html
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

VALID_AVAILABILITY = {"in_stock", "out_of_stock", "pre_order", "backorder", "unknown"}


def load_xml(source):
    if source.startswith(("http://", "https://")):
        req = urllib.request.Request(source, headers={"User-Agent": "noulis-feed-converter/1.0"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = resp.read()
    else:
        with open(source, "rb") as fh:
            data = fh.read()
    return ET.fromstring(data)


def text(elem, tag):
    val = elem.findtext(tag)
    return val.strip() if val else ""


def clean_description(raw, cap=5000):
    if not raw:
        return ""
    no_tags = re.sub(r"<[^>]+>", " ", raw)
    plain = html.unescape(no_tags)
    plain = re.sub(r"\s+", " ", plain).strip()
    if len(plain) > cap:
        plain = plain[:cap].rsplit(" ", 1)[0].strip()
    return plain


def cap_title(title, cap=150):
    title = re.sub(r"\s+", " ", title).strip()
    if len(title) <= cap:
        return title, False
    return title[:cap].rsplit(" ", 1)[0].strip(), True


def map_availability(greek_text, stock):
    t = greek_text.lower()
    if "εξαντλήθηκε" in t or "μη διαθέσιμο" in t:
        return "out_of_stock"
    # pre-order must be checked before backorder: "προπαραγγελία"
    # contains "παραγγελία" as a substring.
    if "προπαραγγελία" in t or "προ-παραγγελία" in t or "προ παραγγελία" in t:
        return "pre_order"
    if "κατόπιν παραγγελίας" in t or "παραγγελία" in t:
        return "backorder"
    if "διαθέσιμο" in t:
        return "in_stock"
    if stock.upper() == "Y":
        return "in_stock"
    if stock.upper() == "N":
        return "out_of_stock"
    return ""


def format_price(raw, currency):
    try:
        value = Decimal(raw.replace(",", "."))
    except (InvalidOperation, AttributeError):
        return ""
    if value <= 0:
        return ""
    return f"{value:.2f} {currency}"


def valid_gtin(code):
    code = re.sub(r"\D", "", code or "")
    if len(code) not in (8, 12, 13, 14):
        return ""
    digits = [int(d) for d in code]
    check = digits[-1]
    total = 0
    for i, d in enumerate(reversed(digits[:-1])):
        total += d * (3 if i % 2 == 0 else 1)
    if (10 - (total % 10)) % 10 != check:
        return ""
    return code


def norm_key(value):
    return re.sub(r"\s+", " ", (value or "")).strip().casefold()


# Google product taxonomy ids (verified against Google's taxonomy-with-ids
# list). Only confident mappings are emitted; anything else is left empty
# and Google auto-classifies it.
def google_category(category, title):
    # casefold() turns final sigma ς into σ, so normalize both sides to σ.
    cat = norm_key(category).replace("ς", "σ")
    ttl = norm_key(title).replace("ς", "σ")
    if "3d" in cat:
        return "499682"  # 3D Printer Accessories
    if "χαρτι" in cat or "χαρτιά" in cat:
        return "956"  # Paper Products
    if "αξεσουάρ εκτυπωτών" in cat:
        return "502990"  # Printer, Copier & Fax Machine Accessories
    if "αναλώσιμα εκτυπωτών" in cat:
        if "drum" in ttl or "τύμπαν" in ttl:
            return "5259"  # Printer Drums & Drum Kits
        return "356"  # Toner & Inkjet Cartridges
    if "scanners" in cat:
        return "306"  # Scanners
    if "εκτυπωτέσ - πολυμηχανήματα" in cat:
        return "500106"  # Printers, Copiers & Fax Machines
    if "ταμειακέσ μηχανέσ" in cat:
        return "543647"  # Cash Registers
    if "kiosk" in cat:
        return "543648"  # POS Terminals
    if "ταμειακ" in cat:
        return "505824"  # Cash Registers & POS Terminals
    if "τηλεφων" in cat:
        return "270"  # Telephony
    if "δικτυακά" in cat:
        return "342"  # Networking
    if "επεξεργασίας τροφίμων" in cat or "food machinery" in cat:
        return "135"  # Food Service
    if "barcode" in ttl:
        return "139"  # Barcode Scanners
    if "scanner" in ttl or "σαρωτή" in ttl:
        return "306"  # Scanners
    return ""


GOOGLE_AVAILABILITY = {
    "in_stock": "in_stock",
    "out_of_stock": "out_of_stock",
    "pre_order": "preorder",
    "backorder": "backorder",
}

# Promotional phrases Google forbids in descriptions/titles.
PROMO_PATTERNS = [
    r"δωρεάν\s+αποστολ\w*",
    r"δωρεάν\s+μεταφορικ\w*",
    r"free\s+shipping",
    r"skroutz",
    r"bestprice",
]


def strip_promo(text):
    cleaned = text
    hits = 0
    for pattern in PROMO_PATTERNS:
        cleaned, n = re.subn(pattern, " ", cleaned, flags=re.IGNORECASE)
        hits += n
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned, hits


def tsv_cell(value):
    return re.sub(r"[\t\r\n]+", " ", str(value or "")).strip()


def google_row(row):
    mpn = row.get("mpn", "")
    # BestPrice "mpn" currently just repeats the shop SKU, which is not a
    # manufacturer part number. Sending it as [mpn] would give Google wrong
    # identifiers, so only a real, distinct MPN is emitted.
    real_mpn = mpn if mpn and mpn != row["item_id"] else ""
    gtin = row.get("gtin", "")
    description, promo_hits = strip_promo(row["description"])
    title, title_hits = strip_promo(row["title"])
    cells = {
        "id": row["item_id"],
        "title": title,
        "description": description,
        "link": row["url"],
        "image_link": row["image_url"],
        "additional_image_link": ",".join(row.get("additional_image_urls", [])[:10]),
        "availability": GOOGLE_AVAILABILITY[row["availability"]],
        "price": row["price"],
        "brand": row["brand"],
        "gtin": gtin,
        "mpn": real_mpn,
        "identifier_exists": "yes" if (gtin or real_mpn) else "no",
        "condition": "new",
        "product_type": row.get("category", ""),
        "google_product_category": google_category(row.get("category", ""), row["title"]),
    }
    return cells, promo_hits + title_hits


GOOGLE_COLUMNS = [
    "id", "title", "description", "link", "image_link",
    "additional_image_link", "availability", "price", "brand", "gtin",
    "mpn", "identifier_exists", "condition", "product_type",
    "google_product_category",
]

# Meta catalog availability values use spaces ("in stock"), unlike Google's
# underscores. "available for order" is Meta's value for items that can be
# ordered but are not currently in stock, which matches our backorder rows.
META_AVAILABILITY = {
    "in_stock": "in stock",
    "out_of_stock": "out of stock",
    "pre_order": "preorder",
    "backorder": "available for order",
}


def meta_description(description):
    # Meta descriptions are plain text: a "<" before a number (e.g. "<60g")
    # is a math symbol in our data, not HTML, but Meta may read it as
    # markup. Spell it out. Meta also rejects all-capital descriptions;
    # 64 of ours are title copies in capitals, so sentence-case those.
    description = re.sub(r"<\s*(?=\d)", "κάτω από ", description)
    letters = [c for c in description if c.isalpha()]
    if len(letters) >= 20 and sum(1 for c in letters if c.isupper()) / len(letters) > 0.9:
        description = description[:1].upper() + description[1:].lower()
    return description


def meta_row(row):
    mpn = row.get("mpn", "")
    # Same identifier rule as Google: BestPrice "mpn" repeats the shop SKU,
    # so only a real, distinct MPN is emitted.
    real_mpn = mpn if mpn and mpn != row["item_id"] else ""
    description, promo_hits = strip_promo(row["description"])
    description = meta_description(description)
    title, title_hits = strip_promo(row["title"])
    cells = {
        "id": row["item_id"],
        "title": title,
        "description": description,
        "availability": META_AVAILABILITY[row["availability"]],
        "condition": "new",
        "price": row["price"],
        "link": row["url"],
        "image_link": row["image_url"],
        "brand": row["brand"],
        "additional_image_link": ",".join(row.get("additional_image_urls", [])[:10]),
        "gtin": row.get("gtin", ""),
        "mpn": real_mpn,
        "google_product_category": google_category(row.get("category", ""), row["title"]),
        "product_type": row.get("category", ""),
    }
    return cells, promo_hits + title_hits


META_COLUMNS = [
    "id", "title", "description", "availability", "condition", "price",
    "link", "image_link", "brand", "additional_image_link", "gtin", "mpn",
    "google_product_category", "product_type",
]


def count_existing_tsv_rows(path):
    if not os.path.exists(path):
        return None
    try:
        with open(path, "rt", encoding="utf-8") as fh:
            lines = [line for line in fh if line.strip()]
        return max(len(lines) - 1, 0)
    except OSError:
        return None


def count_existing_rows(path):
    if not os.path.exists(path):
        return None
    try:
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8") as fh:
            return sum(1 for line in fh if line.strip())
    except OSError:
        return None


def main():
    parser = argparse.ArgumentParser(description="BestPrice+Skroutz XML -> ChatGPT Business Hub feed")
    parser.add_argument("feed", help="BestPrice XML URL or path (primary feed)")
    parser.add_argument("--description-feed", required=True, help="Skroutz XML URL or path (descriptions only)")
    parser.add_argument("--seller-name", required=True)
    parser.add_argument("-o", "--output", default="chatgpt-products.jsonl.gz")
    parser.add_argument("--google-output", default="",
                        help="Optional Google Merchant Center TSV output path")
    parser.add_argument("--meta-output", default="",
                        help="Optional Meta catalog TSV output path")
    parser.add_argument("--report", default="report.json")
    parser.add_argument("--currency", default="EUR")
    parser.add_argument("--target-country", default="GR")
    parser.add_argument("--store-country", default="GR")
    parser.add_argument("--max-drop-ratio", type=float, default=0.20,
                        help="Refuse to replace existing output if valid rows drop by more than this ratio")
    args = parser.parse_args()

    bp_root = load_xml(args.feed)
    bp_products = bp_root.findall(".//products/product") or bp_root.findall(".//product")

    sk_root = load_xml(args.description_feed)
    sk_products = sk_root.findall(".//products/product") or sk_root.findall(".//product")

    desc_by_url = {}
    desc_by_mpn = {}
    sk_html = 0
    sk_skroutz_mentions = 0
    for p in sk_products:
        raw_desc = p.findtext("description") or ""
        if re.search(r"<[^>]+>", raw_desc):
            sk_html += 1
        if "skroutz" in raw_desc.lower():
            sk_skroutz_mentions += 1
        desc = clean_description(raw_desc)
        if not desc:
            continue
        link = text(p, "link")
        if link:
            desc_by_url.setdefault(link, desc)
        mpn = text(p, "mpn")
        if mpn:
            desc_by_mpn.setdefault(norm_key(mpn), desc)

    rows = []
    seen_ids = set()
    drop_reasons = Counter()
    availability_counts = Counter()
    matched_url = matched_mpn = unmatched = 0
    gtin_valid = gtin_invalid = 0
    title_truncated = 0
    desc_equals_title = 0
    dropped_rows = 0

    for p in bp_products:
        item_id = text(p, "productId")
        title, was_truncated = cap_title(text(p, "title"))
        url = text(p, "productURL")
        image = text(p, "image")
        brand = text(p, "brand")
        mpn = text(p, "mpn")
        price = format_price(text(p, "price"), args.currency)
        availability = map_availability(text(p, "availability"), text(p, "stock"))

        description = ""
        if url and url in desc_by_url:
            description = desc_by_url[url]
            matched_url += 1
        elif mpn and norm_key(mpn) in desc_by_mpn:
            description = desc_by_mpn[norm_key(mpn)]
            matched_mpn += 1
        else:
            unmatched += 1

        reasons = []
        if not item_id:
            reasons.append("missing_item_id")
        elif item_id in seen_ids:
            reasons.append("duplicate_item_id")
        if not title:
            reasons.append("missing_title")
        if not description:
            reasons.append("missing_description")
        if not url.startswith(("http://", "https://")):
            reasons.append("missing_url")
        if not brand:
            reasons.append("missing_brand")
        if not image.startswith(("http://", "https://")):
            reasons.append("missing_image")
        if availability not in VALID_AVAILABILITY or availability == "unknown":
            reasons.append("invalid_availability")
        if not price:
            reasons.append("invalid_price")

        if reasons:
            dropped_rows += 1
            drop_reasons.update(reasons)
            continue

        seen_ids.add(item_id)
        if was_truncated:
            title_truncated += 1
        availability_counts[availability] += 1
        if norm_key(description) == norm_key(text(p, "title")):
            desc_equals_title += 1

        row = {
            "item_id": item_id,
            "title": title,
            "description": description,
            "url": url,
            "brand": brand,
            "seller_name": args.seller_name,
            "image_url": image,
            "availability": availability,
            "price": price,
            "target_countries": [args.target_country],
            "store_country": args.store_country,
        }

        extra_images = [text(p, "additional_image")] if False else [
            (el.text or "").strip() for el in p.findall("additional_image")
            if (el.text or "").strip().startswith(("http://", "https://"))
        ]
        if extra_images:
            row["additional_image_urls"] = extra_images
        category = text(p, "category_name")
        if category:
            row["category"] = category
        if mpn:
            row["mpn"] = mpn
        ean_raw = text(p, "ean")
        if ean_raw:
            gtin = valid_gtin(ean_raw)
            if gtin:
                row["gtin"] = gtin
                gtin_valid += 1
            else:
                gtin_invalid += 1

        rows.append(row)

    previous_rows = count_existing_rows(args.output)
    safety_triggered = False
    if previous_rows and len(rows) < previous_rows * (1 - args.max_drop_ratio):
        safety_triggered = True
        out_path = args.output + ".new"
    else:
        out_path = args.output

    opener = gzip.open if out_path.endswith(".gz") else open
    with opener(out_path, "wt", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    google_report = None
    if args.google_output:
        g_previous = count_existing_tsv_rows(args.google_output)
        g_safety = bool(g_previous and len(rows) < g_previous * (1 - args.max_drop_ratio))
        g_path = args.google_output + ".new" if g_safety else args.google_output
        promo_stripped = 0
        with_identifier = 0
        with_category = 0
        with open(g_path, "wt", encoding="utf-8", newline="") as fh:
            fh.write("\t".join(GOOGLE_COLUMNS) + "\n")
            for row in rows:
                cells, hits = google_row(row)
                promo_stripped += hits
                if cells["identifier_exists"] == "yes":
                    with_identifier += 1
                if cells["google_product_category"]:
                    with_category += 1
                fh.write("\t".join(tsv_cell(cells[col]) for col in GOOGLE_COLUMNS) + "\n")
        google_report = {
            "google_output_file": g_path,
            "google_output_bytes": os.path.getsize(g_path),
            "google_previous_rows": g_previous,
            "google_safety_triggered": g_safety,
            "google_rows_with_identifier": with_identifier,
            "google_rows_with_category": with_category,
            "google_promo_phrases_stripped": promo_stripped,
        }
        if g_safety:
            safety_triggered = True

    meta_report = None
    if args.meta_output:
        m_previous = count_existing_tsv_rows(args.meta_output)
        m_safety = bool(m_previous and len(rows) < m_previous * (1 - args.max_drop_ratio))
        m_path = args.meta_output + ".new" if m_safety else args.meta_output
        m_promo_stripped = 0
        m_with_gtin = 0
        m_availability = Counter()
        with open(m_path, "wt", encoding="utf-8", newline="") as fh:
            fh.write("\t".join(META_COLUMNS) + "\n")
            for row in rows:
                cells, hits = meta_row(row)
                m_promo_stripped += hits
                if cells["gtin"]:
                    m_with_gtin += 1
                m_availability[cells["availability"]] += 1
                fh.write("\t".join(tsv_cell(cells[col]) for col in META_COLUMNS) + "\n")
        meta_report = {
            "meta_output_file": m_path,
            "meta_output_bytes": os.path.getsize(m_path),
            "meta_previous_rows": m_previous,
            "meta_safety_triggered": m_safety,
            "meta_rows_with_gtin": m_with_gtin,
            "meta_availability_counts": dict(m_availability),
            "meta_promo_phrases_stripped": m_promo_stripped,
        }
        if m_safety:
            safety_triggered = True

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "bestprice_products": len(bp_products),
        "skroutz_products": len(sk_products),
        "skroutz_descriptions_with_html": sk_html,
        "skroutz_descriptions_mentioning_skroutz": sk_skroutz_mentions,
        "description_matched_by_url": matched_url,
        "description_matched_by_mpn": matched_mpn,
        "description_unmatched": unmatched,
        "valid_rows": len(rows),
        "dropped_rows": dropped_rows,
        "drop_reasons": dict(drop_reasons),
        "availability_counts": dict(availability_counts),
        "gtin_valid": gtin_valid,
        "gtin_invalid_omitted": gtin_invalid,
        "titles_truncated_to_150": title_truncated,
        "description_equals_title": desc_equals_title,
        "description_equals_title_share": round(desc_equals_title / len(rows), 4) if rows else 0,
        "previous_output_rows": previous_rows,
        "safety_triggered": safety_triggered,
        "output_file": out_path,
        "output_bytes": os.path.getsize(out_path),
    }
    if google_report:
        report.update(google_report)
    if meta_report:
        report.update(meta_report)
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if safety_triggered:
        print(f"SAFETY: rows dropped >{args.max_drop_ratio:.0%} vs previous output; "
              f"wrote {out_path} instead of replacing {args.output}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
