from app.chat.store import ChatStore


def test_legacy_db_migrates(tmp_path):
    import sqlite3

    path = tmp_path / "sessions.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, created_at REAL, updated_at REAL);
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
            role TEXT NOT NULL, content TEXT NOT NULL, citations TEXT, meta TEXT, created_at REAL);
        INSERT INTO sessions VALUES ('old1','历史会话',1,1);
        """
    )
    conn.commit()
    conn.close()

    st = ChatStore(path)
    assert st.owns("old1", "u:1") is True
    assert st.owns("old1", "a_other") is False
    st.append("old1", "user", "还能写吗")
    assert len(st.messages("old1")) == 1


def test_owner_isolation(tmp_path):
    st = ChatStore(tmp_path / "s.db")
    sid = st.create("问题", owner_id="a_1")
    assert st.owns(sid, "a_1") is True
    assert st.owns(sid, "a_2") is False
    assert [s["id"] for s in st.recent(10, owner_id="a_2")] == []


def test_append_returns_message_id(tmp_path):
    st = ChatStore(tmp_path / "s.db")
    sid = st.create("q", owner_id="a_1")
    mid = st.append(sid, "assistant", "答", [], {})
    assert isinstance(mid, int) and mid > 0


def test_messages_include_id_and_masked_meta(tmp_path):
    st = ChatStore(tmp_path / "s.db")
    sid = st.create("q", owner_id="a_1")
    st.append(sid, "user", "手机[手机号]", [], {"pii_types": ["手机号"]})
    msgs = st.messages(sid)
    assert "id" in msgs[0]
    assert msgs[0]["meta"]["pii_types"] == ["手机号"]


def test_migrate_owner(tmp_path):
    st = ChatStore(tmp_path / "s.db")
    sid = st.create("q", owner_id="a_1")
    assert st.migrate_owner("a_1", "u:9") == 1
    assert st.owns(sid, "u:9") is True
    assert st.owns(sid, "a_1") is False
