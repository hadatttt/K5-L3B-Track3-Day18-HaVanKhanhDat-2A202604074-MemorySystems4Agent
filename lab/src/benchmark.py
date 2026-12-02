from __future__ import annotations

import json
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import estimate_tokens


@dataclass
class BenchmarkRow:
    agent_name: str
    agent_tokens_only: int
    prompt_tokens_processed: int
    recall_score: float
    response_quality: float
    memory_growth_bytes: int
    compactions: int


def load_conversations(path: Path) -> list[dict[str, Any]]:
    """Đọc dataset JSON (list conversation có `id`, `user_id`, `turns`, `recall_questions`)."""

    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a JSON list of conversations")
    return data


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def _hits(answer: str, expected: list[str]) -> int:
    normalized = _norm(answer)
    return sum(1 for item in expected if _norm(item) in normalized)


def recall_points(answer: str, expected: list[str]) -> float:
    """1 nếu đủ mọi chuỗi kỳ vọng, 0.5 nếu một phần, 0 nếu không có (hoặc expected rỗng)."""

    if not expected:
        return 0
    hits = _hits(answer, expected)
    if hits == len(expected):
        return 1
    return 0.5 if hits else 0


def heuristic_quality(answer: str, expected: list[str]) -> float:
    """Heuristic 0–5 (không phải đánh giá ngữ nghĩa):

    - 3 điểm x tỉ lệ chuỗi kỳ vọng xuất hiện (coverage liên tục, mịn hơn recall 0/0.5/1)
    - 1 điểm nếu câu trả lời không rỗng và ngắn gọn (<= 80 token ước lượng)
    - 1 điểm nếu không rào đón kiểu "chưa có thông tin" / "không biết"
    """

    tokens = estimate_tokens(answer)
    if tokens == 0:
        return 0.0
    coverage = _hits(answer, expected) / len(expected) if expected else 0.0
    concise = 1.0 if tokens <= 80 else 0.0
    hedges = ("chưa có thông tin", "không biết", "không nhớ", "không rõ")
    confident = 0.0 if any(h in _norm(answer) for h in hedges) else 1.0
    return round(max(0.0, min(5.0, 3 * coverage + concise + confident)), 2)


def run_agent_benchmark(agent_name: str, agent, conversations: list[dict[str, Any]], config) -> BenchmarkRow:
    """TODO CP4: evaluate one agent over many conversations.

    Pseudocode:
    1. For each conversation: feed its turns, then immediately ask its recall questions.
    2. Track `agent tokens only`.
    3. Track `prompt tokens processed`.
    4. Give EVERY recall question its own fresh thread. Include those turns in token totals.
    5. Compute average recall and quality.
    6. Record memory file growth and compaction count.
    """

    users = list(dict.fromkeys(str(conv["user_id"]) for conv in conversations))
    memory_before = {user: agent.memory_file_size(user) for user in users}
    threads: list[str] = []
    recall_scores: list[float] = []
    quality_scores: list[float] = []

    for index, conv in enumerate(conversations):
        user_id = str(conv["user_id"])
        conv_id = str(conv.get("id", index))
        train_thread = f"{agent_name}:{index:03d}:{conv_id}:train"
        threads.append(train_thread)
        for turn in conv.get("turns", []):
            agent.reply(user_id, train_thread, turn)
        # Recall ngay sau conversation, mỗi câu một thread mới; agent chỉ thấy câu hỏi.
        for q_index, item in enumerate(conv.get("recall_questions", [])):
            recall_thread = f"{agent_name}:{index:03d}:{conv_id}:recall:{q_index}"
            threads.append(recall_thread)
            answer = str(agent.reply(user_id, recall_thread, item["question"])["response"])
            expected = list(item.get("expected_contains", []))
            recall_scores.append(float(recall_points(answer, expected)))
            quality_scores.append(float(heuristic_quality(answer, expected)))

    memory_growth = sum(agent.memory_file_size(user) - memory_before[user] for user in users)
    return BenchmarkRow(
        agent_name=agent_name,
        agent_tokens_only=sum(agent.token_usage(t) for t in threads),
        prompt_tokens_processed=sum(agent.prompt_token_usage(t) for t in threads),
        recall_score=round(sum(recall_scores) / len(recall_scores), 3) if recall_scores else 0.0,
        response_quality=round(sum(quality_scores) / len(quality_scores), 2) if quality_scores else 0.0,
        memory_growth_bytes=memory_growth,
        compactions=sum(agent.compaction_count(t) for t in threads),
    )


def format_rows(rows: list[BenchmarkRow]) -> str:
    """Bảng markdown với đủ sáu chỉ số."""

    headers = [
        "Agent",
        "Agent tokens only",
        "Prompt tokens processed",
        "Cross-session recall",
        "Response quality",
        "Memory growth (bytes)",
        "Compactions",
    ]
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] + ["---:"] * 6) + "|"]
    for row in rows:
        cells = [
            row.agent_name,
            str(row.agent_tokens_only),
            str(row.prompt_tokens_processed),
            f"{row.recall_score:.3f}",
            f"{row.response_quality:.2f}",
            str(row.memory_growth_bytes),
            str(row.compactions),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def run_suite(
    title: str, conversations: list[dict[str, Any]], config, decay_after: int | None = None
) -> list[BenchmarkRow]:
    """Mỗi agent có state tạm riêng, sạch; tự dọn khi xong."""

    rows = []
    for name, cls in (("Baseline", BaselineAgent), ("Advanced", AdvancedAgent)):
        with tempfile.TemporaryDirectory(prefix=f"day18-{name.lower()}-") as tmp:
            suite_config = replace(config, state_dir=Path(tmp))
            agent = cls(suite_config, force_offline=True)
            if decay_after and hasattr(agent, "decay_after_turns"):
                agent.decay_after_turns = decay_after  # bonus B2, chỉ khi bật cờ
            rows.append(run_agent_benchmark(name, agent, conversations, suite_config))
    return rows


def _parse_args(argv: list[str] | None = None):
    import argparse

    parser = argparse.ArgumentParser(description="Day18 memory benchmark (offline).")
    parser.add_argument("--confidence", type=float, default=None, help="B1: override confidence_threshold")
    parser.add_argument("--decay-after", type=int, default=None, help="B2: bật memory decay sau N lượt")
    return parser.parse_args(argv)


def main() -> None:
    """TODO CP4: run both benchmark suites.

    Required benchmark sections:
    - Standard benchmark from `lab/raw-data/conversations.json`
    - Long-context stress benchmark from `lab/raw-data/advanced_long_context.json`

    Compare:
    - Baseline
    - Advanced

    Keep the same output columns as listed in README.md:
    - Agent tokens only
    - Prompt tokens processed
    - Cross-session recall
    - Response quality
    - Memory growth (bytes)
    - Compactions
    """

    args = _parse_args()
    config = load_config(Path(__file__).resolve().parents[2])
    if args.confidence is not None:
        config = replace(config, confidence_threshold=args.confidence)

    suites = (
        ("Standard benchmark", "conversations.json"),
        ("Long-context stress benchmark", "advanced_long_context.json"),
    )
    print(
        f"Config: compact_threshold_tokens={config.compact_threshold_tokens}, "
        f"compact_keep_messages={config.compact_keep_messages}, "
        f"confidence_threshold={config.confidence_threshold}, "
        f"decay_after_turns={args.decay_after or 'off'}, mode=offline"
    )
    for title, filename in suites:
        conversations = load_conversations(config.data_dir / filename)
        turns = sum(len(c.get("turns", [])) for c in conversations)
        questions = sum(len(c.get("recall_questions", [])) for c in conversations)
        rows = run_suite(title, conversations, config, args.decay_after)
        print(f"\n## {title} ({len(conversations)} conversations, {turns} turns, {questions} recall questions)\n")
        print(format_rows(rows))


if __name__ == "__main__":
    main()
