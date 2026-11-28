from scripts.replay_demo import run_demo


def test_replay_demo_is_deterministic_and_never_sends_email() -> None:
    first = run_demo()
    second = run_demo()

    assert first["mode"] == "replay"
    assert first["identity_verified"] is True
    assert first["classification"] == {
        "intent": "refund",
        "urgency": "normal",
        "sentiment": "neutral",
        "identity_verified": True,
        "order_id": "order-99999",
    }
    assert first["agent_status"] == "completed"
    assert first["provider_calls"] == ["classify"] + ["agent"] * 5
    assert first["execution_enabled"] is False
    assert first["proposal_count"] == 1
    assert first["real_email_sent"] is False
    assert first["policy_check"]["eligible"] is True
    assert first["policy_check"]["approval_required"] is True
    assert first["proposal"]["action_type"] == "refund"
    assert first["proposal"]["status"] == "pending"
    assert first["proposal"]["order_id"] == "order-99999"
    assert "pending human approval" in first["draft_reply"]
    assert first["policy_check"] == second["policy_check"]
    assert first["draft_reply"] == second["draft_reply"]
