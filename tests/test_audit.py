"""审计契约：配置变更与越权拒绝都要留痕，且审计内容不得含密钥。"""
from __future__ import annotations


def test_config_update_is_audited(admin_client):
    r = admin_client.put("/api/config", json={"patch": {"loop.max_turns": 8}, "persist": False})
    assert r.status_code == 200

    from app.auth.deps import auth_store

    rows = [x for x in auth_store().recent_audit(200) if x["action"] == "config.update"]
    assert rows
    assert "api_key" not in (rows[0]["after"] or "")
    assert "bootstrap_password" not in (rows[0]["after"] or "")


def test_denied_access_is_audited(anon_client):
    anon_client.get("/api/config")
    from app.auth.deps import auth_store

    rows = [x for x in auth_store().recent_audit(200) if x["action"] == "access.denied"]
    assert rows
