"""Does iCloud keep unknown X-WEAVER-* vCard lines?

Writes ONE throwaway contact ("Weaver X-Property Check") to the iCloud address book of a
connected Apple account, reads it back, optionally waits while you edit it on an iPhone or Mac
(Apple's apps rewrite the card when they save it), reads it again, and deletes it. It prints only
property names and whether each survived: no contact data, no credentials.

Run where Weaver runs (it decrypts the stored app-specific password with WEAVER_SECRET_KEY):

    uv run python scripts/icloud_xprop_check.py --yes            # server round trip only
    uv run python scripts/icloud_xprop_check.py --yes --wait     # also an edit on a device

Nothing is written without --yes. If an iCloud sync job runs while the card exists it may import
it; deleting it then opens a deletion review in Weaver, which you can approve.
"""

from __future__ import annotations

import argparse
import sys
from uuid import uuid4

from app.core.config import get_settings
from app.core.container import build_services
from app.schemas.contact import AccountConfig
from app.services.sync.job_types import ICloudJobConfig

# What Weaver writes (app/services/exporters/vcard.py), one line per kind of value.
PROBES = {
    "GENDER (a vCard 4 property in a 3.0 card)": "GENDER:O;Probe gender",
    "X-WEAVER-DECEASED": "X-WEAVER-DECEASED:TRUE",
    "X-WEAVER-HOW-WE-MET": "X-WEAVER-HOW-WE-MET:Probe value\\, with a comma",
    "X-WEAVER-FOOD": "X-WEAVER-FOOD:Probe value",
    "X-WEAVER-PAST-ORG (structured)": "X-WEAVER-PAST-ORG:Probe Co;Probe title;;2001-01;2002-02",
    "X-WEAVER-CUSTOM (structured)": "X-WEAVER-CUSTOM:Probe key;Probe value",
}


def card(uid: str) -> str:
    lines = ["BEGIN:VCARD", "VERSION:3.0", "PRODID:-//Weaver//X-Property Check//EN", f"UID:{uid}", "FN:Weaver X-Property Check", "N:Check;Weaver X-Property;;;", "NOTE:Temporary card from Weaver's property check. Safe to delete.", *PROBES.values(), "END:VCARD"]
    return "\r\n".join(lines) + "\r\n"


def report(label: str, vcard: str | None) -> dict[str, bool]:
    text = (vcard or "").replace("\r\n ", "").replace("\n ", "")
    kept = {name: line.split(":", 1)[0].split(";", 1)[0] in text and line.split(":", 1)[1] in text for name, line in PROBES.items()}
    print(f"\n{label}:")
    for name, ok in kept.items():
        print(f"  {'kept   ' if ok else 'DROPPED'}  {name}")
    return kept


def check(svc, account_id: str | None = None, *, wait=None) -> dict[str, bool] | None:
    """Write the throwaway card, read it back (and again after `wait()`, if given), delete it.
    Returns which probes survived the last read, or None if no single Apple account matches."""
    apple: list[AccountConfig] = [a for a in svc.store.list_accounts() if a.provider == "apple"]
    if account_id:
        apple = [a for a in apple if a.account_id == account_id]
    if len(apple) != 1:
        print(f"Found {len(apple)} matching Apple accounts; pass --account-id.")
        return None
    account, password = svc.icloud_sync.account(apple[0].account_id)
    cfg = ICloudJobConfig(account_id=account.account_id)
    uid = f"weaver-xprop-check-{uuid4()}"
    with svc.icloud_sync.client(cfg, account, password) as client:
        book = client.discover()[0]
        href = book.url.rstrip("/") + f"/{uid}.vcf"
        client.put(href, card(uid), create=True)
        try:
            final = report("After a CardDAV round trip", (client.get(book.url, href) or (None, None))[1])
            if wait is not None:
                wait()
                final = report("After an edit in Apple's Contacts app", (client.get(book.url, href) or (None, None))[1])
        finally:
            client.delete(href)
            print("\nThe throwaway card was deleted.")
    return final


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--yes", action="store_true", help="really write the throwaway card")
    parser.add_argument("--wait", action="store_true", help="pause so you can edit the card on a device, then check again")
    parser.add_argument("--account-id", help="the Apple account (default: the only one)")
    args = parser.parse_args()
    if not args.yes:
        print("Nothing written. Re-run with --yes to create (and then delete) one throwaway iCloud contact.")
        return 2

    def pause() -> None:
        input("\nOpen 'Weaver X-Property Check' in Contacts on an iPhone or Mac, edit something (e.g. add a phone number), save, wait a minute, then press Enter… ")

    final = check(build_services(get_settings()), args.account_id, wait=pause if args.wait else None)
    if final is None:
        return 2
    verdict = "kept" if all(final.values()) else "dropped" if not any(final.values()) else "partly kept"
    print(f"\nResult: iCloud {verdict} the profile-field lines{' after a device edit' if args.wait else ' (server round trip only)'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
