from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from vi_text import find_known_locations, normalize_text, split_sentences

# Schema gợi ý (CHO SẴN): các field mà câu hỏi recall trong `lab/raw-data/` cần tới.
# Không bắt buộc lưu đúng dạng key-value này (lưu câu khẳng định nguyên văn rồi truy xuất
# theo từ khoá cũng được); tách fact thành field có cấu trúc là hướng bonus "Entity extraction".
PROFILE_FIELDS = {
    "name": "Tên",
    "location": "Nơi ở hiện tại",
    "profession": "Nghề nghiệp hiện tại",
    "response_style": "Style trả lời mong muốn",
    "interests": "Mối quan tâm kỹ thuật",
    "favorite_drink": "Đồ uống yêu thích",
    "favorite_food": "Món ăn yêu thích",
    "pet": "Thú cưng",
}

# Field dạng danh sách: fact mới được gộp (union) thay vì ghi đè.
LIST_FIELDS = {"response_style", "interests"}
LIST_SEP = "; "

# System prompt ngắn dùng chung cho cả hai agent khi ước lượng prompt load.
SYSTEM_PROMPT = "Bạn là trợ lý AI tiếng Việt. Trả lời ngắn gọn, dựa trên ngữ cảnh và hồ sơ người dùng."


# ---------------------------------------------------------------------------
# Token estimator (dùng chung cho mọi phép đo)
# ---------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Ước lượng token xác định: ~4 ký tự / token, làm tròn lên; chuỗi rỗng = 0."""

    stripped = (text or "").strip()
    if not stripped:
        return 0
    return max(1, math.ceil(len(stripped) / 4))


def estimate_messages_tokens(messages: list[dict[str, str]]) -> int:
    return sum(estimate_tokens(m.get("content", "")) for m in messages)


# ---------------------------------------------------------------------------
# User.md storage
# ---------------------------------------------------------------------------

_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_FACT_LINE = re.compile(r"^- (?P<key>[a-z_]+)(?: \([^)]*\))?: (?P<value>.*)$")
PROFILE_HEADER = "# User.md\n\n## Facts\n"


@dataclass
class UserProfileStore:
    """Persistent storage: mỗi user một file `<root>/<slug>/User.md`."""

    root_dir: Path

    def path_for(self, user_id: str) -> Path:
        raw = str(user_id or "").strip()
        if not raw:
            raise ValueError("user_id must not be empty")
        if _SAFE_ID.match(raw):
            slug = raw
        else:
            # ID có ký tự lạ (/, \, :, ..) -> thay bằng `_` và thêm hash để hai ID khác nhau
            # không bao giờ dùng chung file (vd "a.b" và "a_b").
            cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_")[:40] or "user"
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
            slug = f"{cleaned}-{digest}"
        root = Path(self.root_dir).resolve()
        path = (root / slug / "User.md").resolve()
        if not path.is_relative_to(root):  # phòng thủ thêm, slug đã an toàn
            raise ValueError(f"unsafe user_id: {user_id!r}")
        return path

    def read_text(self, user_id: str) -> str:
        path = self.path_for(user_id)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    def write_text(self, user_id: str, content: str) -> Path:
        path = self.path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        # newline="" để byte trên đĩa khớp đúng nội dung (không đổi \n thành \r\n trên Windows).
        with path.open("w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        return path

    def edit_text(self, user_id: str, search_text: str, replacement: str) -> bool:
        if not search_text:
            return False
        current = self.read_text(user_id)
        if search_text not in current:
            return False
        self.write_text(user_id, current.replace(search_text, replacement, 1))
        return True

    def file_size(self, user_id: str) -> int:
        path = self.path_for(user_id)
        return path.stat().st_size if path.exists() else 0

    # --- helper có cấu trúc ---------------------------------------------------

    def facts(self, user_id: str) -> dict[str, str]:
        return parse_profile_facts(self.read_text(user_id))

    def upsert_facts(self, user_id: str, updates: dict[str, str]) -> dict[str, str]:
        """Ghi các fact mới vào User.md. Trả về những field thực sự thay đổi.

        Dòng fact cũ được sửa tại chỗ bằng `edit_text` (fact mới thay fact cũ),
        field mới được nối vào cuối; nội dung khác trong file được giữ nguyên.
        """

        if not updates:
            return {}
        current = self.read_text(user_id)
        existing = parse_profile_facts(current)
        changed: dict[str, str] = {}
        for key, value in updates.items():
            merged = merge_fact_value(key, existing.get(key), value)
            if merged and merged != existing.get(key):
                changed[key] = merged
        if not changed:
            return {}
        if not current.strip():
            current = PROFILE_HEADER
            self.write_text(user_id, current)
        for key, value in changed.items():
            new_line = render_fact_line(key, value)
            if key in existing:
                old_line = render_fact_line(key, existing[key])
                if self.edit_text(user_id, old_line, new_line):
                    continue
            text = self.read_text(user_id)
            if text and not text.endswith("\n"):
                text += "\n"
            self.write_text(user_id, text + new_line + "\n")
        return changed

    def delete_fact(self, user_id: str, key: str) -> bool:
        facts = parse_profile_facts(self.read_text(user_id))
        if key not in facts:
            return False
        line = render_fact_line(key, facts[key])
        return self.edit_text(user_id, line + "\n", "") or self.edit_text(user_id, line, "")

    # --- bonus B2: metadata cho memory decay (đồng hồ logic theo lượt, xác định) ---

    def meta_path(self, user_id: str) -> Path:
        return self.path_for(user_id).with_name("memory_meta.json")

    def read_meta(self, user_id: str) -> dict:
        path = self.meta_path(user_id)
        if not path.exists():
            return {"turn": 0, "facts": {}}
        return json.loads(path.read_text(encoding="utf-8"))

    def write_meta(self, user_id: str, meta: dict) -> None:
        path = self.meta_path(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(meta, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def render_fact_line(key: str, value: str) -> str:
    label = PROFILE_FIELDS.get(key, key)
    return f"- {key} ({label}): {value}"


def parse_profile_facts(text: str) -> dict[str, str]:
    facts: dict[str, str] = {}
    for line in (text or "").splitlines():
        match = _FACT_LINE.match(line.strip())
        if match:
            facts[match.group("key")] = match.group("value").strip()
    return facts


def _split_list(value: str | None) -> list[str]:
    return [item.strip() for item in (value or "").split(LIST_SEP.strip()) if item.strip()]


def merge_fact_value(key: str, old: str | None, new: str) -> str:
    """Field thường: fact mới thay fact cũ. Field danh sách: gộp, bỏ trùng."""

    new = normalize_text(new)
    if key not in LIST_FIELDS or not old:
        return new
    items = _split_list(old)
    for item in _split_list(new):
        if item.casefold() not in {x.casefold() for x in items}:
            items.append(item)
    if key == "response_style":
        if any(re.fullmatch(r"\d+ bullet", x) for x in items):
            items = [x for x in items if x != "bullet"]
        if "ví dụ thực chiến" in items:
            items = [x for x in items if x != "có ví dụ thực tế"]
    if key == "interests":
        items = items[:6]
    return LIST_SEP.join(items)


def merge_facts(base: dict[str, str], updates: dict[str, str]) -> dict[str, str]:
    result = dict(base)
    for key, value in updates.items():
        merged = merge_fact_value(key, result.get(key), value)
        if merged:
            result[key] = merged
    return result


# ---------------------------------------------------------------------------
# Fact extraction (heuristic, tiếng Việt)
# ---------------------------------------------------------------------------

_QUESTION_END = re.compile(
    # Không IGNORECASE: "AI." cuối câu không phải từ hỏi "ai".
    r"(?:\b(?:gì|đâu|nào|ai|bao nhiêu|thế nào|không|chưa|phải không)|\?)\s*[.!?…]*$"
)
_RECALL_REQUEST = re.compile(
    r"(?:^|[,:;]\s*)(?:hãy\s+)?(?:nhắc lại|tóm tắt|kể lại|cho mình biết|cho tôi biết)\b", re.IGNORECASE
)
_CONDITIONAL = re.compile(r"^(?:nếu|giả sử|lỡ như|lỡ)\b", re.IGNORECASE)
_CLAUSE_SPLIT = re.compile(r"[,;:]|\s+(?:nhưng|chứ|dù|mặc dù|tuy nhiên)\s+", re.IGNORECASE)
_NOISE = re.compile(
    r"đùa|đi họp|ra họp|nơi đi|công tác|du lịch|không phải nơi ở|đừng lấy|ví dụ cũ|"
    r"lúc đầu|trước đó|trước đây|hồi trước|thông tin cũ|giả sử|đừng nói",
    re.IGNORECASE,
)
_NEGATION = re.compile(r"\b(?:không|chẳng|chưa|đừng|thôi|hết)\b", re.IGNORECASE)

# Từ dẫn rõ ràng về nơi ở -> độ tin cậy cao; "ở/tại/sang" trần -> trung bình.
_MOVE = r"(?:chuyển|dọn)(?: nhà)?(?: sang| ra| vào| về| đến| tới)(?: sống)?(?: ở)?"
_LOC_STRONG = re.compile(
    r"(?:\bsống(?: ở| tại)?|đang ở|hiện ở|giờ ở|vẫn ở|" + _MOVE + r"|nơi ở(?: hiện tại)?(?: là)?)$", re.IGNORECASE
)
_LOC_WEAK = re.compile(r"(?:\bở|\btại|\bsang)$", re.IGNORECASE)
_LOC_FALLBACK = re.compile(
    r"(?:sống ở|đang ở|hiện ở|" + _MOVE + r")\s+"
    r"((?:[A-ZĐ][\wÀ-ỹ.]*)(?:\s+[A-ZĐ][\wÀ-ỹ.]*){0,3})"
)

# Bonus B1: câu rào đón / dự định -> giảm độ tin cậy, không ghi đè fact chắc chắn.
_HEDGE = re.compile(
    r"hình như|có lẽ|chắc là|có thể sẽ|cân nhắc|dự định|biết đâu|đang nghĩ|nghĩ đến|ước gì|"
    r"\bsắp\s+(?:chuyển|đi|làm|đổi)|\btính\s+(?:chuyển|đổi|làm|sang)|muốn (?:chuyển|làm|sống|đổi)",
    re.IGNORECASE,
)
HEDGE_PENALTY = 0.3
DEFAULT_MIN_CONFIDENCE = 0.7
CONF_STRONG, CONF_WEAK, CONF_EXPLICIT = 0.9, 0.75, 0.85

_ROLE_EN = re.compile(
    r"(?<!\w)((?:[A-Za-z][A-Za-z0-9+#./-]*\s+){0,2}"
    r"(?:engineer|developer|manager|scientist|designer|analyst|architect|researcher|consultant|tester))(?!\w)",
    re.IGNORECASE,
)
_ROLE_VI = re.compile(
    r"(?<!\w)(kỹ sư(?: phần mềm| dữ liệu| AI)?|lập trình viên|giáo viên|giảng viên|bác sĩ|y tá|"
    r"sinh viên|kế toán|nhà thiết kế|nhà nghiên cứu)(?!\w)",
    re.IGNORECASE,
)
_ASCII_VI_STOP = {"sang", "cho", "con", "anh", "em", "chi", "ban", "hay", "nhu", "the", "thanh", "mot", "vai", "tro"}
_ROLE_STRONG = re.compile(
    r"(?:nghề(?: nghiệp)?(?: của (?:mình|tôi))?(?: hiện tại)?(?: vẫn)? là|làm nghề|chuyển sang(?: làm)?|"
    r"giờ (?:làm|là)|hiện (?:mình |tôi )?(?:đang )?(?:là|làm))$",
    re.IGNORECASE,
)
_ROLE_CUE = re.compile(r"(?:\blàm|\blà|nghề|\bsang|\bthành)(?:\s+nghề)?$", re.IGNORECASE)

_NAME = re.compile(
    r"(?:(?:mình|tôi|em|tớ|tui)\s+tên\s+là|tên\s+(?:của\s+)?(?:mình|tôi|em|tớ)\s+là)\s+([^,.;!?:]+)",
    re.IGNORECASE,
)
_NAME_CALL = re.compile(r"(?:gọi|kêu)\s+(?:mình|tôi|em|tớ)\s+là\s+([^,.;!?:]+)", re.IGNORECASE)
# "Tôi là Nam" ở đầu mệnh đề: chỉ nhận khi giá trị viết hoa và không phải nghề/địa danh.
_NAME_IS = re.compile(r"^(?i:(?:chào bạn\s+)?(?:mình|tôi|em|tớ)\s+là)\s+([A-ZĐ][^,.;!?:]*)")
_NAME_STOP = re.compile(r"\s+(?:và|nhé|nha|hiện|đang|ở|làm|năm nay)\b.*$", re.IGNORECASE)

_DRINK = re.compile(
    r"(?:đồ uống yêu thích(?:\s+của\s+(?:mình|tôi))?\s*(?:là|:)|(?:vẫn|thích|hay|thường)\s+uống)\s+([^,.;!?]+)",
    re.IGNORECASE,
)
_FOOD = re.compile(
    r"món(?:\s+ăn)?\s+(?:yêu thích|ruột)(?:\s+của\s+(?:mình|tôi))?\s*(?:là|:)\s+([^,.;!?]+)", re.IGNORECASE
)
_PET = re.compile(r"\bnuôi\s+(?:một\s+|1\s+|hai\s+|2\s+)?(?:bé\s+|con\s+|chú\s+|em\s+)?([^,.;!?]+)", re.IGNORECASE)
_VALUE_STOP = re.compile(r"\s+(?:như cũ|nhưng|mỗi ngày|vì|để|và thấy)\b.*$", re.IGNORECASE)

_STYLE_TOPIC = re.compile(r"trả lời|giải thích|style|trình bày", re.IGNORECASE)
_STYLE_WANT = re.compile(r"muốn|thích|hãy|ưu tiên|giữ|nên", re.IGNORECASE)

_INTEREST_CUE = re.compile(r"(?:thích|quan tâm(?:\s+nhiều)?(?:\s+(?:đến|tới))?|đang học(?:\s+thêm)?(?:\s+về)?)\s+(.+)$", re.IGNORECASE)
_TECH_TERM = re.compile(
    r"(?<!\w)(?:Python|AI|ML|MLOps|LLM|RAG|agent|Rust|Java|JavaScript|TypeScript|SQL|DevOps|Kubernetes|Docker|"
    r"cloud|data|deep learning|machine learning)(?!\w)",
)
_BAD_VALUES = {"gì", "đâu", "nào", "ai", "đó", "này"}


def is_query(sentence: str) -> bool:
    text = normalize_text(sentence)
    if _QUESTION_END.search(text):
        return True
    if _RECALL_REQUEST.search(text) and ("giúp" in text.casefold() or " là " not in text.casefold()):
        return True
    return False


def _clauses(sentence: str) -> list[str]:
    return [c.strip() for c in _CLAUSE_SPLIT.split(sentence) if c and c.strip()]


def _clean_value(value: str, max_words: int = 6) -> str:
    value = _VALUE_STOP.sub("", normalize_text(value)).strip(" .,:;!?\"'")
    words = value.split()
    if not words or len(words) > max_words or value.casefold() in _BAD_VALUES:
        return ""
    return value


def _cue_confidence(clause: str, start: int, strong: re.Pattern[str], weak: re.Pattern[str]) -> float:
    """0 nếu bị phủ định / không có từ dẫn; CONF_STRONG hoặc CONF_WEAK theo loại từ dẫn."""

    before = clause[:start].rstrip()
    if _NEGATION.search(before):
        return 0.0
    if strong.search(before):
        return CONF_STRONG
    if weak.search(before):
        return CONF_WEAK
    return 0.0


def _location_candidates(clause: str) -> list[tuple[int, str]]:
    found = [(pos, name) for name, pos in find_known_locations(clause)]
    covered = {pos for pos, _ in found}
    for match in _LOC_FALLBACK.finditer(clause):
        if not any(abs(match.start(1) - pos) < 3 for pos in covered):
            found.append((match.start(1), match.group(1)))
    return sorted(found)


def _extract_location(sentence: str) -> list[tuple[str, float]]:
    if _CONDITIONAL.match(sentence):
        return []
    result = []
    for clause in _clauses(sentence):
        if _NOISE.search(clause):
            continue
        for pos, name in _location_candidates(clause):
            confidence = _cue_confidence(clause, pos, _LOC_STRONG, _LOC_WEAK)
            if confidence:
                result.append((name, confidence))
    return result


def _role_candidates(clause: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for match in _ROLE_EN.finditer(clause):
        words = match.group(1).split()
        start = match.start(1)
        while len(words) > 1 and words[0].casefold() in _ASCII_VI_STOP:
            start = clause.index(words[1], start + len(words[0]))
            words = words[1:]
        found.append((start, " ".join(words)))
    for match in _ROLE_VI.finditer(clause):
        found.append((match.start(1), match.group(1)))
    return sorted(found)


def _extract_profession(sentence: str) -> list[tuple[str, float]]:
    if _CONDITIONAL.match(sentence):
        return []
    result = []
    for clause in _clauses(sentence):
        if _NOISE.search(clause):
            continue
        for pos, role in _role_candidates(clause):
            confidence = _cue_confidence(clause, pos, _ROLE_STRONG, _ROLE_CUE)
            if confidence:
                result.append((role, confidence))
    return result


def _extract_name(sentence: str) -> list[tuple[str, float]]:
    result = []
    for pattern, confidence in ((_NAME, 0.95), (_NAME_CALL, CONF_EXPLICIT)):
        for match in pattern.finditer(sentence):
            # Cắt đuôi "và mình đang sống ở..." TRƯỚC khi kiểm tra độ dài tên.
            name = _clean_value(_NAME_STOP.sub("", match.group(1)), max_words=5)
            if name:
                result.append((name, confidence))
    if not result:
        for clause in _clauses(sentence):
            match = _NAME_IS.match(clause)
            if not match:
                continue
            name = _clean_value(_NAME_STOP.sub("", match.group(1)), max_words=3)
            if name and not (_role_candidates(name) or find_known_locations(name) or _NEGATION.search(name)):
                result.append((name, CONF_WEAK))
    return result


def _extract_style(sentence: str) -> str | None:
    if not (_STYLE_TOPIC.search(sentence) and _STYLE_WANT.search(sentence)):
        return None
    low = sentence.casefold()
    traits: list[str] = []
    if re.search(r"ngắn|gọn|lan man", low):
        traits.append("ngắn gọn")
    bullets = re.search(r"(\d+)\s*bullet", low)
    if bullets:
        traits.append(f"{bullets.group(1)} bullet")
    elif "bullet" in low or "gạch đầu dòng" in low:
        traits.append("bullet")
    if "thực chiến" in low:
        traits.append("ví dụ thực chiến")
    elif "ví dụ" in low:
        traits.append("có ví dụ thực tế")
    if "rõ ý" in low:
        traits.append("rõ ý")
    if "cấu trúc" in low:
        traits.append("có cấu trúc")
    if "trade-off" in low or "đánh đổi" in low:
        traits.append("so sánh trade-off")
    return LIST_SEP.join(traits) or None


def _extract_interests(sentence: str) -> str | None:
    match = _INTEREST_CUE.search(sentence)
    if not match:
        return None
    items = []
    for raw in re.split(r",|\s+và\s+|\s+hoặc\s+", match.group(1)):
        item = re.split(r"\s+(?:vì|cho|để|khi)\s+", raw.strip())[0].strip(" .!;:")
        if item and len(item.split()) <= 4 and _TECH_TERM.search(item):
            items.append(item)
    return LIST_SEP.join(items) or None


def _first_value(pattern: re.Pattern[str], sentence: str, max_words: int = 6) -> str | None:
    for match in pattern.finditer(sentence):
        value = _clean_value(match.group(1), max_words)
        if value:
            return value
    return None


def extract_profile_candidates(message: str) -> list[tuple[str, str, float]]:
    """Mọi ứng viên fact theo thứ tự xuất hiện: (field, value, confidence trong 0–1).

    Câu hỏi bị bỏ; câu rào đón/dự định ("có lẽ", "đang cân nhắc chuyển...") bị trừ
    HEDGE_PENALTY cho các field sự thật (không áp cho style/interests vốn là mong muốn).
    """

    candidates: list[tuple[str, str, float]] = []
    for sentence in split_sentences(message):
        if is_query(sentence):
            continue
        penalty = HEDGE_PENALTY if _HEDGE.search(sentence) else 0.0
        found: list[tuple[str, str, float]] = []
        found += [("name", v, c) for v, c in _extract_name(sentence)[:1]]
        found += [("location", v, c) for v, c in _extract_location(sentence)]
        found += [("profession", v, c) for v, c in _extract_profession(sentence)]
        for key, pattern in (("favorite_drink", _DRINK), ("favorite_food", _FOOD), ("pet", _PET)):
            if key == "pet" and _CONDITIONAL.match(sentence):
                continue
            value = _first_value(pattern, sentence)
            if value:
                found.append((key, value, CONF_EXPLICIT))
        candidates += [(k, v, round(max(0.0, c - penalty), 2)) for k, v, c in found]
        style = _extract_style(sentence)
        if style:
            candidates.append(("response_style", style, CONF_EXPLICIT))
        interests = _extract_interests(sentence)
        if interests:
            candidates.append(("interests", interests, CONF_EXPLICIT))
    return candidates


def extract_profile_updates(message: str, min_confidence: float = DEFAULT_MIN_CONFIDENCE) -> dict[str, str]:
    """Tách fact ổn định từ câu khẳng định của user; bỏ câu hỏi, câu điều kiện và nhiễu.

    Chỉ giữ ứng viên có confidence >= `min_confidence` (bonus B1). Trong cùng một message,
    fact hợp lệ xuất hiện sau thắng (correction "giờ chuyển sang ..."); field danh sách được gộp.
    """

    facts: dict[str, str] = {}
    for key, value, confidence in extract_profile_candidates(message):
        if confidence < min_confidence:
            continue
        facts[key] = merge_fact_value(key, facts.get(key), value) if key in LIST_FIELDS else value
    return facts


# ---------------------------------------------------------------------------
# Trả lời từ fact (dùng chung cho Baseline/Advanced, offline)
# ---------------------------------------------------------------------------

_FIELD_QUERIES = {
    "name": re.compile(r"\btên\b|là ai", re.IGNORECASE),
    "location": re.compile(r"ở đâu|nơi ở|đang sống|sống ở|còn ở|đang ở|ở\s+[A-ZĐ]", re.IGNORECASE),
    "profession": re.compile(r"nghề|làm gì|công việc", re.IGNORECASE),
    "response_style": re.compile(r"style|kiểu trả lời|cách trả lời|trả lời như|trả lời mình thích", re.IGNORECASE),
    "interests": re.compile(r"quan tâm|sở thích|là ai", re.IGNORECASE),
    "favorite_drink": re.compile(r"uống", re.IGNORECASE),
    "favorite_food": re.compile(r"món|ăn gì", re.IGNORECASE),
    "pet": re.compile(r"nuôi|thú cưng|con gì", re.IGNORECASE),
}


def is_recall_message(message: str) -> bool:
    return any(is_query(s) for s in split_sentences(message))


def requested_fields(message: str) -> list[str]:
    text = normalize_text(message)
    return [key for key, pattern in _FIELD_QUERIES.items() if pattern.search(text)]


def answer_from_facts(message: str, facts: dict[str, str], source: str) -> str:
    """Trả lời câu hỏi recall bằng fact đã biết; câu khẳng định thì xác nhận ngắn."""

    if not is_recall_message(message):
        return ""
    fields = requested_fields(message) or [k for k in PROFILE_FIELDS if k in facts]
    if not fields:
        return f"Mình chưa có thông tin này trong {source}."
    known = [f"{PROFILE_FIELDS[k]}: {facts[k]}" for k in fields if facts.get(k)]
    missing = [PROFILE_FIELDS[k].lower() for k in fields if not facts.get(k)]
    parts = []
    if known:
        parts.append(f"Theo {source}: " + "; ".join(known) + ".")
    if missing:
        parts.append("Mình chưa có thông tin về " + ", ".join(missing) + ".")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# Compact memory
# ---------------------------------------------------------------------------

_NOTE_CHARS = 70


def _note_for(content: str) -> str:
    text = normalize_text(content)
    return text if len(text) <= _NOTE_CHARS else text[: _NOTE_CHARS - 1].rstrip() + "…"


def render_summary(facts: dict[str, str], notes: list[str]) -> str:
    lines = []
    if facts:
        lines.append("[Facts] " + " | ".join(f"{PROFILE_FIELDS.get(k, k)}: {v}" for k, v in facts.items()))
    if notes:
        lines.append("[Earlier] " + " / ".join(notes))
    return "\n".join(lines)


def _summary_parts(messages: list[dict[str, str]], max_items: int) -> tuple[dict[str, str], list[str]]:
    facts: dict[str, str] = {}
    notes: list[str] = []
    for message in messages:
        if message.get("role") != "user":
            continue
        facts = merge_facts(facts, extract_profile_updates(message.get("content", "")))
        notes.append(_note_for(message.get("content", "")))
    if not notes:  # chỉ có tin assistant: vẫn giữ dấu vết ngắn
        notes = [_note_for(m.get("content", "")) for m in messages if m.get("content")]
    return facts, notes[-max_items:]


def summarize_messages(messages: list[dict[str, str]], max_items: int = 6) -> str:
    """Tóm tắt heuristic: fact ổn định tách được + ghi chú ngắn của tối đa `max_items` tin gần nhất."""

    facts, notes = _summary_parts(messages, max_items)
    return render_summary(facts, notes)


@dataclass
class CompactMemoryManager:
    """Giữ nguyên `keep_messages` tin gần nhất, đẩy phần cũ vào summary khi vượt ngưỡng."""

    threshold_tokens: int
    keep_messages: int
    state: dict[str, dict[str, object]] = field(default_factory=dict)
    max_notes: int = 6

    def _thread(self, thread_id: str) -> dict[str, object]:
        if thread_id not in self.state:
            self.state[thread_id] = {
                "messages": [],
                "summary": "",
                "summary_facts": {},
                "summary_notes": [],
                "compactions": 0,
            }
        return self.state[thread_id]

    def context_tokens(self, thread_id: str) -> int:
        thread = self.state.get(thread_id)
        if not thread:
            return 0
        return estimate_tokens(thread["summary"]) + estimate_messages_tokens(thread["messages"])

    def append(self, thread_id: str, role: str, content: str) -> None:
        thread = self._thread(thread_id)
        thread["messages"].append({"role": role, "content": content})
        keep = max(0, self.keep_messages)
        if self.context_tokens(thread_id) > self.threshold_tokens and len(thread["messages"]) > keep:
            self._compact(thread, keep)

    def _compact(self, thread: dict[str, object], keep: int) -> None:
        messages = thread["messages"]
        old, recent = (messages[:-keep], messages[-keep:]) if keep else (messages, [])
        if not old:
            return
        new_facts, new_notes = _summary_parts(old, self.max_notes)
        facts = merge_facts(thread["summary_facts"], new_facts)  # fact summary cũ được giữ, fact mới thắng
        notes = (thread["summary_notes"] + new_notes)[-self.max_notes :]
        thread.update(
            messages=recent,
            summary_facts=facts,
            summary_notes=notes,
            summary=render_summary(facts, notes),
            compactions=int(thread["compactions"]) + 1,
        )

    def context(self, thread_id: str) -> dict[str, object]:
        thread = self.state.get(thread_id)
        if not thread:
            return {"messages": [], "summary": "", "compactions": 0}
        return {
            "messages": [dict(m) for m in thread["messages"]],
            "summary": thread["summary"],
            "compactions": int(thread["compactions"]),
        }

    def compaction_count(self, thread_id: str) -> int:
        thread = self.state.get(thread_id)
        return int(thread["compactions"]) if thread else 0
