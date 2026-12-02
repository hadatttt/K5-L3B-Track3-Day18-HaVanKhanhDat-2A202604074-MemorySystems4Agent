# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- Họ và tên: Hà Văn Khánh Đạt
- MSSV: 2A202604074
- Repo: https://github.com/hadatttt/K5-L3B-Track3-Day18-HaVanKhanhDat-2A202604074-MemorySystems4Agent
- Commit code đã chạy để sinh log: `4351111` (log và báo cáo nằm ở commit sau, không đổi code)
- Môi trường: Windows 11, Python 3.11.9, venv `.venv`, chỉ cài `lab/config/requirements.txt`, chạy offline.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r lab/config/requirements.txt
python lab/tools/check_frozen.py
python lab/tools/test_lab.py lab/tests/autograder -q
python lab/tools/test_lab.py lab/tests/student -q
python lab/src/benchmark.py
```

## Thiết kế CP1–CP3

**Ba lớp memory.**

1. *Short-term (trong thread)*: Baseline giữ toàn bộ `messages` của thread trong `SessionState`; Advanced giữ trong `CompactMemoryManager.state[thread_id]`. Thread khác nhau không dùng chung message hay counter.
2. *Persistent `User.md`*: `UserProfileStore` ghi mỗi user vào `<state_dir>/profiles/<slug>/User.md`. Advanced đọc lại file từ đĩa mỗi lượt (`profile_store.facts()`), nên instance mới tạo từ cùng `state_dir` vẫn nhớ; không có cache fact trong RAM.
3. *Compact memory*: `CompactMemoryManager.append()` thêm tin, nếu `estimate(summary) + estimate(messages) > threshold_tokens` và số tin > `keep_messages` thì chuyển phần cũ vào summary, giữ nguyên văn `keep_messages` tin cuối, tăng `compactions` của đúng thread đó.

**Estimator** (`estimate_tokens`): `ceil(len(text.strip()) / 4)`, chuỗi rỗng/khoảng trắng = 0. Cả hai agent, compact manager và benchmark dùng chung một hàm này.

**Định dạng hồ sơ.** Markdown có cấu trúc, mỗi fact một dòng:

```markdown
# User.md

## Facts
- name (Tên): DũngCT Stress
- location (Nơi ở hiện tại): Đà Nẵng
- profession (Nghề nghiệp hiện tại): MLOps engineer
- response_style (Style trả lời mong muốn): ngắn gọn; 3 bullet; so sánh trade-off; ví dụ thực chiến; có cấu trúc
- interests (Mối quan tâm kỹ thuật): Python; AI ứng dụng; MLOps
```

`upsert_facts()` sửa dòng cũ tại chỗ bằng `edit_text` (fact mới thay fact cũ), thêm dòng mới nếu field chưa có, và giữ nguyên nội dung khác trong file. Hai field `response_style` và `interests` là danh sách, được gộp không trùng (vd `bullet` được thay bằng `3 bullet`), vì người dùng bổ sung style dần qua nhiều câu thay vì đính chính.

**Trích xuất fact** (`extract_profile_updates`): tách câu bằng `split_sentences`, rồi:

- Bỏ câu hỏi: kết thúc bằng `?` hoặc từ hỏi (`gì`, `đâu`, `nào`, `không`…), và câu yêu cầu nhắc lại (`nhắc lại giúp…`, `tóm tắt…`).
- Bỏ câu điều kiện (`Nếu…`, `Giả sử…`) cho nơi ở/nghề/thú cưng.
- Tách câu thành mệnh đề theo `,` `;` `:` `nhưng` `chứ` `dù`. Mệnh đề có dấu hiệu nhiễu (`đùa`, `đi họp`, `công tác`, `lúc đầu`, `trước đó`, `thông tin cũ`, `đừng lấy`…) bị bỏ qua.
- Một địa danh (`find_known_locations` + mẫu chữ hoa sau `sống ở / đang ở / chuyển đến`) chỉ được nhận là nơi ở khi ngay trước nó là từ chỉ nơi ở (`ở`, `sống`, `tại`, `sang`, `nơi ở hiện tại là`) và phần trước trong mệnh đề không có phủ định (`không`, `chưa`, `đừng`…). Nghề làm tương tự với các từ chỉ vai trò (`engineer`, `manager`, `kỹ sư`…) và từ dẫn (`làm`, `là`, `sang`, `nghề`).
- Trong một câu, ứng viên hợp lệ cuối cùng thắng, nên `giờ mình đang ở Huế chứ không còn ở Đà Nẵng` → Huế, `từ Huế sang Đà Nẵng` → Đà Nẵng.
- Tên lấy từ `tên (mình) là X` (0.95), `Gọi mình là X` (0.85) hoặc `Tôi/Mình là X` ở đầu mệnh đề (0.75). Mẫu cuối chỉ nhận khi X viết hoa và không phải nghề, địa danh (`Mình là MLOps engineer`, `Mình là người Huế` không thành tên).
- Mỗi ứng viên có độ tin cậy (`extract_profile_candidates`): từ dẫn mạnh (`sống ở`, `chuyển nhà ra/về`, `nghề của mình là`, `hiện mình là`) = 0.9, từ dẫn trần (`ở`, `tại`, `làm`, `là`) = 0.75, pattern tường minh khác = 0.85. Câu rào đón/dự định (`có lẽ`, `hình như`, `đang cân nhắc`, `dự định`, `sắp chuyển`) bị trừ 0.3. Agent chỉ ghi fact có độ tin cậy ≥ `config.confidence_threshold` (mặc định 0.7). Xem phần Bonus.

**Trả lời offline** (`answer_from_facts`): nếu message là câu hỏi/yêu cầu nhắc lại, map từ khóa → field (`tên`, `ở đâu/nơi ở`, `nghề`, `style`, `uống`, `món`, `nuôi`, `quan tâm`…) rồi in đúng các field đó từ hồ sơ. Câu khẳng định thì xác nhận ngắn (`Đã ghi nhận. Cập nhật hồ sơ: …`). Vì hồ sơ chỉ giữ giá trị hiện tại, câu trả lời không nhắc lại fact đã hết hiệu lực. Baseline dùng cùng hàm nhưng chỉ lấy fact từ tin user trong **thread hiện tại**, nên nhớ trong thread và quên khi sang thread mới.

**Bảo vệ đường dẫn** (`path_for`): ID khớp `^[A-Za-z0-9_-]{1,64}$` dùng nguyên; ID khác (`../../outside`, `C:/outside`) được thay ký tự lạ bằng `_` và thêm 12 ký tự SHA-256 của ID gốc, nên hai ID khác nhau (`a.b`, `a_b`) không bao giờ dùng chung file. Sau đó kiểm tra lại `path.resolve().is_relative_to(root)`; ID rỗng thì `ValueError`.

**Compact summary** (`summarize_messages`, `_compact`): summary gồm `[Facts]` (fact trích từ các tin user bị nén, gộp với fact của summary trước, fact mới thắng) và `[Earlier]` (tối đa 6 ghi chú, mỗi ghi chú ≤ 70 ký tự). Vì vậy summary có kích thước giới hạn và fact đầu thread vẫn còn sau nhiều lần compact.

**Prompt load mỗi lượt.**

- Baseline: `system + toàn bộ lịch sử thread (gồm user hiện tại)`.
- Advanced: `system + User.md + summary + recent messages (gồm user hiện tại)`, xem `_estimate_prompt_context_tokens`.

## Hai bảng benchmark CP4

Nguồn: [`lab/results/benchmark.txt`](../../lab/results/benchmark.txt), config mặc định `compact_threshold_tokens=600`, `compact_keep_messages=4`, `confidence_threshold=0.7`, decay tắt.

**Standard** (10 conversation, 101 lượt, 14 câu recall)

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 2657 | 14339 | 0.000 | 1.00 | 0 | 0 |
| Advanced | 2776 | 26895 | 1.000 | 5.00 | 521 | 0 |

**Long-Context Stress** (1 conversation, 16 lượt, 3 câu recall)

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 2617 | 22294 | 0.000 | 1.00 | 0 | 0 |
| Advanced | 2671 | 9232 | 1.000 | 5.00 | 368 | 11 |

**Công thức và phạm vi đo.**

- *Recall*: chuẩn hóa NFC + `casefold()` cho cả câu trả lời và chuỗi kỳ vọng; đủ tất cả = 1, một phần = 0.5, không có hoặc expected rỗng = 0; lấy trung bình trên mọi câu recall.
- *Response quality (0–5, heuristic)* = `3 × (số chuỗi kỳ vọng xuất hiện / tổng số)` + `1` nếu câu trả lời không rỗng và ≤ 80 token + `1` nếu không chứa câu rào đón (`chưa có thông tin`, `không biết`, `không nhớ`, `không rõ`). Câu trả lời rỗng = 0. Đây **không phải** đánh giá ngữ nghĩa: nó không phát hiện fact sai đi kèm fact đúng, và không chấm độ tự nhiên.
- *Agent tokens only*: tổng `estimate(user) + estimate(response)` của mọi lượt (training + recall).
- *Prompt tokens processed*: tổng prompt load từng lượt như mô tả ở trên, cộng trên mọi thread của suite.
- *Memory growth*: tổng `file_size(User.md)` sau trừ trước của các user trong suite; Baseline luôn 0.
- *Compactions*: tổng counter của mọi thread trong suite, gồm cả thread recall.

**Giao thức.** `run_suite` tạo `tempfile.TemporaryDirectory` riêng cho từng agent của từng suite (`dataclasses.replace(config, state_dir=tmp)`), agent `force_offline=True`. Với mỗi conversation: nạp các turn vào thread `…:train`, ngay sau đó hỏi từng câu recall trong một thread mới `…:recall:<i>`. Agent chỉ nhận chuỗi câu hỏi; `expected_contains` chỉ dùng trong `recall_points`/`heuristic_quality`. Hồ sơ không bị xóa giữa các conversation cùng suite. State tạm tự dọn khi xong.

**Hai lần chạy.** Lần 2 lưu ở [`lab/results/benchmark-run2.txt`](../../lab/results/benchmark-run2.txt), giống từng byte với lần 1, vì offline hoàn toàn xác định và mỗi lần bắt đầu từ state sạch.

## Phân tích và test CP5

**Recall qua instance mới.** Fact nằm trong `User.md` trên đĩa, không nằm trong RAM của agent. Test `test_advanced_recalls_after_instance_restart` (autograder) và `test_cross_session_recall` (cá nhân) tạo `AdvancedAgent` mới từ cùng `state_dir` và vẫn trả lời đúng. Baseline đạt recall 0 ở cả hai suite vì mỗi câu recall dùng thread mới.

**Vì sao Advanced tốn hơn ở hội thoại ngắn (Standard: 26895 so với 14339 prompt token, +88%).** Mỗi conversation Standard chỉ khoảng 10 lượt ngắn, nên lịch sử của Baseline nhỏ và không thread nào vượt ngưỡng 600 token (compactions = 0). Trong khi đó, Advanced phải mang `User.md` (~520 byte, khoảng 110–130 token) vào **mọi** lượt, kể cả lượt chào hỏi. Với 115 lượt, riêng phần hồ sơ đã khoảng 13–15k token. Đổi lại, Advanced có recall 1.0 so với 0. Kết luận: persistent memory là chi phí cố định cho mỗi lượt, chỉ có lợi khi cần nhớ qua phiên.

**Compact trên thread dài (Stress: 9232 so với 22294, −59%).** Mỗi lượt Stress dài 150–200 token. Prompt của Baseline tăng tuyến tính theo số lượt, nên tổng tăng bậc hai. Advanced compact 11 lần: prompt chỉ còn `system + User.md + summary có giới hạn + 4 tin gần nhất`, gần như không đổi theo số lượt.

**Token hội thoại khác token prompt.** Agent tokens only gần bằng nhau giữa hai agent (Stress: 2617 so với 2671) vì cùng input, và câu trả lời của Advanced dài hơn chút do liệt kê fact. Compact không làm giảm token hội thoại; nó chỉ giảm phần lịch sử bị **lặp lại** trong prompt mỗi lượt.

**Memory growth.** 521 byte (Standard) và 368 byte (Stress). File tăng khi có field mới, nhưng giá trị bị thay thế thì không làm file dài thêm. Rủi ro còn lại là hai field danh sách (`response_style`, `interests`) chỉ gộp mà không bao giờ quên; `interests` được giới hạn 6 mục, `response_style` thì chưa.

**Rủi ro fact sai và giới hạn.**

- Extraction dựa trên luật, nên một cách nói lạ (vd "dạo này mình dọn về Quy Nhơn") có thể bị bỏ sót, và một câu đùa không có từ `đùa` có thể bị ghi nhận như fact thật. Khi đã ghi sai, hồ sơ giữ fact sai cho tới khi có câu đính chính được nhận diện.
- Summary chỉ giữ fact có cấu trúc cùng 6 ghi chú bị cắt ngắn. Các ý trừu tượng của chuỗi Stress (readiness/externality/uncertainty/efficiency) không được giữ đầy đủ, nên một câu hỏi về nội dung tin tức cũ sẽ trả lời kém.
- Recall chấm bằng so khớp chuỗi: đúng chuỗi vẫn có thể đi kèm fact sai. Vì vậy test correction của tôi còn kiểm tra cả giá trị **không được** xuất hiện (`cần thơ`, `singapore`).
- Câu trả lời offline là template, không phải ngôn ngữ tự nhiên. Quality = 5.00 chỉ có nghĩa là đủ chuỗi, ngắn và không rào đón.

**Bốn test cá nhân** (`lab/tests/student/test_agents.py`, log ở [`pytest-student.txt`](../../lab/results/pytest-student.txt), tất cả dùng `tmp_path`; dữ liệu nằm ngoài dataset: user `Bảo Châu`, địa danh Cần Thơ/Quy Nhơn/Vũng Tàu/Đà Lạt, nghề `data analyst`):

1. `test_user_markdown_read_write_edit`: đọc file chưa có, ghi, edit một lần (lần edit thứ hai trả False), `upsert_facts` thay field và gộp list, đọc lại bằng instance mới, ID `a.b` khác `a_b`, `../escape` vẫn nằm trong root.
2. `test_compact_trigger`: chưa vượt ngưỡng thì không compact; sau nhiều tin dài thì compact ≥ 2 lần, hai tin recent giữ nguyên văn, summary ngắn hơn phần bị thay thế nhưng vẫn giữ tên và nơi ở từ tin đầu tiên, thread khác vẫn có counter 0.
3. `test_cross_session_recall`: Baseline nhớ trong cùng thread và quên ở thread mới. Advanced sau khi restart trả đúng tên, nơi ở mới, nghề; không còn nơi ở cũ (Cần Thơ) hay nơi đi công tác (Singapore); user khác không thấy fact của user này.
4. `test_compact_reduces_prompt_load_on_long_thread`: 31 lượt dài; prompt của Advanced nhỏ hơn 1/3 Baseline, token hội thoại lệch < 20%, sau compact vẫn trả lời được tên.

Thêm `lab/tests/student/test_bonus.py` (20 test) cho các cách nói ngoài dataset và bonus:

- 8 câu tách đúng: `Tôi là Nam, năm nay 25 tuổi`, `Gọi mình là Tuấn nhé`, `Chào bạn, mình là Linh`, `chuyển nhà ra Hà Nội`, `dọn về Quy Nhơn`, `sống tại Hải Phòng`, `Hiện mình là data engineer`, `không ở Huế nữa, giờ ở Vinh`.
- 4 câu không được nhầm thành tên: `Mình là MLOps engineer`, `Mình là người Huế`, `đi du lịch Đà Lạt`, `Bạn là ai?`.
- Test B1 và B2 mô tả ở phần Bonus.

**Lỗi tìm được và cách sửa.**

- *Lỗi 1*: Câu `Mình ở Đà Nẵng và đang làm backend engineer cho startup AI.` bị coi là câu hỏi, vì regex từ hỏi chạy `IGNORECASE` nên `AI.` khớp với từ hỏi `ai`. Hậu quả: mất nơi ở và nghề ban đầu. Đã sửa bằng cách bỏ `IGNORECASE` cho regex này.
- *Lỗi 2*: `chuyển sang MLOps engineer` bị nhận `MLOps` là địa danh qua mẫu chữ hoa sau `chuyển sang`. Đã sửa bằng cách bỏ `sang` khỏi mẫu địa danh dự phòng.
- *Lỗi 3*: Câu recall `Sang thread mới rồi, nhắc lại giúp mình…` không được nhận là yêu cầu nhắc lại vì regex chỉ khớp ở đầu câu. Hậu quả: recall Stress chỉ đạt 0.667. Đã sửa để cho phép khớp sau dấu phẩy hoặc dấu hai chấm; recall Stress lên 1.000.
- *Lỗi 4* (do test cá nhân số 2 phát hiện): `Mình tên là Bảo Châu và mình đang sống ở Quy Nhơn.` không lưu được tên, vì giới hạn 5 từ được kiểm tra trước khi cắt đuôi `và mình đang…`. Đã sửa thứ tự (cắt đuôi trước, kiểm tra độ dài sau); test chuyển từ fail sang pass.
- *Lỗi 5* (thử thêm câu ngoài dataset): `Tôi là Nam`, `Gọi mình là Tuấn`, `chuyển nhà ra Hà Nội` không lấy được fact nào. Đã thêm mẫu `_NAME_CALL`, `_NAME_IS` và từ dẫn `chuyển/dọn (nhà) ra/vào/về`, kèm test hồi quy trong `test_bonus.py`.

Log cuối: core 27 passed, student 24 passed (4 test bắt buộc + 20 test mở rộng/bonus).

## Bonus và tự đánh giá

Bằng chứng bonus: [`lab/results/bonus.txt`](../../lab/results/bonus.txt) (kết quả `test_bonus.py -v` và benchmark với các cờ). Tái hiện:

```powershell
python lab/tools/test_lab.py lab/tests/student/test_bonus.py -v
python lab/src/benchmark.py --confidence 0
python lab/src/benchmark.py --decay-after 10
python lab/src/benchmark.py --decay-after 30
```

### B1 — Confidence threshold

- **Cách làm:** mỗi fact có độ tin cậy 0–1 theo loại từ dẫn và theo việc câu có rào đón hay không (xem phần thiết kế). `AdvancedAgent` gọi `extract_profile_updates(message, config.confidence_threshold)`, nên chỉ fact đạt ngưỡng mới được ghi vào `User.md`. Ngưỡng lấy từ `LabConfig.confidence_threshold` / `PROFILE_CONFIDENCE_THRESHOLD`, hoặc cờ `--confidence`.
- **Đối chứng:** `test_threshold_before_after_on_agent` dạy `Mình đang sống ở Huế và làm backend engineer.` rồi `Mình đang cân nhắc chuyển tới Đà Lạt, có lẽ sẽ làm product manager.`
  - Ngưỡng 0 (trước): hồ sơ bị ghi đè thành Đà Lạt / product manager, tức lưu sai.
  - Ngưỡng 0.7 (sau): giữ Huế / backend engineer.
  - `test_threshold_filters_hedged_statements` kiểm tra 3 câu rào đón: bị lọc ở 0.7 và bị ghi ở 0.
- **Trên dataset:** `--confidence 0` và `0.7` cho bảng giống hệt, vì dataset không có câu rào đón. Ngưỡng không làm mất fact nào đang đúng.
- **Rủi ro:** câu rào đón nhưng thật ra là sự thật (`Hình như mình vẫn ở Huế`) sẽ không được ghi. Danh sách từ rào đón là luật cứng, nên có thể sót.

### B2 — Memory decay có kiểm soát

- **Cách làm:** đồng hồ logic xác định là số lượt của user, không dùng giờ hệ thống. Mỗi user có `memory_meta.json` cạnh `User.md`, lưu `turn` và cho từng field `{seen, last}`. Mỗi khi một fact được nói lại (vượt ngưỡng B1), `seen` tăng lên và `last` được cập nhật. Câu hỏi không tính là nhắc lại.
- Đầu mỗi lượt, field nào có `turn − last > decay_after_turns` thì bị xoá khỏi `User.md`, trừ khi field đó đã được xác nhận ≥ 2 lần hoặc là `name`.
- Decay tắt mặc định, nên bảng chính không đổi.
- **Test:**
  - `test_decay_forgets_unreinforced_fact_after_n_turns`: ngưỡng 3. Lượt 5 vẫn nhớ `trà đào`; lượt 6 (sau khi restart instance, meta đọc từ đĩa) đã quên; tên vẫn còn.
  - `test_decay_keeps_reinforced_fact`: fact được nói 2 lần thì sống qua 6 lượt.
  - `test_decay_disabled_by_default`: tắt mặc định, không tạo file meta.
- **Tác động lên benchmark Standard:**

| Decay | Recall | Quality | Prompt tokens | Memory growth (bytes) |
|---|---:|---:|---:|---:|
| tắt | 1.000 | 5.00 | 26895 | 521 |
| sau 30 lượt | 0.893 | 4.43 | 25350 | 434 |
| sau 10 lượt | 0.857 | 4.27 | 21465 | 226 |

- Bảng Stress không đổi recall (1.000) vì cả 16 lượt nằm trong cửa sổ decay.
- **Nhận xét:** decay giảm file nhớ tới 57% và prompt tới 20%, nhưng làm **quên fact vẫn đúng**. Ví dụ `mì Quảng` và `corgi` chỉ được nói trong conv-04 nhưng bị hỏi lại ở conv-10, cách khoảng 60 lượt. Vì vậy decay chỉ nên dùng cho fact dễ thay đổi, cửa sổ phải lớn hơn khoảng cách giữa các lần hỏi lại thực tế, và nên bảo vệ những fact người dùng đã xác nhận nhiều lần.

### B3 — Live mode

Không thực hiện. Nhánh live trong `reply()` chỉ báo `NotImplementedError` nếu có ai bật nó; core luôn chạy offline.

### Tự đánh giá

| Mã | Tự chấm | Ghi chú |
|---|---:|---|
| C1 | 5/5 | estimator dùng chung, test cp1 pass |
| C2 | 10/10 | CRUD, edit một lần, chặn thoát root, ID không đụng nhau |
| C3 | 14/15 | compact đúng, summary có giới hạn và giữ fact; các ý trừu tượng vẫn bị mất |
| C4 | 10/10 | |
| C5 | 15/15 | |
| C6 | 9/10 | correction/nhiễu theo luật, đã thử thêm cách nói ngoài dataset, nhưng cách nói lạ hơn vẫn có thể lọt |
| C7 | 10/10 | |
| C8 | 10/10 | |
| C9 | 5/5 | |
| C10 | 9/10 | |
| **Tổng** | **97/100** | |
| B1 | 3/3 | có đối chứng trước/sau |
| B2 | 3/3 | test xác định theo lượt, đo tác động recall |
| B3 | 0/4 | không làm |
| **Bonus** | **6/10** | |

## AI, tài liệu tham khảo và khó khăn

- Công cụ AI: Claude Code (Claude) hỗ trợ đọc đề, gợi ý thiết kế, viết code, test và bản nháp báo cáo. Tôi đã chạy lại toàn bộ lệnh, đối chiếu log và kiểm tra thủ công hồ sơ `User.md` sinh ra từ hai dataset (đúng tên, nơi ở và nghề sau correction).
- Tài liệu: `docs/contracts.md`, `docs/student_guide.md`, `docs/RUBRIC.md`, helper `vi_text.py` của đề.
- Khó khăn chính: viết luật tiếng Việt đủ tổng quát để phân biệt correction, nhiễu và câu hỏi mà không khớp cứng câu chữ dataset. Cách tôi chọn là luật theo mệnh đề (từ dẫn, phủ định, dấu hiệu nhiễu) thay cho regex theo từng câu, và kiểm tra lại bằng dữ liệu ngoài dataset trong test cá nhân.
