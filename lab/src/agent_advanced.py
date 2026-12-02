from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from config import LabConfig, load_config
from memory_store import (
    PROFILE_FIELDS,
    SYSTEM_PROMPT,
    CompactMemoryManager,
    UserProfileStore,
    answer_from_facts,
    estimate_messages_tokens,
    estimate_tokens,
    extract_profile_updates,
)
from model_provider import build_chat_model


@dataclass
class AgentContext:
    user_id: str
    memory_path: str


class AdvancedAgent:
    """TODO CP3: implement Agent B / Advanced Agent.

    Required memory layers:
    1. within-session memory
    2. persistent `User.md`
    3. compact memory for long threads
    """

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.profile_store = UserProfileStore(self.config.state_dir / "profiles")
        self.compact_memory = CompactMemoryManager(
            threshold_tokens=self.config.compact_threshold_tokens,
            keep_messages=self.config.compact_keep_messages,
        )
        self.thread_tokens: dict[str, int] = {}
        self.thread_prompt_tokens: dict[str, int] = {}

        # Bonus B2 — memory decay theo đồng hồ logic (số lượt của user), tắt mặc định.
        # Fact không được nhắc lại quá `decay_after_turns` lượt sẽ bị xoá khỏi User.md, trừ khi
        # đã được xác nhận >= `decay_protect_seen` lần hoặc thuộc `decay_protected_fields`.
        self.decay_after_turns: int | None = None
        self.decay_protect_seen = 2
        self.decay_protected_fields = {"name"}

        # (Tuỳ chọn, bonus) bật live mode khi config cho phép, ví dụ:
        # if not force_offline and self.config.live_mode:
        #     self.langchain_agent = self._maybe_build_langchain_agent()
        self.langchain_agent = None

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """TODO CP3: route between offline mode and live mode.

        Return contract (dùng chung cho benchmark và chấm tự động):
        - trả về `dict` có ít nhất key `"response"` (str): câu trả lời của agent
        - có thể thêm key khác, ví dụ `"prompt_tokens"`, `"mode"`
        """

        if self.langchain_agent is not None:  # live mode chưa triển khai (bonus)
            raise NotImplementedError("Live mode is not implemented in this submission.")
        return self._reply_offline(user_id, thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        return self.thread_tokens.get(thread_id, 0)

    def prompt_token_usage(self, thread_id: str) -> int:
        return self.thread_prompt_tokens.get(thread_id, 0)

    def memory_file_size(self, user_id: str) -> int:
        return self.profile_store.file_size(user_id)

    def compaction_count(self, thread_id: str) -> int:
        return self.compact_memory.compaction_count(thread_id)

    def _reply_offline(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """TODO CP3: implement the deterministic advanced path.

        Pseudocode:
        1. Extract stable profile facts from the incoming message.
        2. Persist those facts into `User.md`.
        3. Append the message into compact memory.
        4. Estimate prompt-context load from `User.md` + summary + recent messages.
        5. Generate a response that can answer long-term recall questions.
        6. Append the assistant reply and update token counters.
        """

        # 1-2. Fact ổn định -> User.md trên đĩa (fact mới thay fact cũ cùng field).
        # Bonus B1: chỉ ghi fact có confidence >= config.confidence_threshold.
        updates = extract_profile_updates(message, self.config.confidence_threshold)
        changed = self.profile_store.upsert_facts(user_id, updates)
        decayed = self._apply_decay(user_id, set(updates))
        # 3. Short-term + compact memory theo thread.
        self.compact_memory.append(thread_id, "user", message)
        # 4. Prompt load = system + User.md + summary + recent (đã gồm user hiện tại).
        prompt_tokens = self._estimate_prompt_context_tokens(user_id, thread_id)
        # 5. Trả lời từ hồ sơ bền vững.
        response = self._offline_response(user_id, thread_id, message)
        if not response:
            response = "Đã ghi nhận."
            if changed:
                response += " Cập nhật hồ sơ: " + "; ".join(
                    f"{PROFILE_FIELDS.get(k, k)} → {v}" for k, v in changed.items()
                ) + "."
        # 6. Lưu câu trả lời và cập nhật counter.
        self.compact_memory.append(thread_id, "assistant", response)
        self.thread_tokens[thread_id] = self.token_usage(thread_id) + estimate_tokens(message) + estimate_tokens(response)
        self.thread_prompt_tokens[thread_id] = self.prompt_token_usage(thread_id) + prompt_tokens
        return {
            "response": response,
            "prompt_tokens": prompt_tokens,
            "profile_updates": changed,
            "decayed": decayed,
            "mode": "offline",
        }

    def _apply_decay(self, user_id: str, mentioned: set[str]) -> list[str]:
        """Bonus B2: cập nhật meta (lượt, số lần xác nhận) và xoá fact đã 'nguội'."""

        if not self.decay_after_turns:
            return []
        meta = self.profile_store.read_meta(user_id)
        meta["turn"] = int(meta.get("turn", 0)) + 1
        turn = meta["turn"]
        tracked = meta.setdefault("facts", {})
        for key in self.profile_store.facts(user_id):
            entry = tracked.setdefault(key, {"seen": 0, "last": turn})
            if key in mentioned:
                entry["seen"] += 1
                entry["last"] = turn
        decayed = []
        for key, entry in list(tracked.items()):
            stale = turn - entry["last"] > self.decay_after_turns
            protected = key in self.decay_protected_fields or entry["seen"] >= self.decay_protect_seen
            if stale and not protected:
                self.profile_store.delete_fact(user_id, key)
                del tracked[key]
                decayed.append(key)
        self.profile_store.write_meta(user_id, meta)
        return decayed

    def _estimate_prompt_context_tokens(self, user_id: str, thread_id: str) -> int:
        """TODO CP3: estimate the context carried into one turn.

        Hint:
        - Include `User.md`
        - Include compact summary text
        - Include recent kept messages
        """

        context = self.compact_memory.context(thread_id)
        return (
            estimate_tokens(SYSTEM_PROMPT)
            + estimate_tokens(self.profile_store.read_text(user_id))
            + estimate_tokens(str(context["summary"]))
            + estimate_messages_tokens(context["messages"])
        )

    def _offline_response(self, user_id: str, thread_id: str, message: str) -> str:
        """TODO CP3: return a deterministic answer using persisted memory.

        Make sure the advanced agent can answer questions like:
        - "Mình tên gì?"
        - "Hiện tại mình làm nghề gì?"
        - "Nhắc lại style trả lời mình thích"
        - questions in the long stress dataset
        """

        # Đọc lại từ đĩa mỗi lượt: instance mới vẫn nhớ, không phụ thuộc RAM.
        facts = self.profile_store.facts(user_id)
        return answer_from_facts(message, facts, "User.md")

    def _maybe_build_langchain_agent(self):
        """TUỲ CHỌN (bonus live mode) — bỏ qua được nếu chỉ làm offline.

        Wire a live agent with tools and compact middleware.

        High-level design:
        - `build_chat_model(self.config.model)` for the selected provider
        - `InMemorySaver` for short-term thread state
        - tool to read `User.md`
        - tool to write/edit `User.md`
        - dynamic prompt that injects profile memory
        - summarization middleware for long threads
        """

        raise NotImplementedError
