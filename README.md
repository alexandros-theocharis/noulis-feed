# Noulis → ChatGPT Business Hub + Google Merchant: αυτόματα καθημερινά feeds

Μετατρέπει τα δύο live XML του noulis.gr σε feeds για το ChatGPT Business Hub και το Google Merchant Center και τα δημοσιεύει καθημερινά σε σταθερά URLs — χωρίς server εταιρείας και χωρίς manual uploads.

- **BestPrice XML** (`https://noulis.gr/feeder/bestprice.xml`): τιμή, διαθεσιμότητα, εικόνες, τίτλος, brand, κατηγορία, SKU, MPN, EAN.
- **Skroutz XML** (`https://noulis.gr/feeder/skroutz.xml`): **μόνο** description. Το `price_with_vat` δεν χρησιμοποιείται ποτέ.
- Join σε URL προϊόντος, μετά σε MPN. Έξοδοι από τις ίδιες γραμμές:
  - `chatgpt-products.jsonl.gz` (JSON Lines, UTF-8, gzip) για το ChatGPT Business Hub.
  - `google-merchant.tsv` (tab-delimited) για το Google Merchant Center — η Google **δεν** δέχεται JSON feeds, δέχεται XML ή delimited text με scheduled fetch από URL.
  - `report.json` με μετρήσεις και για τα δύο.

Σημειώσεις Google feed: το `mpn` του BestPrice επαναλαμβάνει το SKU και δεν είναι πραγματικός κωδικός κατασκευαστή, οπότε δεν αποστέλλεται ως `[mpn]`· `identifier_exists=yes` μόνο όταν υπάρχει έγκυρο GTIN (checksum). Η αντιστοίχιση `google_product_category` καλύπτει τις κύριες κατηγορίες με επαληθευμένα taxonomy IDs· οι υπόλοιπες αφήνονται κενές για αυτόματη ταξινόμηση της Google.

## Στήσιμο (μία φορά)

1. Δημιούργησε **public** repo στο GitHub (π.χ. `noulis-chatgpt-feed`) και ανέβασε τα αρχεία αυτού του πακέτου:
   - `xml_to_openai_feed.py`
   - `.github/workflows/daily-feed.yml`
   - `README.md`
2. Settings → Pages → Build and deployment → Source: **GitHub Actions**.
3. Actions → «Daily ChatGPT feed» → **Run workflow** για το πρώτο τρέξιμο.
4. Το feed δημοσιεύεται στο `https://<username>.github.io/<repo>/chatgpt-products.jsonl.gz`.
5. Στο ChatGPT Business Hub: Products → μέθοδος παράδοσης **hosted URL** → βάλε το παραπάνω URL, χώρες Ελλάδα (GR), νόμισμα EUR.
6. Στο Google Merchant Center: Products → Manage product sources → πηγή τύπου **File (URL)** με URL `https://<username>.github.io/<repo>/google-merchant.tsv`, χώρα Greece, γλώσσα Greek, scheduled fetch καθημερινά. Το παλιό BestPrice XML **δεν** είναι Google format και συνεισφέρει 0 προϊόντα — αντικατάστησέ το.

## Πώς τρέχει

- Καθημερινά 04:00 UTC (06:00/07:00 ώρα Ελλάδας, μετά την παραγωγή XML ~05:30) και χειροκίνητα από το Actions tab.
- Πριν τη μετατροπή κατεβάζει το τρέχον δημοσιευμένο αρχείο: αν οι έγκυρες γραμμές πέσουν >20%, το τρέξιμο αποτυγχάνει και το παλιό αρχείο μένει live (safety).
- Μετά τη μετατροπή γίνεται πλήρης έλεγχος schema σε **κάθε** γραμμή (μορφή τιμής EUR, availability, GR geo, διπλοεγγραφές, όρια τίτλου/description): αν κάτι αποτύχει, το τρέξιμο σταματά και το παλιό αρχείο μένει live.
- Το `report.json` ανεβαίνει ως workflow artifact (30 ημέρες), δεν δημοσιεύεται.
- Ένα μικρό καθημερινό commit κρατά το repo ενεργό, ώστε το GitHub να μην απενεργοποιήσει το schedule μετά από 60 ημέρες αδράνειας. Επειδή αυτό δεν είναι επίσημα τεκμηριωμένο ότι πάντα μηδενίζει τον μετρητή, συνιστάται εξωτερικός έλεγχος φρεσκάδας του URL (π.χ. ειδοποίηση αν το αρχείο δεν ανανεωθεί για >48 ώρες) — το Muse μπορεί να τον αναλάβει μόλις υπάρξει το repo URL.
- Ενεργοποίησε τις ειδοποιήσεις Actions στο GitHub (Settings → Notifications) για να μαθαίνεις αμέσως αν ένα τρέξιμο αποτύχει.

## Κόστος

Δωρεάν: public repo → απεριόριστα Actions λεπτά και δωρεάν GitHub Pages με HTTPS. Δεν χρειάζονται secrets· τα XML είναι δημόσια και ο κατάλογος είναι δημόσια δεδομένα του site.

## Ασφάλεια

- **Κανένα secret στο repo:** το script διαβάζει μόνο δημόσια URLs. Δεν υπάρχουν κωδικοί, tokens ή δεδομένα πελατών.
- **Δημόσια δεδομένα μόνο:** προϊόντα και τιμές που ήδη εμφανίζονται στο noulis.gr. Το `report.json` περιέχει μόνο μετρήσεις.
- **Ελάχιστα δικαιώματα:** το workflow δηλώνει ρητά `permissions` (contents/pages/id-token) και το token του GitHub είναι προσωρινό, μόνο για αυτό το repo και μόνο για τη διάρκεια του τρεξίματος.
- **Pinned actions:** όλες οι επίσημες actions της GitHub είναι κλειδωμένες σε συγκεκριμένα commit SHA, ώστε μια αλλαγή upstream να μην αλλάζει σιωπηρά τι τρέχει.
- **Ακεραιότητα feed:** HTTPS παντού, αυστηρό validation κάθε γραμμής, safety >20% που κρατάει το προηγούμενο αρχείο live αν κάτι σπάσει.
- **Λογαριασμός:** ενεργοποίησε 2FA/passkey στο GitHub· είναι το μόνο πραγματικό «κλειδί» του στησίματος. Το GitHub προσφέρει επίσης secret scanning με push protection και Dependabot alerts δωρεάν σε public repos.

## Τοπικό τρέξιμο (προαιρετικό)

```bash
python3 xml_to_openai_feed.py https://noulis.gr/feeder/bestprice.xml --description-feed https://noulis.gr/feeder/skroutz.xml --seller-name "Noulis" -o chatgpt-products.jsonl.gz --google-output google-merchant.tsv --report report.json
```

Μόνο standard library Python 3.
