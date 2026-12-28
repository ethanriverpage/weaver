"""Backups in the console and the full Weaver export."""

from __future__ import annotations

import json

from tests.helpers import api_client, import_vcard

CARD = "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:ada\r\nFN:Ada Lovelace\r\nN:Lovelace;Ada;;;\r\nEMAIL:ada@engine.example\r\nEND:VCARD\r\n"


def test_backups_are_listed_newest_first_and_downloadable(app, services, tmp_path):
    client = api_client(app)
    assert client.get("/admin/backups").json() == {"configured": False, "directory": None, "files": []}
    (tmp_path / "weaver-20261220T030000Z.dump").write_bytes(b"PGDMP old")
    (tmp_path / "weaver-20261221T030000Z.dump").write_bytes(b"PGDMP newer")
    (tmp_path / "weaver-20261222T030000Z.dump.partial").write_bytes(b"half")  # still being written
    (tmp_path / "notes.txt").write_text("not a backup")
    (tmp_path.parent / "secret.dump").write_text("outside")
    services.backups.directory = tmp_path
    listing = client.get("/admin/backups").json()
    assert listing["configured"] and [f["name"] for f in listing["files"]] == ["weaver-20261221T030000Z.dump", "weaver-20261220T030000Z.dump"]
    assert listing["files"][0]["size"] == len(b"PGDMP newer")
    download = client.get("/admin/backups/weaver-20261221T030000Z.dump")
    assert download.status_code == 200 and download.content == b"PGDMP newer" and "attachment" in download.headers["content-disposition"]
    for name in ("notes.txt", "weaver-20261222T030000Z.dump.partial", "..%2Fsecret.dump", "weaver-missing.dump"):
        assert client.get(f"/admin/backups/{name}").status_code == 404, name


def test_backups_and_the_export_need_admin(app):
    reader = api_client(app, scopes=("read", "write"))
    assert reader.get("/admin/backups").status_code == 403
    assert reader.get("/export/weaver").status_code == 403
    assert reader.get("/export/apple").status_code == 200  # the vCard export is unchanged


def test_the_weaver_export_carries_the_crm_data_and_no_secrets(app, services):
    client = api_client(app)
    ada = import_vcard(services, CARD)
    zoe = import_vcard(services, CARD.replace("UID:ada", "UID:zoe").replace("Ada Lovelace", "Zoe Ng").replace("Lovelace;Ada", "Ng;Zoe").replace("ada@", "zoe@"))
    client.post(f"/contacts/{ada.contact_id}/interactions", json={"summary": "Talked about the Engine."})
    client.post("/journal", json={"body": "A thought about Ada.", "contact_ids": [ada.contact_id]})
    client.post("/reminders", json={"message": "Call Ada", "due_at": "2030-01-01T09:00:00Z", "contact_id": ada.contact_id})
    client.put(f"/contacts/{ada.contact_id}/keep-in-touch", json={"days": 30})
    client.post(f"/contacts/{zoe.contact_id}/archive")
    client.post(f"/contacts/{ada.contact_id}/relationships", json={"target_id": zoe.contact_id, "label": "friend"})
    client.put("/admin/self-contact", json={"contact_id": ada.contact_id})
    client.post("/admin/api-tokens", json={"label": "Annie", "scopes": ["read"]})
    client.post("/admin/accounts", json={"tenant_id": "default", "provider": "apple", "username": "me@icloud.example", "auth_mode": "basic", "secret_value": "abcd-efgh-ijkl-mnop"})

    response = client.get("/export/weaver")
    assert response.status_code == 200 and response.headers["content-disposition"].startswith('attachment; filename="weaver-export-')
    data = json.loads(response.content)
    assert data["format"] == "weaver-export" and data["version"] == 1
    assert data["counts"] == {"contacts": 2, "interactions": 1, "journal": 1, "reminders": 1, "relationship_links": 1}
    people = {c["display_name"]: c for c in data["contacts"]}
    assert people["Ada Lovelace"]["keep_in_touch_days"] == 30 and people["Zoe Ng"]["archived_at"]
    assert people["Ada Lovelace"]["source_records"]  # provenance is kept
    assert data["journal"][0]["body"] == "A thought about Ada." and data["interactions"][0]["summary"] == "Talked about the Engine."
    assert data["relationship_links"][0]["target_id"] == zoe.contact_id and data["settings"] == {"self_contact_id": ada.contact_id}
    text = response.text
    for secret in ("abcd-efgh-ijkl-mnop", "wvr_pat", "me@icloud.example"):
        assert secret not in text, secret
