from __future__ import annotations

import unicodedata
from pathlib import Path

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import CompactMemoryManager, UserProfileStore, estimate_tokens


def norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def make_config(tmp_path: Path):
    """Config cô lập: state nằm trong tmp_path, ngưỡng compact nhỏ để compact xảy ra nhanh."""

    config = load_config(tmp_path)
    config.state_dir = tmp_path / "state"
    config.state_dir.mkdir(parents=True, exist_ok=True)
    config.compact_threshold_tokens = 120
    config.compact_keep_messages = 2
    return config


def test_user_markdown_read_write_edit(tmp_path: Path) -> None:
    store = UserProfileStore(tmp_path / "profiles")
    assert store.read_text("minh_khoa") == ""
    assert store.file_size("minh_khoa") == 0

    path = store.write_text("minh_khoa", "# User.md\n- location: Cần Thơ\n")
    assert path == store.path_for("minh_khoa") and path.name == "User.md"
    assert store.edit_text("minh_khoa", "Cần Thơ", "Vũng Tàu") is True
    assert store.edit_text("minh_khoa", "Cần Thơ", "Huế") is False  # đã thay rồi, không còn chuỗi cũ
    assert "Vũng Tàu" in store.read_text("minh_khoa") and "Cần Thơ" not in store.read_text("minh_khoa")

    # Helper có cấu trúc: fact mới thay fact cũ cùng field, field danh sách được gộp.
    store.upsert_facts("minh_khoa", {"location": "Đà Lạt", "interests": "Rust"})
    store.upsert_facts("minh_khoa", {"interests": "Python"})
    facts = UserProfileStore(tmp_path / "profiles").facts("minh_khoa")  # instance mới, đọc từ đĩa
    assert facts["location"] == "Đà Lạt"
    assert facts["interests"] == "Rust; Python"

    # Hai ID khác nhau sau khi làm sạch ký tự không được dùng chung file; không thoát khỏi root.
    assert store.path_for("a.b") != store.path_for("a_b")
    assert store.path_for("../escape").resolve().is_relative_to((tmp_path / "profiles").resolve())


def test_compact_trigger(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    manager = CompactMemoryManager(config.compact_threshold_tokens, config.compact_keep_messages)
    manager.append("t", "user", "Mình tên là Bảo Châu và mình đang sống ở Quy Nhơn.")
    assert manager.compaction_count("t") == 0  # chưa vượt ngưỡng
    filler = [f"Ghi chú dự án số {i}: " + "pipeline dữ liệu và kiểm thử hồi quy. " * 8 for i in range(8)]
    for text in filler:
        manager.append("t", "user", text)

    ctx = manager.context("t")
    assert manager.compaction_count("t") >= 2 and ctx["compactions"] == manager.compaction_count("t")
    assert ctx["messages"] == [{"role": "user", "content": t} for t in filler[-2:]]  # recent giữ nguyên văn
    summary = norm(ctx["summary"])
    assert "bảo châu" in summary and "quy nhơn" in summary  # fact cũ sống qua nhiều lần compact
    replaced = "".join(["Mình tên là Bảo Châu và mình đang sống ở Quy Nhơn."] + filler[:-2])
    assert estimate_tokens(ctx["summary"]) < estimate_tokens(replaced)
    assert manager.compaction_count("other") == 0 and manager.context("other")["messages"] == []


def test_cross_session_recall(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    teach = [
        "Chào bạn, tôi tên là Bảo Châu.",
        "Tôi đang sống ở Cần Thơ và làm data analyst.",
        "Thật ra tôi không còn ở Cần Thơ nữa, giờ tôi chuyển sang sống ở Quy Nhơn.",
        "Singapore chỉ là nơi đi công tác, tôi không sống ở đó.",
    ]
    for text in teach:
        baseline.reply("chau", "learn", text)
        advanced.reply("chau", "learn", text)
    question = "Tôi tên gì, đang ở đâu và làm nghề gì?"

    same_thread = norm(baseline.reply("chau", "learn", question)["response"])
    assert "bảo châu" in same_thread  # baseline nhớ trong cùng thread
    fresh = norm(baseline.reply("chau", "fresh", question)["response"])
    assert "bảo châu" not in fresh and "quy nhơn" not in fresh  # baseline quên ở thread mới

    restarted = AdvancedAgent(config, force_offline=True)  # instance mới, cùng state_dir
    answer = norm(restarted.reply("chau", "fresh", question)["response"])
    assert "bảo châu" in answer and "quy nhơn" in answer and "data analyst" in answer
    assert "cần thơ" not in answer and "singapore" not in answer  # correction + nhiễu
    other = norm(restarted.reply("someone_else", "fresh", question)["response"])
    assert "bảo châu" not in other  # không lẫn user


def test_compact_reduces_prompt_load_on_long_thread(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    advanced.reply("reader", "long", "Mình tên là Bảo Châu.")
    baseline.reply("reader", "long", "Mình tên là Bảo Châu.")
    for i in range(30):
        text = f"Lượt {i}: " + "nhật ký vận hành hệ thống gợi ý và chi phí GPU. " * 9
        baseline.reply("reader", "long", text)
        advanced.reply("reader", "long", text)

    assert advanced.compaction_count("long") > 0
    assert baseline.compaction_count("long") == 0
    assert 0 < advanced.prompt_token_usage("long") < baseline.prompt_token_usage("long") / 3
    # Token hội thoại thì gần như bằng nhau: compact chỉ giảm prompt, không giảm nội dung hội thoại.
    assert abs(advanced.token_usage("long") - baseline.token_usage("long")) < baseline.token_usage("long") * 0.2
    # Dù đã compact, fact đầu thread vẫn trả lời được (qua User.md).
    assert "bảo châu" in norm(advanced.reply("reader", "long", "Mình tên gì?")["response"])
