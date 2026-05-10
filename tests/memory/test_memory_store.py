"""Store tests for the memory subsystem."""

from __future__ import annotations

import json

from brain.memory import (
    Episode,
    EpisodicEvent,
    LongTermMemory,
    MemoryLink,
    WorkingMemoryItem,
    content_hash,
)

from tests.memory.helpers import event_log, memory_store


def test_memory_store_working_memory_crud(test_env):
    _ = test_env
    store = memory_store()

    first = store.wm_upsert(
        WorkingMemoryItem(
            session_id="sess_1",
            memory_type="intent",
            key="turn_1",
            content="Plan weekend trip",
            confidence=0.6,
        )
    )
    assert first.session_id == "sess_1"

    updated = store.wm_upsert(
        WorkingMemoryItem(
            session_id="sess_1",
            memory_type="intent",
            key="turn_1",
            content="Plan weekend trip in Seattle",
            confidence=0.8,
        )
    )
    assert updated.content == "Plan weekend trip in Seattle"
    assert updated.confidence == 0.8

    rows = store.wm_list("sess_1")
    assert len(rows) == 1
    assert rows[0].content == "Plan weekend trip in Seattle"

    store.wm_delete("sess_1", "intent", "turn_1")
    assert store.wm_list("sess_1") == []

    store.wm_upsert(
        WorkingMemoryItem(
            session_id="sess_1",
            memory_type="scratch",
            key="tmp",
            content="temporary",
        )
    )
    assert store.wm_clear_session("sess_1") == 1


def test_memory_store_episode_event_ordering(test_env):
    _ = test_env
    store = memory_store()

    episode = store.ep_create(
        Episode(
            episode_id="ep_test_1",
            episode_type="session",
            session_id="sess_2",
            title="Session test",
        )
    )
    assert episode.episode_id == "ep_test_1"

    ev1 = store.ee_append(
        EpisodicEvent(
            event_id="",
            episode_id=episode.episode_id,
            ts="",
            seq_no=0,
            event_type="user_query",
            actor="user",
            summary="hello",
            session_id="sess_2",
        )
    )
    ev2 = store.ee_append(
        EpisodicEvent(
            event_id="",
            episode_id=episode.episode_id,
            ts="",
            seq_no=0,
            event_type="outcome",
            actor="assistant",
            summary="world",
            session_id="sess_2",
        )
    )

    assert ev1.seq_no == 1
    assert ev2.seq_no == 2

    rows = store.ee_list(episode.episode_id)
    assert [row.seq_no for row in rows] == [1, 2]

    episodes = store.ep_list(session_id="sess_2", limit=10)
    assert len(episodes) == 1
    assert episodes[0].episode_id == episode.episode_id


def test_memory_store_ltm_crud_fts_and_audit(test_env):
    _ = test_env
    store = memory_store()
    log = event_log()

    ltm = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="User prefers vegetarian restaurants.",
            content_hash=content_hash("User prefers vegetarian restaurants."),
            importance=0.8,
            source_type="user_stated",
        )
    )
    assert ltm.status == "active"

    search = store.ltm_search_fts("vegetarian", top_k=5, status="active")
    assert any(row.memory_id == ltm.memory_id for row in search)
    broad_search = store.ltm_search_fts("plan weekend vegetarian trip", top_k=5, status="active")
    assert any(row.memory_id == ltm.memory_id for row in broad_search)

    edited = store.ltm_edit(ltm.memory_id, content="User prefers vegan restaurants.")
    assert "vegan" in edited.content

    pinned = store.ltm_pin(ltm.memory_id, True)
    assert pinned.pinned is True

    reinforced = store.ltm_reinforce(ltm.memory_id, amount=0.1)
    assert reinforced.importance >= pinned.importance

    deprecated = store.ltm_deprecate(ltm.memory_id, reason="stale")
    assert deprecated.status == "deprecated"

    approved = store.ltm_approve(ltm.memory_id)
    assert approved.status == "active"

    store.ltm_delete(ltm.memory_id)
    assert store.ltm_get(ltm.memory_id) is None

    mutation_events = log.list_events(event_type="memory_mutation", limit=100)
    assert len(mutation_events) >= 6
    actions = {
        str(json.loads(str(row.get("inputs_json") or "{}")).get("action"))
        for row in mutation_events
    }
    assert {"add", "edit", "pin", "reinforce", "deprecate", "approve", "delete"}.issubset(actions)


def test_memory_store_links_and_stats(test_env):
    _ = test_env
    store = memory_store()

    a = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="fact",
            content="Repo root is /opt/SecondBrain",
            content_hash=content_hash("Repo root is /opt/SecondBrain"),
        )
    )
    b = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="pending",
            category="fact",
            content="Repo is local-first",
            content_hash=content_hash("Repo is local-first"),
        )
    )

    link = store.link_add(
        MemoryLink(
            link_id="",
            from_id=a.memory_id,
            to_id=b.memory_id,
            link_type="supports",
        )
    )
    assert link.link_type == "supports"

    links = store.link_list(from_id=a.memory_id)
    assert len(links) == 1

    stats = store.stats()
    assert stats["ltm_total"] >= 2
    assert "active" in stats["ltm_by_status"]
    assert "fact" in stats["ltm_by_category"]


def test_memory_store_preference_contradiction_deprecates_old_active(test_env):
    _ = test_env
    store = memory_store()

    old_pref = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="prefers: dark mode",
            content_hash=content_hash("prefers: dark mode"),
            source_type="user_stated",
        )
    )
    new_pref = store.ltm_add(
        LongTermMemory(
            memory_id="",
            status="active",
            category="preference",
            content="avoid: dark mode",
            content_hash=content_hash("avoid: dark mode"),
            source_type="user_stated",
        )
    )

    old_row = store.ltm_get(old_pref.memory_id)
    new_row = store.ltm_get(new_pref.memory_id)
    assert old_row is not None and new_row is not None
    assert old_row.status == "deprecated"
    assert new_row.status == "active"

    links = store.link_list(from_id=new_pref.memory_id, link_type="contradicts")
    assert any(link.to_id == old_pref.memory_id for link in links)
