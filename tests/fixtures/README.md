# Test fixtures

Everything here is **synthetic**. The people, companies, addresses and phone numbers are fictional: `.example` domains, `555-01xx` and Ofcom drama numbers.

**Never commit a real contact export here.** `.gitignore` excludes `*.vcf` and `*.csv` across the repo and re-includes them only under `tests/fixtures/`. Keep real exports outside the repo, or in `data/`, which is also ignored.

| File | Shape | Exercises |
|---|---|---|
| `apple/avery-halloway.vcf` | iOS 18 vCard 3.0, CRLF, folded at 75 octets | `itemN` grouping + `X-ABLabel` (custom and `_$!<…>!$_` built-ins), middle-name-as-related-name hack, phonetics, 3 emails / 3 phones / 3 addresses with `X-ABADR`, `BDAY;X-APPLE-OMIT-YEAR`, `X-ABDATE`, alternate birthday, `X-SOCIALPROFILE`, `IMPP`, `X-ADDRESSING-GRAMMAR`, escaped `NOTE`, `CATEGORIES`, `UID` / `X-ABUID`, unknown `X-*`, base64 `PHOTO` |
| `google/legacy-export.csv` | Google Contacts "Google CSV" (legacy headers) | 4 email slots, labels with `*` prefix, `Group Membership` with `:::`, multi-line address, relations, IM |
| `google/contacts-export.csv` | Google Contacts current export headers | `First Name` / `Phonetic …` / `Labels`, 5 phone slots, ` ::: ` multi-value cells, formatted-only address, events, relations, photo URL, custom field, org-only row |
| `microsoft/contacts.json` | Graph `GET /me/contacts` page | Full contact resource incl. addresses, birthday, spouse/children, yomi fields, etag/changeKey |
