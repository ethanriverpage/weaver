# Contact Formats: Apple, Google and Exchange

This document outlines the proprietary vCard extensions and data structures used by Apple (iOS/macOS), Google (Android/Contacts), and Microsoft (Exchange/Outlook).

## 1. Apple (iOS/macOS) vCard Extensions
Apple uses a "grouping" syntax (e.g., `item1.ADR`, `item1.X-ABLabel`) to associate custom labels with standard fields.

### Core Proprietary Fields
| Field | Description | Example Usage |
| :--- | :--- | :--- |
| `X-ABLabel` | Primary way Apple handles custom labels for phones, emails, and addresses. | `item1.X-ABLabel:CustomLabel` |
| `X-ADDRESSING-GRAMMAR` | Defines regional address formatting rules (e.g., which fields are required). | `X-ADDRESSING-GRAMMAR:JP` |
| `X-ABShowAs` | Defines if the contact is a person or a company. | `X-ABShowAs:COMPANY` |
| `X-ABAlternateBirthday` | Used for lunar or non-Gregorian birthdays. | `X-ABAlternateBirthday:;1990;10;21;;;` |
| `X-ABRelatedNames` | Apple's way of storing "Related People" (Assistant, Brother, etc.). | `X-ABRelatedNames;type=WORK:John Smith` |
| `X-PHONETIC-FIRST-NAME` | Phonetic representation of the first/given name. | `X-PHONETIC-FIRST-NAME:Dohn` |
| `X-PHONETIC-LAST-NAME` | Phonetic representation of the last/family name. | `X-PHONETIC-LAST-NAME:Smyth` |
| `X-ABADR` | Regional country code for an address. | `item1.X-ABADR:us` |
| `X-APPLE-OMIT-YEAR` | Flag for birthdays where the year is hidden. | `X-APPLE-OMIT-YEAR:1` |

### Apple Grouping Pattern
Apple groups properties to link a custom label to a specific value:
```vcard
item1.EMAIL;type=INTERNET:ada@example.com
item1.X-ABLabel:Personal Work
```

---

## 2. Google Contacts (Android/Web) vCard Extensions
Google often relies on specific `X-` headers for Android-specific data and legacy IM services.

### Core Proprietary Fields
| Field | Description | Example Usage |
| :--- | :--- | :--- |
| `X-PHONETIC-FIRST-NAME` | Similar to Apple, used for sorting. | `X-PHONETIC-FIRST-NAME:Ayda` |
| `X-GOOGLE-TALK` | Handle for Google Talk/Hangouts/Chat. | `X-GOOGLE-TALK:user@gmail.com` |
| `X-ANDROID-CUSTOM` | A catch-all for Android data like custom ringtones or SIP handles. | `X-ANDROID-CUSTOM:vnd.android.cursor.item/sip_address;...` |
| `X-SKYPE-PSTN` | Skype-specific phone markers. | `X-SKYPE-PSTN:+123456789` |
| `X-ICQ` / `X-JABBER` | Legacy IM field support. | `X-ICQ:123456` |

---

## 3. Microsoft Exchange / Outlook Extensions
Exchange uses a sprawling set of `X-MS-` fields, often mapping directly to MAPI properties.

### Core Proprietary Fields
| Field | Description | Example Usage |
| :--- | :--- | :--- |
| `X-MS-CARDPICTURE` | Base64 encoded binary of the contact photo. | `X-MS-CARDPICTURE;TYPE=PNG;ENCODING=B:[DATA]` |
| `X-MS-TEL-ASSISTANT` | Specific field for an assistant's phone number. | `X-MS-TEL-ASSISTANT:555-1234` |
| `X-MS-IM-ADDRESS` | Stores IM handles for Skype for Business/Teams. | `X-MS-IM-ADDRESS:ada@example.com` |
| `X-MS-OLK-WIPPROPS` | Internal Outlook metadata (Work In Progress properties). | `X-MS-OLK-WIPPROPS:1` |
| `X-MS-SIGNATURE` | Stores digital signature certificates. | `X-MS-SIGNATURE;...` |

---

## 4. Key Schema Differences

### Custom Label Support
*   **Apple**: Uses `itemN.X-ABLabel` to tag standard fields.
*   **Google**: Usually maps custom labels to the `TYPE` parameter (e.g., `TEL;TYPE=CustomLabel`).
*   **Exchange**: Uses dedicated fields (e.g., `X-MS-TEL-ASSISTANT`) rather than tagging generic ones.

### Phonetics
*   Both Apple and Google use `X-PHONETIC-FIRST-NAME`, but Apple often adds `X-PHONETIC-MIDDLE-NAME` and `X-PHONETIC-LAST-NAME` more consistently in exports.

### Dates
*   **Apple**: Uses `X-ABAlternateBirthday` for non-Gregorian dates.
*   **Exchange**: Uses `X-MS-ANNIVERSARY` for dates separate from `BDAY`.
