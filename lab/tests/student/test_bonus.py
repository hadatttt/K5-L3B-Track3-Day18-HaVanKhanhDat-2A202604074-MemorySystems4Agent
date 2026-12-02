"""Test cho phần sửa mẫu ngoài dataset và bonus B1 (confidence) / B2 (decay)."""
from __future__ import annotations

import unicodedata
from dataclasses import replace
from pathlib import Path

import pytest

from agent_advanced import AdvancedAgent
from config import load_config
from memory_store import extract_profile_candidates, extract_profile_updates


def norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def make_config(tmp_path: Path, **overrides):
    config = load_config(tmp_path)
    config.state_dir = tmp_path / "state"
    config.state_dir.mkdir(parents=True, exist_ok=True)
    return replace(config, **overrides)


def ask(agent, user, thread, message) -> str:
    return norm(agent.reply(user, thread, message)["response"])


# --- Cách diễn đạt ngoài dataset ---------------------------------------------------


@pytest.mark.parametrize(
    "message,expected",
    [
        ("Tôi là Nam, năm nay 25 tuổi.", {"name": "Nam"}),
        ("Gọi mình là Tuấn nhé.", {"name": "Tuấn"}),
        ("Chào bạn, mình là Linh.", {"name": "Linh"}),
        ("Mình đã chuyển nhà ra Hà Nội rồi.", {"location": "Hà Nội"}),
        ("Mình dọn về Quy Nhơn rồi.", {"location": "Quy Nhơn"}),
        ("Mình sống tại Hải Phòng.", {"location": "Hải Phòng"}),
        ("Hiện mình là data engineer.", {"profession": "data engineer"}),
        ("Mình không ở Huế nữa, giờ ở Vinh.", {"location": "Vinh"}),
    ],
)
def test_unseen_phrasings(message, expected):
    assert extract_profile_updates(message) == expected


@pytest.mark.parametrize(
    "message",
    ["Mình là MLOps engineer.", "Mình là người Huế.", "Mình đi du lịch Đà Lạt tuần trước.", "Bạn là ai?"],
)
def test_name_is_not_confused_with_role_or_place(message):
    assert "name" not in extract_profile_updates(message)


# --- Bonus B1: confidence threshold ------------------------------------------------


def test_confidence_levels_are_ordered():
    by_message = {
        m: extract_profile_candidates(m)[0][2]
        for m in (
            "Mình sống ở Huế.",  # từ dẫn mạnh
            "Mình ở Huế.",  # từ dẫn yếu
            "Mình đang cân nhắc chuyển tới Huế.",  # rào đón
        )
    }
    assert by_message["Mình sống ở Huế."] > by_message["Mình ở Huế."] > by_message["Mình đang cân nhắc chuyển tới Huế."]


@pytest.mark.parametrize(
    "hedged",
    [
        "Mình đang cân nhắc chuyển tới Đà Lạt.",
        "Có lẽ năm sau mình sẽ chuyển sang làm data engineer.",
        "Hình như mình sẽ sống ở Tokyo.",
    ],
)
def test_threshold_filters_hedged_statements(hedged):
    assert extract_profile_updates(hedged) == {}  # mặc định 0.7
    assert extract_profile_updates(hedged, min_confidence=0.0) != {}  # tắt ngưỡng thì bị ghi


def test_threshold_before_after_on_agent(tmp_path):
    """Cùng hội thoại: ngưỡng 0 làm fact chắc chắn bị ghi đè bởi câu dự định; ngưỡng 0.7 thì không."""

    script = [
        "Mình đang sống ở Huế và làm backend engineer.",
        "Mình đang cân nhắc chuyển tới Đà Lạt, có lẽ sẽ làm product manager.",
    ]
    answers = {}
    for threshold in (0.0, 0.7):
        agent = AdvancedAgent(make_config(tmp_path / str(threshold), confidence_threshold=threshold), force_offline=True)
        for text in script:
            agent.reply("u", "learn", text)
        answers[threshold] = ask(agent, "u", "fresh", "Mình đang ở đâu và làm nghề gì?")
    assert "đà lạt" in answers[0.0] and "product manager" in answers[0.0]  # trước: lưu sai
    assert "huế" in answers[0.7] and "backend engineer" in answers[0.7]  # sau: giữ fact đúng
    assert "đà lạt" not in answers[0.7] and "product manager" not in answers[0.7]


# --- Bonus B2: memory decay ---------------------------------------------------------


def _decay_agent(tmp_path, after=3):
    agent = AdvancedAgent(make_config(tmp_path), force_offline=True)
    agent.decay_after_turns = after
    return agent


def test_decay_forgets_unreinforced_fact_after_n_turns(tmp_path):
    agent = _decay_agent(tmp_path)
    agent.reply("u", "t", "Mình tên là Bảo Châu.")
    agent.reply("u", "t", "Mình thích uống trà đào.")  # lượt 2
    for i in range(2):  # lượt 3, 4
        agent.reply("u", "t", f"Ghi chú công việc số {i}.")
    # Lượt 5: tuổi = 3, chưa vượt ngưỡng. Câu hỏi không tính là "nhắc lại" fact.
    assert "trà đào" in ask(agent, "u", "check1", "Đồ uống yêu thích của mình là gì?")
    # Lượt 6 (sau restart): tuổi = 4 > 3 -> bị xoá trước khi trả lời.
    restarted = AdvancedAgent(agent.config, force_offline=True)  # meta nằm trên đĩa
    restarted.decay_after_turns = 3
    answer = ask(restarted, "u", "check2", "Đồ uống yêu thích của mình là gì?")
    assert "trà đào" not in answer and "chưa có thông tin" in answer
    assert "bảo châu" in ask(restarted, "u", "check3", "Mình tên gì?")  # field được bảo vệ


def test_decay_keeps_reinforced_fact(tmp_path):
    agent = _decay_agent(tmp_path)
    agent.reply("u", "t", "Mình đang sống ở Huế.")
    agent.reply("u", "t", "Mình vẫn ở Huế như cũ.")  # xác nhận lần 2 -> được bảo vệ
    for i in range(6):
        agent.reply("u", "t", f"Ghi chú công việc số {i}.")
    assert "huế" in ask(agent, "u", "check", "Mình đang ở đâu?")


def test_decay_disabled_by_default(tmp_path):
    agent = AdvancedAgent(make_config(tmp_path), force_offline=True)
    agent.reply("u", "t", "Mình thích uống trà đào.")
    for i in range(10):
        agent.reply("u", "t", f"Ghi chú công việc số {i}.")
    assert "trà đào" in ask(agent, "u", "check", "Đồ uống yêu thích của mình là gì?")
    assert not agent.profile_store.meta_path("u").exists()
